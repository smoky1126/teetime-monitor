from __future__ import annotations

import base64
import json
import logging
import smtplib
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import List, Optional

from .config import NotificationConfig
from .models import AlertPayload

logger = logging.getLogger(__name__)


def _format_text(title: str, payload: AlertPayload) -> str:
    lines = [
        f"[{title}]",
        f"Time (HKT): {payload.timestamp_hkt}",
    ]
    if payload.play_date:
        lines.append(f"Play Date: {payload.play_date.isoformat()} ({payload.play_date.strftime('%A')})")
    if payload.course:
        lines.append(f"Course: {payload.course}")
    if payload.tee_time:
        lines.append(f"Tee Time: {payload.tee_time}")
    if payload.message:
        lines.append(f"Details: {payload.message}")
    return "\n".join(lines)


class Notifier:
    """Dispatches alerts via ntfy push, Gmail SMTP (with screenshot), and/or WhatsApp."""

    def __init__(self, cfg: NotificationConfig) -> None:
        self.cfg = cfg

    def send(self, title: str, payload: AlertPayload) -> List[str]:
        delivered: List[str] = []
        body = _format_text(title, payload)

        if self.cfg.ntfy_enabled:
            try:
                self._send_ntfy(title, body, payload.screenshot_path)
                delivered.append("ntfy")
            except Exception as exc:
                logger.error("ntfy notification failed: %s", exc)

        if self.cfg.gmail_enabled:
            try:
                self._send_gmail(title, body, payload.screenshot_path)
                delivered.append("gmail")
            except Exception as exc:
                logger.error("Gmail notification failed: %s", exc)

        if self.cfg.whatsapp_enabled:
            try:
                self._send_whatsapp(body)
                delivered.append(f"whatsapp:{self.cfg.whatsapp_provider}")
            except Exception as exc:
                logger.error("WhatsApp notification failed: %s", exc)

        if not delivered:
            logger.info("Notification (log only): %s | %s", title, payload.message)
        return delivered

    def _send_ntfy(self, title: str, body: str, screenshot_path: Optional[str] = None) -> None:
        if not self.cfg.ntfy_topic:
            raise ValueError("NTFY_TOPIC must be set in .env")
        url = f"{self.cfg.ntfy_server}/{urllib.parse.quote(self.cfg.ntfy_topic, safe='')}"
        req = urllib.request.Request(
            url,
            data=body.encode("utf-8"),
            headers={
                "Title": f"KSC Golf: {title}",
                "Priority": "5",
                "Tags": "golf,rotating_light",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"ntfy HTTP {resp.status}")

        if screenshot_path:
            p = Path(screenshot_path)
            if p.exists() and p.is_file():
                img_req = urllib.request.Request(
                    url,
                    data=p.read_bytes(),
                    headers={
                        "Title": f"KSC Screenshot: {title}",
                        "Filename": p.name,
                        "Priority": "4",
                    },
                    method="PUT",
                )
                with urllib.request.urlopen(img_req, timeout=25) as resp:
                    if resp.status >= 400:
                        logger.warning("ntfy screenshot upload HTTP %d", resp.status)
        logger.info("Sent ntfy push notification to topic %s", self.cfg.ntfy_topic)

    def _send_gmail(self, subject: str, body: str, screenshot_path: Optional[str] = None) -> None:
        if not (self.cfg.gmail_from and self.cfg.gmail_to and self.cfg.gmail_app_password):
            raise ValueError("GMAIL_FROM, GMAIL_TO, and GMAIL_APP_PASSWORD must be set in .env")

        msg = EmailMessage()
        msg["Subject"] = f"[KSC Monitor] {subject}"
        msg["From"] = self.cfg.gmail_from
        msg["To"] = self.cfg.gmail_to
        msg.set_content(body)

        if screenshot_path:
            p = Path(screenshot_path)
            if p.exists() and p.is_file():
                msg.add_attachment(p.read_bytes(), maintype="image", subtype="png", filename=p.name)

        app_pw = self.cfg.gmail_app_password.replace(" ", "")
        last_err: Optional[Exception] = None
        for mode in ("ssl465", "starttls587"):
            try:
                if mode == "ssl465":
                    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
                        smtp.login(self.cfg.gmail_from, app_pw)
                        smtp.send_message(msg)
                else:
                    with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as smtp:
                        smtp.ehlo()
                        smtp.starttls()
                        smtp.ehlo()
                        smtp.login(self.cfg.gmail_from, app_pw)
                        smtp.send_message(msg)
                logger.info("Sent Gmail notification to %s via %s", self.cfg.gmail_to, mode)
                return
            except Exception as exc:
                last_err = exc
                logger.warning("Gmail %s attempt failed (%s: %s)", mode, type(exc).__name__, exc)
        assert last_err is not None
        raise last_err

    def _send_whatsapp(self, body: str) -> None:
        provider = self.cfg.whatsapp_provider
        if provider == "callmebot":
            if not (self.cfg.callmebot_phone and self.cfg.callmebot_apikey):
                raise ValueError("WHATSAPP_CALLMEBOT_PHONE and WHATSAPP_CALLMEBOT_APIKEY must be set in .env")
            qs = urllib.parse.urlencode(
                {
                    "phone": self.cfg.callmebot_phone,
                    "text": body,
                    "apikey": self.cfg.callmebot_apikey,
                }
            )
            url = f"https://api.callmebot.com/whatsapp.php?{qs}"
            with urllib.request.urlopen(url, timeout=20) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"CallMeBot HTTP {resp.status}")
            logger.info("Sent WhatsApp alert via CallMeBot")

        elif provider == "twilio":
            if not (self.cfg.twilio_sid and self.cfg.twilio_token and self.cfg.twilio_from and self.cfg.twilio_to):
                raise ValueError("Twilio WhatsApp env vars missing in .env")
            url = f"https://api.twilio.com/2010-04-01/Accounts/{self.cfg.twilio_sid}/Messages.json"
            data = urllib.parse.urlencode(
                {"From": self.cfg.twilio_from, "To": self.cfg.twilio_to, "Body": body}
            ).encode("utf-8")
            auth = base64.b64encode(f"{self.cfg.twilio_sid}:{self.cfg.twilio_token}".encode("utf-8")).decode("ascii")
            req = urllib.request.Request(url, data=data, headers={"Authorization": f"Basic {auth}"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"Twilio HTTP {resp.status}")
            logger.info("Sent WhatsApp alert via Twilio")

        elif provider == "meta_cloud":
            if not (self.cfg.meta_wa_phone_id and self.cfg.meta_wa_token and self.cfg.meta_wa_to):
                raise ValueError("Meta WhatsApp Cloud API env vars missing in .env")
            url = f"https://graph.facebook.com/v20.0/{self.cfg.meta_wa_phone_id}/messages"
            payload = json.dumps(
                {
                    "messaging_product": "whatsapp",
                    "to": self.cfg.meta_wa_to,
                    "type": "text",
                    "text": {"body": body},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {self.cfg.meta_wa_token}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"Meta WhatsApp HTTP {resp.status}")
            logger.info("Sent WhatsApp alert via Meta Cloud API")
        else:
            raise ValueError(f"Unsupported whatsapp_provider: {provider!r}")
