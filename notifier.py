"""Tells the users by email when something needs their attention."""

import logging
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage

PORT = 587
TIMEOUT = 15

LOGGER = logging.getLogger(__name__)


class Notifier:
    """Sends emails one at a time in its own thread, so that a slow mail server never delays a booking."""

    def __init__(self, host: str, user: str, password: str):
        """Send from the address of the given account. Without a host, nothing is sent."""
        self.host, self.user, self.password = host, user, password
        self.pool = ThreadPoolExecutor(max_workers=1)
        if not host:
            LOGGER.warning("There is no mail server, so nobody will be told about the failures")

    def class_failed(self, username: str, class_name: str, starts_at: datetime, reason: str) -> None:
        """Tell a user that they do not have a place in a class."""
        when = starts_at.strftime("%d/%m a las %H:%M")
        self.send(username, f"Sin plaza en {class_name} del {when}", f"{reason}.\n\nPuedes verlo en Mis clases.")

    def send(self, address: str, subject: str, text: str) -> None:
        """Queue an email."""
        if self.host:
            self.pool.submit(self._deliver, address, subject, text)

    def _deliver(self, address: str, subject: str, text: str) -> None:
        """Send an email. A failure is only logged: a notice must not affect the bookings."""
        try:
            message = EmailMessage()
            message["From"], message["To"], message["Subject"] = self.user, address, f"Prímer: {subject}"
            message.set_content(text)
            with smtplib.SMTP(self.host, PORT, timeout=TIMEOUT) as server:
                server.starttls(context=ssl.create_default_context())
                server.login(self.user, self.password)
                server.send_message(message)
        except Exception as error:
            LOGGER.warning("Could not send a notice: %s", type(error).__name__)
            LOGGER.debug("Stack trace", exc_info=True)
