from __future__ import annotations

import logging
import smtplib
from abc import ABC, abstractmethod
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from string import Template

log = logging.getLogger(__name__)
TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "verification.html"


class EmailSender(ABC):
    @abstractmethod
    def send_verification_code(self, email: str, code: str) -> None: ...

    @abstractmethod
    def send_notice(self, email: str, subject: str, body: str) -> None:
        """관리자 알림 등 일반 텍스트 메일."""


class SmtpEmailSender(EmailSender):
    """WEB-BE app/utils/auth.py 의 발송 로직. 실패는 로그만 남긴다 (기존 동작)."""

    def __init__(self, server: str, port: int, sender: str, password: str, template: Path = TEMPLATE):
        self._server, self._port, self._sender, self._password = server, port, sender, password
        self._template = template

    def _render(self, email: str, code: str) -> str:
        if self._template.exists():
            return Template(self._template.read_text(encoding="utf-8")).safe_substitute(email=email, code=code)
        return f"<p>Your verification code is <b>{code}</b></p>"

    def send_verification_code(self, email: str, code: str) -> None:
        msg = MIMEMultipart("alternative")
        msg["From"], msg["To"], msg["Subject"] = self._sender, email, "Verification Code"
        msg.attach(MIMEText(f"Your verification code is: {code}. It expires in 10 minutes.", "plain"))
        msg.attach(MIMEText(self._render(email, code), "html"))
        self._send(email, msg)

    def send_notice(self, email: str, subject: str, body: str) -> None:
        msg = MIMEText(body, "plain", "utf-8")
        msg["From"], msg["To"], msg["Subject"] = self._sender, email, subject
        self._send(email, msg)

    def _send(self, email: str, msg) -> None:
        try:
            with smtplib.SMTP(self._server, self._port, timeout=10) as smtp:
                smtp.starttls()
                smtp.login(self._sender, self._password)
                smtp.sendmail(self._sender, email, msg.as_string())
        except Exception as e:  # noqa: BLE001 - 발송 실패가 API 실패가 되지 않게
            log.warning("failed to send email to %s: %s", email, e)
