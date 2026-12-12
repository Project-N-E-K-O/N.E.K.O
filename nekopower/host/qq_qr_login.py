"""Official QQ bot binding protocol, not personal QQ login.

Protocol reference: Tencent's openclaw-qqbot src/setup/login.ts and
@tencent-connect/qqbot-connector 1.2.0 (qqbot-session), inspected 2026-12-06.
Only protocol interoperability is implemented here; no downloaded code is executed.
Task keys/credentials stay in backend memory. Never log upstream bodies or URLs.
"""
from __future__ import annotations

import asyncio
import base64
import io
import secrets
import time
from urllib.parse import urlencode

import httpx
import qrcode
import qrcode.image.svg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class QQQrLogin:
    TTL = 300  # Local upper bound; QQ may expire the task earlier.

    def __init__(self, *, client_factory=None, clock=time.monotonic):
        self.client_factory = client_factory or httpx.AsyncClient
        self.clock = clock
        self.session: dict | None = None
        self._expiry_timer: asyncio.TimerHandle | None = None

    async def _post(self, endpoint: str, body: dict) -> dict:
        try:
            async with self.client_factory(timeout=10, follow_redirects=False) as client:
                response = await client.post("https://q.qq.com/lite/" + endpoint, json=body)
                response.raise_for_status()
                result = response.json()
            if result.get("retcode") != 0 or not isinstance(result.get("data"), dict):
                raise ValueError()
            return result["data"]
        except Exception:
            raise ValueError("qq_qr_unavailable") from None

    def cancel(self) -> None:
        self.session = None
        if self._expiry_timer:
            self._expiry_timer.cancel()
            self._expiry_timer = None

    def _expire(self, session_id: str) -> None:
        if self.session and self.session["id"] == session_id:
            # Erase the exchange key even if the browser never polls/cancels again.
            self.session.pop("key", None)
            self.session.pop("task_id", None)
            self.session["expires"] = self.clock()
        self._expiry_timer = None

    async def start(self, revision: int) -> dict:
        self.cancel()
        key = secrets.token_bytes(32)
        result = await self._post("create_bind_task", {"key": base64.b64encode(key).decode()})
        task_id = result.get("task_id")
        if not isinstance(task_id, str) or not task_id or len(task_id) > 2048:
            raise ValueError("qq_qr_unavailable")
        url = "https://q.qq.com/qqbot/openclaw/connect.html?" + urlencode(
            {"task_id": task_id, "source": "neko", "_wv": "2"}
        )
        image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
        output = io.BytesIO()
        image.save(output)
        self.session = {
            "id": secrets.token_urlsafe(24), "task_id": task_id, "key": key,
            "revision": revision, "expires": self.clock() + self.TTL, "next_poll": 0,
        }
        self._expiry_timer = asyncio.get_running_loop().call_later(
            self.TTL, self._expire, self.session["id"]
        )
        return {"session_id": self.session["id"], "state": "pending", "expires_in": self.TTL,
                "image": "data:image/svg+xml;base64," + base64.b64encode(output.getvalue()).decode()}

    async def poll(self, session_id: str) -> tuple[dict, dict | None]:
        session = self.session
        if not session or not secrets.compare_digest(session["id"], session_id):
            raise ValueError("qq_qr_session_missing")
        public = {"session_id": session_id, "state": "pending"}
        if self.clock() >= session["expires"]:
            self.cancel()
            return {**public, "state": "expired"}, None
        if self.clock() < session["next_poll"]:
            return public, None
        session["next_poll"] = self.clock() + 2
        result = await self._post("poll_bind_result", {"task_id": session["task_id"]})
        if self.session is not session:
            raise ValueError("qq_qr_session_missing")
        if self.clock() >= session["expires"] or result.get("status") == 3:
            self.cancel()
            return {**public, "state": "expired"}, None
        if result.get("status") != 2:
            return public, None
        self.cancel()
        try:
            encrypted = base64.b64decode(result["bot_encrypt_secret"], validate=True)
            secret = AESGCM(session["key"]).decrypt(encrypted[:12], encrypted[12:], None).decode()
            app_id = str(result["bot_appid"])
            if not app_id.isascii() or not app_id.isdigit() or len(app_id) > 32:
                raise ValueError()
            if not secret.strip() or len(secret) > 512:
                raise ValueError()
        except Exception:
            raise ValueError("qq_qr_invalid_result") from None
        # QR onboarding always binds the scanning account as DM owner. Identity
        # comes only from this official task, never poll input or an inbound sender.
        # Keep identity out of config/public output.
        return {**public, "state": "completed"}, {
            "app_id": app_id, "client_secret": secret.strip(), "sandbox": False,
            "revision": session["revision"],
            "user_openid": result.get("user_openid"),
        }
