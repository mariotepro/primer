"""Tests of the notices, with the mail server mocked."""

import logging
from datetime import datetime
from unittest.mock import patch

import pytest

from notifier import Notifier

ANA = "ana@box.es"
SENDER = "avisos@box.es"
PASSWORD = "secreta"
STARTS = datetime(2027, 1, 7, 7, 30)


@pytest.fixture
def smtp():
    """Mocked mail server."""
    with patch("notifier.smtplib.SMTP") as server:
        yield server


def test_tells_the_user_which_class_failed_and_why(smtp):
    # Data
    notifier = Notifier("smtp.box.es", SENDER, PASSWORD)

    # Invoke method
    notifier.class_failed(ANA, "WOD", STARTS, "La clase está llena")
    notifier.pool.shutdown()

    # Asserts
    server = smtp.return_value.__enter__.return_value
    [message] = server.send_message.call_args.args
    assert [call[0] for call in server.method_calls] == ["starttls", "login", "send_message"]
    server.login.assert_called_once_with(SENDER, PASSWORD)
    assert (message["From"], message["To"]) == (SENDER, ANA)
    assert message["Subject"] == "Prímer: Sin plaza en WOD del 07/01 a las 07:30"
    assert "La clase está llena" in message.get_content()


def test_without_a_mail_server_nothing_is_sent(smtp):
    # Data
    notifier = Notifier("", "", "")

    # Invoke method
    notifier.class_failed(ANA, "WOD", STARTS, "La clase está llena")
    notifier.pool.shutdown()

    # Asserts
    smtp.assert_not_called()


def test_a_mail_error_does_not_stop_the_next_notice_and_hides_the_address(smtp, caplog):
    # Data
    caplog.set_level(logging.INFO)
    notifier = Notifier("smtp.box.es", SENDER, PASSWORD)
    works = smtp.return_value

    # Mock methods
    smtp.side_effect = [OSError(f"{ANA} rejected"), works]

    # Invoke method
    notifier.send(ANA, "uno", "texto")
    notifier.send(ANA, "dos", "texto")
    notifier.pool.shutdown()

    # Asserts
    assert works.__enter__.return_value.send_message.call_count == 1
    assert "OSError" in caplog.text
    assert ANA not in caplog.text
