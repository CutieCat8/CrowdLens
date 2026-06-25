#!/usr/bin/env python3
"""
FLORP Demo — นับคนจากเว็บแคม + แจ้งเตือน LINE
สาธิตหลักการของระบบ "กาดกองต้า Smart Insight" โดยใช้กล้องโน้ตบุ๊กแทนกล้องวงจรปิดจริง

โหมด:
  occupancy : นับจำนวนคนในเฟรม  → เกินเกณฑ์ = แจ้งเตือน
  line      : นับคนเดินผ่านเส้น (เข้า/ออก) → net แตะเกณฑ์ = แจ้งเตือน

ปุ่มลัด (กดที่หน้าต่างวิดีโอ):
  q ออก | m สลับโหมด | t ทดสอบส่ง LINE ทันที | r รีเซ็ตตัวนับ | + / - ปรับเกณฑ์

วิธีใช้:
  python webcam_counter.py                 # ใช้เว็บแคมตาม config
  python webcam_counter.py --source 1      # เลือกกล้องตัวที่ 1
  python webcam_counter.py --source clip.mp4   # ทดสอบกับไฟล์วิดีโอ
"""

import argparse
import time
from pathlib import Path

import cv2
import yaml
from dotenv import load_dotenv
from ultralytics import YOLO

from counter import LineCounter, OccupancyCounter
from line_notify import LineNotifier, format_crowd_alert

PERSON_CLASS_ID = 0
GREEN = (0, 200, 0)
RED = (0, 0, 230)
CYAN = (230, 200, 0)
WHITE = (255, 255, 255)


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def draw_text(frame, lines, color=WHITE):
    """วาดข้อความซ้อนเงา (อ่านง่ายทุกพื้นหลัง) — ใช้อังกฤษเพราะ OpenCV ไม่รองรับฟอนต์ไทย"""
    y = 32
    for text in lines:
        cv2.putText(frame, text, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4)
        cv2.putText(frame, text, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
        y += 34


def main():
    ap = argparse.ArgumentParser(description="FLORP Demo - people counter + LINE alert")
    ap.add_argument("--source", default=None,
                    help="เลขกล้อง (0,1,...) หรือ path ไฟล์วิดีโอ (ไม่ใส่ = ใช้ค่าใน config)")
    ap.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    args = ap.parse_args()

    load_dotenv(Path(__file__).parent / ".env")
    cfg = load_config(args.config)

    mode = cfg.get("mode", "occupancy")
    conf = cfg.get("confidence", 0.4)
    occ_cfg = cfg.get("occupancy", {})
    line_cfg = cfg.get("line", {})
    alert_cfg = cfg.get("alert", {})
    location = alert_cfg.get("location_name", "กาดกองต้า")
    tracker = line_cfg.get("tracker", "bytetrack.yaml")
    min_h_frac = line_cfg.get("min_box_height", 0.05)

    # เลือกแหล่งวิดีโอ
    if args.source is not None:
        source = int(args.source) if args.source.isdigit() else args.source
    else:
        source = cfg.get("camera_index", 0)
    is_file = isinstance(source, str)

    print("กำลังโหลดโมเดล YOLOv8 (ครั้งแรกอาจดาวน์โหลดสักครู่)...")
    model = YOLO(cfg.get("model", "yolov8n.pt"))

    notifier = LineNotifier(cooldown_s=alert_cfg.get("cooldown_s", 30))
    if not notifier.configured:
        print("⚠️  ยังไม่ได้ตั้ง LINE_CHANNEL_ACCESS_TOKEN ใน .env — นับได้ แต่ยังส่ง LINE ไม่ได้")

    occ = OccupancyCounter(
        threshold=occ_cfg.get("threshold", 3),
        sustain_frames=occ_cfg.get("sustain_frames", 5),
        hysteresis=occ_cfg.get("hysteresis", 1),
    )
    line_counter = None            # init เมื่อรู้ขนาดเฟรมจริง
    line_threshold = line_cfg.get("threshold", 3)
    line_armed = True              # พร้อมเด้งสำหรับโหมดเส้น

    cap = cv2.VideoCapture(source)
    if not is_file:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    if not cap.isOpened():
        print(f"❌ เปิดแหล่งวิดีโอไม่ได้: {source}")
        return

    banner = ""        # ข้อความสถานะล่าสุด (เช่น ส่ง LINE สำเร็จ)
    banner_time = 0.0

    def fire_alert(count, extra="", force=False):
        nonlocal banner, banner_time
        res = notifier.send(format_crowd_alert(count, location=location, extra=extra),
                            force=force)
        if res.get("success"):
            banner = f"LINE ALERT SENT (count={count})"
        elif res.get("reason") == "cooldown":
            banner = f"cooldown {res.get('wait_s')}s"
        else:
            banner = f"LINE failed: {res.get('reason')}"
        banner_time = time.time()
        print(f"[ALERT] count={count} -> {res}")

    print("▶️  เริ่มทำงาน (กด q ที่หน้าต่างเพื่อออก)")
    try:
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                if is_file:
                    print("จบไฟล์วิดีโอ")
                    break
                continue

            h, w = frame.shape[:2]
            results = model.track(frame, persist=True, conf=conf,
                                  classes=[PERSON_CLASS_ID], tracker=tracker,
                                  verbose=False)
            boxes = results[0].boxes

            dets = []  # (x1, y1, x2, y2, track_id)
            if boxes is not None and len(boxes) > 0:
                xyxy = boxes.xyxy.cpu().numpy()
                if boxes.id is not None:
                    ids = boxes.id.cpu().numpy().astype(int)
                else:
                    ids = [-1] * len(xyxy)
                for (x1, y1, x2, y2), tid in zip(xyxy, ids):
                    dets.append((x1, y1, x2, y2, int(tid)))
            count = len(dets)

            # วาดกล่องรอบตัวคน
            for (x1, y1, x2, y2, tid) in dets:
                cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), GREEN, 2)
                if tid >= 0:
                    cv2.putText(frame, f"#{tid}", (int(x1), int(y1) - 6),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, GREEN, 2)

            if mode == "occupancy":
                if occ.update(count):
                    fire_alert(count)
                info = ["MODE: OCCUPANCY",
                        f"PEOPLE: {count}",
                        f"THRESHOLD: {occ.threshold}"]
            else:  # line
                if line_counter is None:
                    pa = (line_cfg.get("ax", 0.5) * w, line_cfg.get("ay", 0.05) * h)
                    pb = (line_cfg.get("bx", 0.5) * w, line_cfg.get("by", 0.95) * h)
                    line_counter = LineCounter(
                        pa, pb,
                        deadzone_px=line_cfg.get("deadzone", 0.01) * w,
                        invert=line_cfg.get("invert", False),
                    )
                active = set()
                for (x1, y1, x2, y2, tid) in dets:
                    if tid < 0 or (y2 - y1) < min_h_frac * h:
                        continue
                    fx, fy = (x1 + x2) / 2.0, y2   # จุดเท้า
                    active.add(tid)
                    line_counter.update(tid, fx, fy)
                line_counter.forget(active)

                cv2.line(frame, (int(line_counter.ax), int(line_counter.ay)),
                         (int(line_counter.bx), int(line_counter.by)), CYAN, 2)

                if line_counter.net >= line_threshold and line_armed:
                    line_armed = False
                    fire_alert(line_counter.net)
                if line_counter.net < line_threshold:
                    line_armed = True

                info = ["MODE: LINE-CROSS",
                        f"IN:{line_counter.in_count}  OUT:{line_counter.out_count}  NET:{line_counter.net}",
                        f"THRESHOLD: {line_threshold}"]

            draw_text(frame, info)
            if banner and time.time() - banner_time < 4:
                cv2.putText(frame, banner, (12, h - 18),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, RED, 4)
                cv2.putText(frame, banner, (12, h - 18),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, WHITE, 2)

            cv2.imshow("FLORP Demo - People Counter", frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord('q'):
                break
            elif key == ord('m'):
                mode = "line" if mode == "occupancy" else "occupancy"
            elif key == ord('r'):
                occ.reset()
                line_counter = None
                line_armed = True
                banner = "RESET"
                banner_time = time.time()
            elif key == ord('t'):
                shown = count if mode == "occupancy" else (line_counter.net if line_counter else 0)
                fire_alert(shown, extra=" (ทดสอบ)", force=True)
            elif key in (ord('+'), ord('=')):
                if mode == "occupancy":
                    occ.threshold += 1
                else:
                    line_threshold += 1
            elif key == ord('-'):
                if mode == "occupancy":
                    occ.threshold = max(1, occ.threshold - 1)
                else:
                    line_threshold = max(1, line_threshold - 1)
    except KeyboardInterrupt:
        print("\nหยุดโดยผู้ใช้")
    finally:
        cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
