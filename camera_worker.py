#!/usr/bin/env python3
"""
CameraWorker — แกนกลางการตรวจจับ/นับคน รันในเธรดเบื้องหลัง สั่งเปิด/ปิดได้

รวมตรรกะไว้ที่เดียว: เปิดกล้อง → YOLOv8 track → นับ → วาดกรอบ → อัปเดต state → ยิง LINE
ใช้ร่วมกัน 2 ที่:
  • dashboard_server.py — เว็บสั่ง start/stop + ดึงเฟรม JPEG ไปสตรีมขึ้นหน้าเว็บ (/video_feed)
  • webcam_counter.py   — โหมดเทอร์มินัล โชว์หน้าต่าง OpenCV + ปุ่มลัด (fallback ไม่ใช้เว็บ)

ออกแบบให้ "โหลดโมเดล + เปิดกล้อง" เกิดในเธรด ไม่บล็อกเว็บ/ผู้เรียก และถ้าพังจะรายงานผ่าน
state.set_camera(error=...) ให้หน้าเว็บแสดงได้
"""

import threading
import time
from pathlib import Path

import cv2
import yaml
from dotenv import load_dotenv

from counter import LineCounter, OccupancyCounter
from dashboard_state import state
from line_notify import LineNotifier, format_crowd_alert

PERSON_CLASS_ID = 0
GREEN = (0, 200, 0)
RED = (0, 0, 230)
CYAN = (230, 200, 0)
WHITE = (255, 255, 255)


def load_config(path=None):
    path = path or (Path(__file__).parent / "config.yaml")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class CameraWorker:
    def __init__(self, cfg=None, source=None):
        # โหลด .env ก่อนสร้าง LineNotifier เพราะ notifier อ่าน token ตั้งแต่ตอนสร้าง
        load_dotenv(Path(__file__).parent / ".env")
        self.cfg = cfg or load_config()
        alert_cfg = self.cfg.get("alert", {})
        line_cfg = self.cfg.get("line", {})
        occ_cfg = self.cfg.get("occupancy", {})

        self.location = alert_cfg.get("location_name", "กาดกองต้า")
        self.conf = self.cfg.get("confidence", 0.4)
        self.tracker = line_cfg.get("tracker", "bytetrack.yaml")
        self.min_h_frac = line_cfg.get("min_box_height", 0.05)

        # แหล่งวิดีโอ: เลขกล้อง (int) หรือ path ไฟล์ (str)
        if source is None:
            source = self.cfg.get("camera_index", 0)
        self.source = source
        self.is_file = isinstance(source, str) and not str(source).isdigit()

        self.notifier = LineNotifier(cooldown_s=alert_cfg.get("cooldown_s", 30))

        self._model = None                 # โหลดครั้งแรกตอน start (เลี่ยงโหลด torch ตอน import)
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._jpeg = None                  # เฟรมล่าสุด encode JPEG (ให้เว็บสตรีม)
        self._frame = None                 # เฟรมล่าสุด BGR (ให้ CLI imshow)
        self.banner = ""
        self.banner_time = 0.0
        self._last_people = 0

        # นับ 2 อย่างพร้อมกัน: ความหนาแน่น (occupancy) + การสัญจรผ่านเส้น (line)
        self.occ = OccupancyCounter(
            occ_cfg.get("threshold", 3),
            occ_cfg.get("sustain_frames", 5),
            occ_cfg.get("hysteresis", 1),
        )
        self.line_counter = None           # init เมื่อรู้ขนาดเฟรมจริง

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    # ---------------- control ----------------
    def start(self):
        if self.running:
            return
        self._stop.clear()
        state.set_camera(starting=True, running=False, error=None)
        self._thread = threading.Thread(target=self._run, daemon=True, name="camera")
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3)
        self._thread = None
        with self._lock:
            self._jpeg = None
            self._frame = None
        state.publish(people=0, threshold=self.occ.threshold)
        state.set_camera(running=False, starting=False)

    def reset(self):
        self.occ.reset()
        self.line_counter = None
        self.banner = "RESET"
        self.banner_time = time.time()

    def send_now(self, count=None):
        """ส่งแจ้งเตือน LINE ทันที (ผู้ใช้กดยืนยัน/กดส่งเอง) — บังคับส่ง ข้าม cooldown"""
        count = self._last_people if count is None else count
        res = self._fire_alert(count, force=True)
        state.clear_pending()
        return res

    def bump_threshold(self, delta):
        self.occ.threshold = max(1, self.occ.threshold + delta)

    # ---------------- frames ----------------
    def get_jpeg(self):
        with self._lock:
            return self._jpeg

    def latest_frame(self):
        with self._lock:
            return None if self._frame is None else self._frame.copy()

    # ---------------- internals ----------------
    def _open_capture(self):
        """เว็บแคมบน Windows ใช้ DirectShow (เสถียรกว่า MSMF)"""
        if self.is_file:
            return cv2.VideoCapture(self.source)
        cap = cv2.VideoCapture(self.source, cv2.CAP_DSHOW)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        return cap

    @staticmethod
    def _draw_text(frame, lines, color=WHITE):
        """ข้อความซ้อนเงา อ่านง่ายทุกพื้นหลัง (อังกฤษ เพราะ OpenCV ไม่รองรับฟอนต์ไทย)"""
        y = 32
        for text in lines:
            cv2.putText(frame, text, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4)
            cv2.putText(frame, text, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
            y += 34

    def _fire_alert(self, count, extra="", force=False):
        res = self.notifier.send(
            format_crowd_alert(count, location=self.location, extra=extra), force=force)
        if res.get("success"):
            self.banner = f"LINE ALERT SENT ({count})"
            state.record_alert(count)
        elif res.get("reason") == "cooldown":
            self.banner = f"cooldown {res.get('wait_s')}s"
        else:
            self.banner = f"LINE failed: {res.get('reason')}"
        self.banner_time = time.time()
        print(f"[ALERT] count={count} -> {res}")
        return res

    def _process(self, frame):
        """ตรวจจับ + นับ + วาด + อัปเดต state + เช็คแจ้งเตือน สำหรับ 1 เฟรม"""
        h, w = frame.shape[:2]
        results = self._model.track(frame, persist=True, conf=self.conf,
                                    classes=[PERSON_CLASS_ID], tracker=self.tracker,
                                    verbose=False)
        boxes = results[0].boxes
        dets = []
        if boxes is not None and len(boxes) > 0:
            xyxy = boxes.xyxy.cpu().numpy()
            ids = boxes.id.cpu().numpy().astype(int) if boxes.id is not None else [-1] * len(xyxy)
            for (x1, y1, x2, y2), tid in zip(xyxy, ids):
                dets.append((x1, y1, x2, y2, int(tid)))
        count = len(dets)
        self._last_people = count

        for (x1, y1, x2, y2, tid) in dets:
            cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), GREEN, 2)
            if tid >= 0:
                cv2.putText(frame, f"#{tid}", (int(x1), int(y1) - 6),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, GREEN, 2)

        # (1) ความหนาแน่น — คนตอนนี้ ≥ เกณฑ์ ติดกันหลายเฟรม → ตั้งคำขอ "รออนุญาตส่ง LINE"
        #     ไม่ส่งเอง เพื่อประหยัดโควต้า LINE ฟรี (ผู้ใช้กดยืนยันบนหน้าเว็บก่อน)
        if self.occ.update(count):
            state.raise_pending(count)

        # (2) การสัญจร — นับคนเดินผ่านเส้น (ค่าเริ่มต้น = เส้นแนวตั้งฝั่งขวาจอ)
        if self.line_counter is None:
            lc = self.cfg.get("line", {})
            pa = (lc.get("ax", 0.8) * w, lc.get("ay", 0.05) * h)
            pb = (lc.get("bx", 0.8) * w, lc.get("by", 0.95) * h)
            self.line_counter = LineCounter(
                pa, pb, deadzone_px=lc.get("deadzone", 0.01) * w,
                invert=lc.get("invert", False))
        active = set()
        for (x1, y1, x2, y2, tid) in dets:
            if tid < 0 or (y2 - y1) < self.min_h_frac * h:
                continue
            fx, fy = (x1 + x2) / 2.0, y2   # จุดเท้า
            active.add(tid)
            self.line_counter.update(tid, fx, fy)
        self.line_counter.forget(active)

        cv2.line(frame, (int(self.line_counter.ax), int(self.line_counter.ay)),
                 (int(self.line_counter.bx), int(self.line_counter.by)), CYAN, 2)

        traffic = self.line_counter.in_count + self.line_counter.out_count
        state.publish(people=count, threshold=self.occ.threshold,
                      in_count=self.line_counter.in_count,
                      out_count=self.line_counter.out_count)

        self._draw_text(frame, [f"PEOPLE NOW: {count}  (THR {self.occ.threshold})",
                                f"TRAFFIC: {traffic}  (IN {self.line_counter.in_count} / OUT {self.line_counter.out_count})"])
        if self.banner and time.time() - self.banner_time < 4:
            cv2.putText(frame, self.banner, (12, h - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.8, RED, 4)
            cv2.putText(frame, self.banner, (12, h - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.8, WHITE, 2)

    def _run(self):
        try:
            if self._model is None:
                print("กำลังโหลดโมเดล YOLOv8 (ครั้งแรกอาจสักครู่)...")
                from ultralytics import YOLO   # import ในเธรด: เลี่ยงโหลด torch ตอน import โมดูล
                self._model = YOLO(self.cfg.get("model", "yolov8n.pt"))

            cap = self._open_capture()
            if not cap.isOpened():
                msg = f"เปิดกล้องไม่ได้ (source={self.source})"
                print("❌", msg)
                state.set_camera(running=False, starting=False, error=msg)
                return

            state.set_camera(running=True, starting=False, error=None)
            print("▶️  กล้องเริ่มทำงาน")
            fail_streak = 0
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    if self.is_file:
                        break
                    fail_streak += 1
                    if fail_streak in (3, 8):
                        cap.release()
                        cap = self._open_capture()
                    if fail_streak > 15:
                        state.set_camera(error="กล้องไม่ตอบสนอง — ปิดแอปที่แย่งกล้อง (Zoom/OBS) แล้วลองใหม่")
                        break
                    time.sleep(0.05)
                    continue
                fail_streak = 0

                self._process(frame)
                ok2, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                with self._lock:
                    self._frame = frame
                    if ok2:
                        self._jpeg = buf.tobytes()
            cap.release()
        except Exception as e:
            print(f"[CAM] error: {e}")
            state.set_camera(starting=False, error=str(e))
        finally:
            state.set_camera(running=False, starting=False)
