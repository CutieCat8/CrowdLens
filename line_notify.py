#!/usr/bin/env python3
"""
ส่งข้อความแจ้งเตือนเข้า LINE OA ผ่าน Messaging API (broadcast)
ใช้แพตเทิร์นเดียวกับระบบจริง: POST /v2/bot/message/broadcast + Bearer token
"""

import os
import time
from datetime import datetime

import requests

LINE_BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"


def format_crowd_alert(count, location="กาดกองต้า", extra=""):
    """ข้อความแจ้งเตือนหน้าตาเดียวกับระบบจริง (สไตล์ earlyWarningService)"""
    now = datetime.now().strftime("%H:%M")
    return (
        f"แจ้งเตือนความหนาแน่น — {location}\n\n"
        f"ตรวจพบคนในพื้นที่ประมาณ {count} คน{extra}\n"
        f"เวลา: {now} น.\n\n"
        f"คำแนะนำ:\n"
        f"• พิจารณาเพิ่มเจ้าหน้าที่ดูแล\n"
        f"• จัดช่องทางเดินให้ชัดเจน\n\n"
        f"(ข้อมูลจากระบบอัตโนมัติ — FLORP Demo)"
    )


class LineNotifier:
    """ส่ง broadcast พร้อม cooldown กันสแปม"""

    def __init__(self, token=None, cooldown_s=30):
        self.token = token or os.getenv("LINE_CHANNEL_ACCESS_TOKEN")
        self.cooldown_s = cooldown_s
        self._last_sent = 0.0

    @property
    def configured(self):
        return bool(self.token)

    def send(self, text, force=False):
        """
        ส่งข้อความเข้า LINE คืน dict สรุปผล
        force=True : ข้าม cooldown (ใช้ตอนกดปุ่มทดสอบ)
        """
        if not self.configured:
            return {"success": False, "reason": "no_token"}

        now = time.time()
        if not force and (now - self._last_sent) < self.cooldown_s:
            wait = round(self.cooldown_s - (now - self._last_sent), 1)
            return {"success": False, "reason": "cooldown", "wait_s": wait}

        try:
            resp = requests.post(
                LINE_BROADCAST_URL,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
                json={"messages": [{"type": "text", "text": text}]},
                timeout=10,
            )
            if resp.status_code == 200:
                self._last_sent = now
                return {"success": True}
            return {
                "success": False,
                "reason": f"http_{resp.status_code}",
                "detail": resp.text[:200],
            }
        except requests.RequestException as e:
            return {"success": False, "reason": "network", "detail": str(e)}
