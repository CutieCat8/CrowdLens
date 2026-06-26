#!/usr/bin/env python3
"""
โหมดเทอร์มินัล (fallback) — นับคนจากเว็บแคมในหน้าต่าง OpenCV โดยไม่ต้องใช้เว็บ

ปกติแนะนำให้ใช้ผ่านเว็บ:  python dashboard_server.py  แล้วกด "เปิดกล้อง" บนหน้าเว็บ
ไฟล์นี้มีไว้เป็นทางสำรองหน้างาน (เผื่อเว็บ/สตรีมมีปัญหา) — โชว์ภาพในหน้าต่าง OpenCV ตรง ๆ
ใช้แกนเดียวกัน (CameraWorker) จึงนับ/แจ้งเตือนเหมือนกันทุกอย่าง

ปุ่มลัด (กดที่หน้าต่างวิดีโอ):
  q ออก | t ทดสอบส่ง LINE ทันที | r รีเซ็ตตัวนับ | + / - ปรับเกณฑ์ความหนาแน่น

วิธีใช้:
  python webcam_counter.py                 # ใช้เว็บแคมตาม config
  python webcam_counter.py --source 1      # เลือกกล้องตัวที่ 1
  python webcam_counter.py --source clip.mp4   # ทดสอบกับไฟล์วิดีโอ
"""

import argparse
import sys
import time
from pathlib import Path

# บังคับ stdout เป็น UTF-8 กัน crash บน console Thai codepage (cp874) ที่ encode emoji ไม่ได้
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import cv2

from camera_worker import CameraWorker, load_config
from dashboard_state import state

KEY_ACTIONS = {
    ord("r"): lambda w: w.reset(),
    ord("t"): lambda w: w.test_alert(),
    ord("+"): lambda w: w.bump_threshold(1),
    ord("="): lambda w: w.bump_threshold(1),
    ord("-"): lambda w: w.bump_threshold(-1),
}


def main():
    ap = argparse.ArgumentParser(description="CrowdLens - terminal fallback (OpenCV window)")
    ap.add_argument("--source", default=None,
                    help="เลขกล้อง (0,1,...) หรือ path ไฟล์วิดีโอ (ไม่ใส่ = ใช้ค่าใน config)")
    ap.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    args = ap.parse_args()

    cfg = load_config(args.config)
    source = None
    if args.source is not None:
        source = int(args.source) if args.source.isdigit() else args.source

    worker = CameraWorker(cfg, source=source)
    if not worker.notifier.configured:
        print("⚠️  ยังไม่ได้ตั้ง LINE_CHANNEL_ACCESS_TOKEN ใน .env — นับได้ แต่ยังส่ง LINE ไม่ได้")

    worker.start()
    print("▶️  เริ่มทำงาน (กด q ที่หน้าต่างเพื่อออก)")
    try:
        while True:
            cam = state.camera()
            if cam.get("error"):
                print("❌", cam["error"])
                break
            if not worker.running and not cam.get("starting"):
                break

            frame = worker.latest_frame()
            if frame is not None:
                cv2.imshow("CrowdLens - People Counter", frame)
            else:
                time.sleep(0.03)

            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            action = KEY_ACTIONS.get(key)
            if action:
                action(worker)
    except KeyboardInterrupt:
        print("\nหยุดโดยผู้ใช้")
    finally:
        worker.stop()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
