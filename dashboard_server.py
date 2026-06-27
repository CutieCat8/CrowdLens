#!/usr/bin/env python3
"""
เว็บเซิร์ฟเวอร์ dashboard — เปิดดูได้ตลอด และคุมกล้องจากในเว็บได้

บทบาท:
  • เสิร์ฟหน้าเว็บ + GET /api/live (ตัวเลข/กราฟ/สถานะกล้อง) ให้ทุกเครื่องในวง LAN
  • คุมกล้อง: POST /api/camera/start, /stop  (กล้องรันใน process เดียวกับเว็บ)
  • แจ้งเตือน: POST /api/alert/send (ส่ง LINE), /api/alert/dismiss (ยกเลิกคำขอ)
  • สตรีมภาพสด: GET /video_feed (MJPEG) เอาเฟรมจาก CameraWorker ไปแสดงบนหน้าเว็บ

ดีไซน์: เปิดเว็บก่อนได้เลย ตัวเลข/ภาพจะเริ่มเมื่อ "กดเปิดกล้อง" บนหน้าเว็บ

รัน:  python dashboard_server.py        # ใช้พอร์ตจาก config.yaml (ค่าเริ่มต้น 8000)
"""

import socket
import sys
import time
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

from camera_worker import CameraWorker, load_config
from dashboard_state import state

_STATIC = Path(__file__).parent / "static"


def lan_ip():
    """หา IP ของเครื่องในวง LAN เพื่อบอก URL ให้เครื่องอื่นเปิด (ไม่ได้ส่งข้อมูลจริง)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def create_app(worker):
    app = Flask(__name__, static_folder=None)

    @app.route("/")
    def index():
        return send_from_directory(_STATIC, "dashboard.html")

    @app.get("/api/live")
    def api_live():
        # สแนปช็อตเดียวจบ: เลขปัจจุบัน + ประวัติกราฟ + ฟีดแจ้งเตือน + สถานะกล้อง
        return jsonify(state.snapshot())

    @app.post("/api/camera/start")
    def camera_start():
        worker.start()
        return jsonify(state.camera())

    @app.post("/api/camera/stop")
    def camera_stop():
        worker.stop()
        return jsonify(state.camera())

    @app.post("/api/alert/send")
    def alert_send():
        # ยืนยันส่ง LINE (จากป็อปอัพ หรือปุ่ม "แจ้งเตือนตอนนี้") — บังคับส่งทันที
        body = request.get_json(silent=True) or {}
        res = worker.send_now(body.get("count"))
        return jsonify(res), (200 if res.get("success") else 400)

    @app.post("/api/alert/dismiss")
    def alert_dismiss():
        # ผู้ใช้กด "ไม่ส่ง" — เคลียร์คำขอ ไม่ใช้โควต้า
        state.clear_pending()
        return ("", 204)

    @app.get("/video_feed")
    def video_feed():
        # MJPEG: ส่งเฟรม JPEG ต่อเนื่อง หน้าเว็บเอาไปใส่ <img> ได้เลย
        def gen():
            while True:
                jpeg = worker.get_jpeg()
                if jpeg is None:
                    cam = state.camera()
                    if not cam["running"] and not cam["starting"]:
                        break          # กล้องปิดแล้ว → จบสตรีม
                    time.sleep(0.05)
                    continue
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n")
                time.sleep(0.035)       # ~28 fps พอ ไม่กิน CPU เกิน
        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")

    return app


def run(host="0.0.0.0", port=8000):
    worker = CameraWorker(load_config())
    if not worker.notifier.configured:
        print("⚠️  ยังไม่ได้ตั้ง LINE_CHANNEL_ACCESS_TOKEN ใน .env — นับได้ แต่ยังส่ง LINE ไม่ได้")
    print(f"🖥️  CrowdLens dashboard: http://{lan_ip()}:{port}   (เครื่องนี้: http://127.0.0.1:{port})")
    print("    เปิดหน้านี้ได้เลย แล้วกดปุ่ม 'เปิดกล้อง' บนหน้าเว็บเพื่อเริ่มนับ")
    # threaded=True : รองรับหลายเครื่องเปิดพร้อมกัน + สตรีมวิดีโอค้างไว้พร้อมรับ poll/คำสั่ง
    create_app(worker).run(host=host, port=port, threaded=True, use_reloader=False, debug=False)


def _port_from_config():
    try:
        return load_config().get("dashboard", {}).get("port", 8000)
    except Exception:
        return 8000


if __name__ == "__main__":
    # บังคับ stdout เป็น UTF-8 กัน crash บน console Thai codepage (cp874) ที่ encode emoji ไม่ได้
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    run(port=_port_from_config())
