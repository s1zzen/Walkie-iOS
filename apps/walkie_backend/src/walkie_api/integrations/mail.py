import asyncio
import email.message
import logging
import smtplib
import typing as t

logger = logging.getLogger(__name__)


class MailUnavailable(Exception):
    pass


class MailSender(t.Protocol):
    async def send(self, to: str, subject: str, text: str) -> None: ...


class SmtpMailSender:
    """SMTP со STARTTLS (Gmail: smtp.gmail.com:587, пароль приложения)."""

    def __init__(self, host: str, port: int, user: str, password: str, sender: str) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._sender = sender or user

    async def send(self, to: str, subject: str, text: str) -> None:
        message = email.message.EmailMessage()
        message["From"] = self._sender
        message["To"] = to
        message["Subject"] = subject
        message.set_content(text)
        try:
            await asyncio.to_thread(self._send, message)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailUnavailable(str(exc)) from exc

    def _send(self, message: email.message.EmailMessage) -> None:
        with smtplib.SMTP(self._host, self._port, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(self._user, self._password)
            smtp.send_message(message)


class LogMailSender:
    """Fake: письмо только в лог."""

    async def send(self, to: str, subject: str, text: str) -> None:
        logger.info("mail to=%s subject=%s text=%s", to, subject, text)
