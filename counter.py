#!/usr/bin/env python3
"""
ตัวนับ 2 แบบสำหรับ FLORP Demo
  - OccupancyCounter : นับจำนวนคนในเฟรม + ตัดสินใจว่าควร "แจ้งเตือน" เมื่อไร
  - LineCounter      : นับคนข้ามเส้นเสมือน แยกทิศ เข้า/ออก (ยกหลักการจากระบบจริง)
"""


class OccupancyCounter:
    """
    เฝ้าจำนวนคนในเฟรม แล้วบอกว่า "เพิ่งข้ามเกณฑ์อย่างมั่นใจ" หรือยัง

    ป้องกัน 2 อย่าง:
      - sustain_frames : ต้องเกินเกณฑ์ติดกันหลายเฟรมก่อน จึงนับว่าจริง (กันตรวจกระพริบ)
      - hysteresis     : เด้งได้ครั้งเดียว จนกว่าจำนวนจะลดต่ำกว่า threshold-hysteresis
                          จึง "ง้างไก" ใหม่ (กันเด้งรัวตอนคนวนอยู่แถวเกณฑ์)
    """

    def __init__(self, threshold=3, sustain_frames=5, hysteresis=1):
        self.threshold = threshold
        self.sustain_frames = sustain_frames
        self.hysteresis = hysteresis
        self._above = 0       # นับเฟรมที่เกินเกณฑ์ติดต่อกัน
        self._armed = True    # พร้อมเด้งหรือยัง

    def update(self, count):
        """อัปเดตจำนวนคนของเฟรมนี้ คืน True ครั้งเดียวเมื่อเพิ่งแตะเกณฑ์"""
        triggered = False
        if count >= self.threshold:
            self._above += 1
            if self._armed and self._above >= self.sustain_frames:
                self._armed = False
                triggered = True
        else:
            self._above = 0

        # ลดต่ำพอแล้ว → ง้างไกใหม่ พร้อมเด้งรอบหน้า
        if count < self.threshold - self.hysteresis:
            self._armed = True

        return triggered

    def reset(self):
        self._above = 0
        self._armed = True


class LineCounter:
    """นับการข้ามเส้น A-B แยกทิศ เข้า/ออก พร้อม de-dup ตาม track ID"""

    def __init__(self, p_a, p_b, deadzone_px=8.0, invert=False):
        self.ax, self.ay = p_a
        self.bx, self.by = p_b
        self.deadzone = deadzone_px
        self.invert = invert
        self.in_count = 0
        self.out_count = 0
        self._last_side = {}   # track_id -> ฝั่งล่าสุดที่ "มั่นใจ" (+1/-1)
        self._counted = {}     # track_id -> set ทิศที่นับไปแล้ว ('in'/'out') กันนับซ้ำตัวเดิม

    def _signed_distance(self, px, py):
        """ระยะมีเครื่องหมายจากเส้น (บอกทั้งฝั่งและระยะห่าง)"""
        dx, dy = self.bx - self.ax, self.by - self.ay
        length = (dx * dx + dy * dy) ** 0.5 or 1.0
        return ((px - self.ax) * dy - (py - self.ay) * dx) / length

    def update(self, track_id, px, py):
        """อัปเดตตำแหน่ง track หนึ่งตัว คืน 'in'/'out' ถ้าเพิ่งข้าม ไม่งั้น None"""
        d = self._signed_distance(px, py)
        if abs(d) < self.deadzone:
            return None  # คร่อมเส้นอยู่ ยังไม่ชี้ขาด
        side = 1 if d > 0 else -1
        prev = self._last_side.get(track_id)
        self._last_side[track_id] = side
        if prev is None or prev == side:
            return None  # เพิ่งเห็น หรือยังฝั่งเดิม
        direction = 'in' if side > prev else 'out'
        if self.invert:
            direction = 'out' if direction == 'in' else 'in'

        # กันนับซ้ำ: track เดิมนับ 'เข้า' ได้ครั้งเดียว และ 'ออก' ได้ครั้งเดียว
        # เดินข้ามไป-มาเกินนั้นไม่นับ จนกว่าจะออกเฟรมแล้ว track ID เปลี่ยน (ดู forget)
        counted = self._counted.setdefault(track_id, set())
        if direction in counted:
            return None
        counted.add(direction)

        if direction == 'in':
            self.in_count += 1
        else:
            self.out_count += 1
        return direction

    def forget(self, active_ids):
        """ลืม track ที่หายไป เพื่อไม่ให้ dict โตไม่จำกัด"""
        for tid in list(self._last_side.keys()):
            if tid not in active_ids:
                del self._last_side[tid]
                self._counted.pop(tid, None)   # ลืมประวัติการนับด้วย → เลขใหม่นับใหม่ได้

    @property
    def net(self):
        return self.in_count - self.out_count
