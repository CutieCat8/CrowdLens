#!/usr/bin/env python3
"""
สถานะกลางที่แชร์ระหว่าง 'ลูปกล้อง' (ฝั่งเขียน) กับ 'เว็บเซิร์ฟเวอร์ dashboard' (ฝั่งอ่าน)

ทำไมต้องมีไฟล์นี้:
  ลูปกล้องใน webcam_counter.py วิ่งบนเธรดหลัก ส่วน Flask วิ่งคนละเธรด
  ทั้งคู่ต้องเห็น "ตัวเลขล่าสุด" ชุดเดียวกัน จึงรวมไว้ที่เดียว มี Lock กันอ่าน-เขียนชนกัน
  วิธีนี้แยกหน้าที่ชัด: เว็บไม่ต้องไปยุ่งกับ YOLO/กล้องเลย แค่อ่าน state ก้อนเดียว
"""

import threading
import time
from collections import deque


class CrowdState:
    """เก็บ snapshot ล่าสุด + ประวัติสำหรับกราฟ + ฟีดการแจ้งเตือน (thread-safe)"""

    def __init__(self, history_seconds=300, sample_every_s=1.0, max_alerts=20):
        self._lock = threading.Lock()
        self._sample_every_s = sample_every_s   # เก็บจุดกราฟทุกกี่วินาที (ลูปวิ่งเร็วกว่านั้นมาก)
        self._last_sample_t = 0.0
        # ประวัติแบบ rolling ~history_seconds วินาที — deque ลืมจุดเก่าให้เอง ไม่บวมไม่จำกัด
        self._history = deque(maxlen=int(history_seconds / sample_every_s))
        self._alerts = deque(maxlen=max_alerts)
        self._camera = {"running": False, "starting": False, "error": None}
        # คำขอแจ้งเตือนที่ "รออนุญาต" — ตรวจเจอความหนาแน่นแล้ว ยังไม่ส่งจนกว่าผู้ใช้กดยืนยัน
        # (ออกแบบเพื่อประหยัดโควต้า LINE ฟรี — ไม่ส่งอัตโนมัติ)
        self._pending = {"active": False, "count": 0, "t": 0}
        self._snap = {
            "people": 0,         # คนในเฟรมตอนนี้ (occupancy — แม่น นับสดจากเฟรม)
            "in_count": 0,       # สะสมคนเดินผ่านเส้นเข้า
            "out_count": 0,      # สะสมคนเดินผ่านเส้นออก
            "traffic": 0,        # การสัญจรรวม = in + out (นับทุกการข้าม ไม่ใช่หัวคนไม่ซ้ำ)
            "threshold": 0,      # เกณฑ์ความหนาแน่นที่จะยิงแจ้งเตือน
            "value": 0,          # = people (ใช้ตัดสินสถานะความหนาแน่น)
            "status": "idle",    # idle | normal | warning | alert
            "updated_at": 0.0,   # epoch ms ของอัปเดตล่าสุด (ให้หน้าเว็บรู้ว่ายัง live อยู่)
        }

    @staticmethod
    def _status_for(value, threshold):
        """แปลงตัวเลขเป็นระดับความหนาแน่น เพื่อให้หน้าเว็บเลือกสีได้โดยไม่ต้องคิดเอง"""
        if threshold <= 0:
            return "normal"
        if value >= threshold:
            return "alert"        # ถึงเกณฑ์ = แดง (ตรงกับเงื่อนไขที่ยิง LINE)
        if value >= threshold - 1:
            return "warning"      # ใกล้เกณฑ์ = เหลือง
        return "normal"           # ปกติ = เขียว

    def publish(self, people, threshold, in_count=0, out_count=0):
        """
        เรียกจากลูปกล้องทุกเฟรม — นับ 2 อย่างพร้อมกัน:
          • people = ความหนาแน่นตอนนี้ (ใช้ตัดสินสถานะ + ยิงแจ้งเตือน)
          • in/out = การสัญจรสะสม (traffic) ผ่านเส้น
        เก็บ "จุดกราฟ" แบบเว้นจังหวะ (1 วิ/จุด) เพื่อไม่ให้ประวัติบวมตามเฟรมเรต
        """
        now = time.time()
        with self._lock:
            self._snap.update(
                people=people, threshold=threshold,
                in_count=in_count, out_count=out_count, traffic=in_count + out_count,
                value=people, status=self._status_for(people, threshold),
                updated_at=now * 1000,
            )
            if now - self._last_sample_t >= self._sample_every_s:
                self._last_sample_t = now
                self._history.append((int(now * 1000), people))

    def record_alert(self, count):
        """บันทึกว่าเพิ่งยิง LINE แจ้งเตือนสำเร็จ (ไว้โชว์เป็นฟีดบน dashboard)"""
        with self._lock:
            self._alerts.appendleft({"t": int(time.time() * 1000), "count": count})

    def raise_pending(self, count):
        """ตรวจเจอความหนาแน่น → ตั้งคำขอรออนุญาต (ถ้ายังไม่มีค้างอยู่) ไม่ส่ง LINE เอง"""
        with self._lock:
            if not self._pending["active"]:
                self._pending = {"active": True, "count": count, "t": int(time.time() * 1000)}

    def clear_pending(self):
        """เคลียร์คำขอ (ผู้ใช้กดส่ง หรือกดไม่ส่ง)"""
        with self._lock:
            self._pending = {"active": False, "count": 0, "t": 0}

    def set_camera(self, **fields):
        """อัปเดตสถานะกล้อง (running/starting/error) เฉพาะคีย์ที่ส่งมา ให้หน้าเว็บรู้ว่ากล้องเปิดอยู่ไหม"""
        with self._lock:
            self._camera.update(fields)

    def camera(self):
        """อ่านสถานะกล้องอย่างเดียว (ใช้ในลูปสตรีมวิดีโอ เลี่ยง copy snapshot เต็มก้อน)"""
        with self._lock:
            return dict(self._camera)

    def snapshot(self):
        """อ่านสถานะทั้งหมดเป็น dict ครบจบในครั้งเดียว พร้อมแปลงเป็น JSON ได้เลย"""
        with self._lock:
            snap = dict(self._snap)
            snap["history"] = [{"t": t, "v": v} for t, v in self._history]
            snap["alerts"] = list(self._alerts)
            snap["camera"] = dict(self._camera)
            snap["pending"] = dict(self._pending)
            return snap


# instance เดียวที่ทั้งโปรเจกต์ import ไปใช้ร่วมกัน (single source of truth)
state = CrowdState()
