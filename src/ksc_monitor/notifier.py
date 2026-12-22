from __future__ import annotations

import base64
import json
import logging
import smtplib
import urllib.parse
import urllib.request
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .config import NotificationConfig
from .models import AlertPayload

logger = logging.getLogger(__name__)


def _sanitize_header(value: str) -> str:
    """Ensure HTTP header values are single-line ASCII-safe for urllib/http.client."""
    cleaned = " ".join(str(value).replace("\u2014", "-").replace("\u2013", "-").splitlines()).strip()
    return cleaned.encode("ascii", errors="ignore").decode("ascii")


def _format_ntfy_compact_message(payload: AlertPayload) -> str:
    """Single-line lock-screen summary for ntfy Message header."""
    parts: List[str] = []
    if payload.play_date:
        parts.append(f"{payload.play_date.strftime('%a %d %b')} ({payload.play_date.isoformat()})")
    if payload.course:
        parts.append(f"{payload.course} Course")
    if payload.tee_time:
        parts.append(payload.tee_time)
    prefix = " | ".join(parts)
    if payload.message:
        return _sanitize_header(payload.message)
    return _sanitize_header(prefix or "KSC Monitor alert")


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
                self._send_ntfy(title, body, payload)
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

    def _send_ntfy(
        self,
        title: str,
        body: str,
        payload: AlertPayload,
        *,
        topic_override: Optional[str] = None,
        actions_enabled_override: Optional[bool] = None,
    ) -> None:
        topic = (topic_override or self.cfg.ntfy_topic).strip()
        if not topic:
            raise ValueError("NTFY_TOPIC must be set in .env")
        url = f"{self.cfg.ntfy_server}/{urllib.parse.quote(topic, safe='')}"

        status = (payload.status or "").lower()
        if status == "watchdog_error":
            priority = "4"
            tags = "warning,wrench"
        elif status == "watchdog_recovered":
            priority = "3"
            tags = "white_check_mark"
        else:
            priority = "5"
            tags = "golf,rotating_light"

        safe_title = _sanitize_header(title)
        actions_on = self.cfg.ntfy_actions_enabled if actions_enabled_override is None else actions_enabled_override
        actions_header = (
            _sanitize_header("; ".join(payload.ntfy_actions[:3]))
            if (actions_on and payload.ntfy_actions)
            else ""
        )
        shot = Path(payload.screenshot_path) if payload.screenshot_path else None
        if shot is not None and shot.exists() and shot.is_file():
            try:
                put_headers = {
                    "Title": safe_title,
                    "Message": _format_ntfy_compact_message(payload),
                    "Filename": _sanitize_header(shot.name),
                    "Priority": priority,
                    "Tags": tags,
                }
                if actions_header:
                    put_headers["Actions"] = actions_header
                img_req = urllib.request.Request(
                    url,
                    data=shot.read_bytes(),
                    headers=put_headers,
                    method="PUT",
                )
                with urllib.request.urlopen(img_req, timeout=25) as resp:
                    if resp.status >= 400:
                        raise RuntimeError(f"ntfy PUT HTTP {resp.status}")
                logger.info("Sent combined ntfy push + screenshot to topic %s", topic)
                return
            except Exception as exc:
                logger.warning("Combined ntfy image push failed (%s); falling back to text-only push.", exc)

        post_headers = {
            "Title": safe_title,
            "Priority": priority,
            "Tags": tags,
        }
        if actions_header:
            post_headers["Actions"] = actions_header
        req = urllib.request.Request(
            url,
            data=body.encode("utf-8"),
            headers=post_headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"ntfy HTTP {resp.status}")
        logger.info("Sent ntfy push notification to topic %s", topic)

    def send_ntfy_only(
        self,
        title: str,
        payload: AlertPayload,
        *,
        topic: str,
        actions_enabled: bool = True,
    ) -> bool:
        """Send an isolated ntfy alert directly to a specific subscriber topic."""
        body = _format_text(title, payload)
        try:
            self._send_ntfy(
                title,
                body,
                payload,
                topic_override=topic,
                actions_enabled_override=actions_enabled,
            )
            return True
        except Exception as exc:
            logger.error("Subscriber ntfy notification failed (%s): %s", topic, exc)
            return False

    def build_slot_ntfy_actions(
        self,
        play_date: date,
        course: str,
        tee_times: Sequence[str],
        pause_minutes: int = 30,
        *,
        cmd_topic_override: Optional[str] = None,
        actions_enabled_override: Optional[bool] = None,
    ) -> Tuple[str, ...]:
        """Build up to 3 interactive iPhone/Android ntfy HTTP action buttons."""
        actions_on = self.cfg.ntfy_actions_enabled if actions_enabled_override is None else actions_enabled_override
        cmd_topic = (cmd_topic_override or self.cfg.effective_ntfy_cmd_topic).strip()
        if not (actions_on and cmd_topic):
            return ()
        if cmd_topic_override is None and not self.cfg.ntfy_enabled:
            return ()
        cmd_url = f"{self.cfg.ntfy_server}/{urllib.parse.quote(cmd_topic, safe='')}"
        d_str = play_date.isoformat()
        times_clean = [t.strip() for t in tee_times if t.strip()]
        if not times_clean:
            return ()
        times_token = "+".join(times_clean)
        ignore_label = f"Ignore {times_clean[0]}" if len(times_clean) == 1 else f"Ignore {len(times_clean)} slots"
        day_label = f"Skip {play_date.strftime('%a %d %b')}"
        return (
            f"http, {ignore_label}, {cmd_url}, method=POST, body=ignore_slots|{d_str}|{course}|{times_token}, clear=true",
            f"http, {day_label}, {cmd_url}, method=POST, body=skip_date|{d_str}, clear=true",
            f"http, Taking it ({pause_minutes}m), {cmd_url}, method=POST, body=pause|{pause_minutes}, clear=true",
        )

    def build_test_ntfy_actions(
        self,
        *,
        cmd_topic_override: Optional[str] = None,
        actions_enabled_override: Optional[bool] = None,
    ) -> Tuple[str, ...]:
        actions_on = self.cfg.ntfy_actions_enabled if actions_enabled_override is None else actions_enabled_override
        cmd_topic = (cmd_topic_override or self.cfg.effective_ntfy_cmd_topic).strip()
        if not (actions_on and cmd_topic):
            return ()
        if cmd_topic_override is None and not self.cfg.ntfy_enabled:
            return ()
        cmd_url = f"{self.cfg.ntfy_server}/{urllib.parse.quote(cmd_topic, safe='')}"
        return (
            f"http, Ignore (test), {cmd_url}, method=POST, body=test_ack|ignore, clear=true",
            f"http, Skip Day (test), {cmd_url}, method=POST, body=test_ack|skip_day, clear=true",
            f"http, Taking it (test), {cmd_url}, method=POST, body=test_ack|pause, clear=true",
        )

    def poll_ntfy_commands(
        self,
        since_ts: int,
        *,
        cmd_topic_override: Optional[str] = None,
        actions_enabled_override: Optional[bool] = None,
    ) -> List[Tuple[str, int, str]]:
        """Poll private ntfy command topic over outbound HTTPS for user button taps."""
        actions_on = self.cfg.ntfy_actions_enabled if actions_enabled_override is None else actions_enabled_override
        cmd_topic = (cmd_topic_override or self.cfg.effective_ntfy_cmd_topic).strip()
        if not (actions_on and cmd_topic):
            return []
        if cmd_topic_override is None and not self.cfg.ntfy_enabled:
            return []
        since_param = str(max(1, int(since_ts)))
        url = f"{self.cfg.ntfy_server}/{urllib.parse.quote(cmd_topic, safe='')}/json?poll=1&since={since_param}"
        req = urllib.request.Request(url, method="GET")
        out: List[Tuple[str, int, str]] = []
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_text = resp.read().decode("utf-8", errors="replace")
        for line in raw_text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("event") != "message":
                continue
            msg_id = str(obj.get("id") or "").strip()
            msg_time = int(obj.get("time") or 0)
            msg_body = str(obj.get("message") or "").strip()
            if msg_id and msg_body:
                out.append((msg_id, msg_time, msg_body))
        return out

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
