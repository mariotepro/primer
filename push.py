"""Sends the notices to the devices of the users, through the service of each browser (Web Push)."""

import base64
import json
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import urlsplit

import http_ece
import requests
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid02

from booker import box_now, note
from store import FROM_PRIMER, NOTICE_LASTS, Notice, Store

# The services of Chrome, Firefox, Safari and Edge. With any other address, a user could make the app call it.
ENDPOINT = re.compile(
    r"https://(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com"
    r"|[a-z0-9.-]+\.(push\.apple|notify\.windows)\.com)/[!-~]{1,1000}"
)
AUTH_BYTES = 16
# The services ask for a contact. This one is public.
CONTACT = "https://github.com/mariotepro/primer"
POLL_SECONDS = 1
TIMEOUT_SECONDS = 10
RETRY_AFTER = timedelta(minutes=1)
MAX_PARALLEL = 8
# The services accept a signature for one day at most, and Apple asks not to renew it often.
SIGNATURE_LASTS = 12 * 60 * 60
GONE = (requests.codes.not_found, requests.codes.gone)

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"


def decode(text: str) -> bytes:
    """Decode the base64 of the browsers, which has no padding."""
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def is_device(endpoint: str, p256dh: str, auth: str) -> bool:
    """Tell whether what a browser sends is really where to send notices."""
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(p256dh))
        return bool(ENDPOINT.fullmatch(endpoint)) and len(decode(auth)) == AUTH_BYTES
    except ValueError:
        return False


def signer(store: Store) -> Vapid02:
    """Return what signs the notices, which is created the first time."""
    new = Vapid02()
    new.generate_keys()
    vapid = Vapid02.from_pem(store.notice_key(new.private_pem()))
    # Its strict check rejects a contact that is a page of a website, which the standard allows.
    vapid.conf = {"no-strict": True}
    return vapid


def public_key(vapid: Vapid02) -> str:
    """Return the key that the browsers need to accept the notices."""
    point = vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(point).rstrip(b"=").decode()


class Sender:
    """Sends the notices that the rest of the app leaves in the database, so that nobody waits for them."""

    def __init__(self, store: Store):
        """Take the notices from the given store."""
        self.store = store
        self.vapid = signer(store)
        # Signature for each service, and until when it is used.
        self.signatures: dict[str, tuple[float, dict]] = {}

    def run(self) -> None:
        """Send forever."""
        pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL)
        while True:
            self.send_due(pool)
            time.sleep(POLL_SECONDS)

    def send_due(self, pool: ThreadPoolExecutor) -> None:
        """Send the notices that are waiting. Those that cannot be sent now are tried again later."""
        try:
            due = self.store.due_notices(box_now(), box_now() + RETRY_AFTER)
        except sqlite3.Error as error:
            LOGGER.warning("Could not read the notices: %s", error)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            return
        # It waits for all of them, so that they never pile up.
        list(pool.map(self._send_safely, due))

    def _send_safely(self, notice: Notice) -> None:
        """Send a notice. If it fails in any way, the others go on and this one is tried again."""
        try:
            self._send(notice)
        except Exception as error:
            LOGGER.warning("Could not send notice %s: %s", notice.id, type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)

    def _send(self, notice: Notice) -> None:
        """Send a notice and decide what to do with it from the answer."""
        code = self._post(notice)
        if code == requests.codes.too_many_requests or code >= requests.codes.internal_server_error:
            LOGGER.warning("Notice %s has to wait: error %s", notice.id, code)
            return
        if code in GONE:
            LOGGER.info("Notice %s: the device no longer accepts notices", notice.id)
            self.store.remove_device(notice.token_hash)
        else:
            self.store.remove_notice(notice.id)
        note(self.store, notice.username, FROM_PRIMER, "notice", {"title": notice.title, "code": code})

    def _post(self, notice: Notice) -> int:
        """Encrypt a notice for its device, give it to the service and return the code of the answer."""
        body = f"{notice.name}: {notice.body}" if notice.name else notice.body
        content = {"title": notice.title, "body": body, "page": notice.page}
        encrypted = http_ece.encrypt(
            json.dumps(content).encode(),
            private_key=ec.generate_private_key(ec.SECP256R1()),
            dh=decode(notice.p256dh),
            auth_secret=decode(notice.auth),
        )
        answer = requests.post(
            notice.endpoint,
            data=encrypted,
            headers={
                **self._signature(notice.endpoint),
                "Content-Encoding": "aes128gcm",
                "TTL": str(int(NOTICE_LASTS.total_seconds())),
                "Urgency": "high",
            },
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        return answer.status_code

    def _signature(self, endpoint: str) -> dict:
        """Return the header that proves to a service that the notice comes from this app."""
        address = urlsplit(endpoint)
        service = f"{address.scheme}://{address.netloc}"
        until, header = self.signatures.get(service, (0, {}))
        if time.time() >= until:
            until = time.time() + SIGNATURE_LASTS
            # It is valid for longer than it is used, in case the clocks do not agree.
            claims = {"aud": service, "sub": CONTACT, "exp": int(until) + 60 * 60}
            header = self.vapid.sign(claims)
            self.signatures[service] = until, header
        return header
