"""Cliente mínimo de AimHarder: iniciar sesión, leer el horario, reservar y cancelar."""

import secrets
from datetime import date

import requests

LOGIN_URL = "https://aimharder.com"
BOX_URL = "https://themonkeybox.aimharder.com"
BOX_ID = 9824
TIMEOUT = 15

# Valores de bookState en la respuesta de book(), según el código de la propia web.
BOOKED = 1
WAITLISTED = 0
FULL = -1
TOO_EARLY = -4


class LoginError(Exception):
    """AimHarder no ha aceptado el usuario o la contraseña."""


class SessionExpired(Exception):
    """La sesión ha caducado (dura unos 30 minutos) y hay que volver a entrar."""


class AimHarder:
    def __init__(self, username: str, password: str):
        self.http = requests.Session()
        self.http.headers["X-Requested-With"] = "XMLHttpRequest"
        self._login(username, password)

    def _login(self, username: str, password: str) -> None:
        fingerprint = secrets.token_hex(25)
        response = self.http.post(
            f"{LOGIN_URL}/api/login",
            json={
                "username": username,
                "password": password,
                "fingerprint": fingerprint,
                "iniframe": 0,
            },
            timeout=TIMEOUT,
        )
        if response.status_code == 401:
            raise LoginError("Usuario o contraseña incorrectos")
        response.raise_for_status()

        try:
            token = response.json()["data"]["auth"]["refreshToken"]
        except (KeyError, TypeError):
            raise ConnectionError("AimHarder ha cambiado la respuesta del acceso") from None

        # Este segundo paso es el que deja la sesión en las cookies. La URL lleva el
        # token, así que los errores se sustituyen por uno que no la muestre.
        try:
            session = self.http.get(
                f"{LOGIN_URL}/setrefresh",
                params={
                    "redirect": f"{BOX_URL}/schedule",
                    "token": token,
                    "fingerprint": fingerprint,
                },
                timeout=TIMEOUT,
            )
        except requests.RequestException:
            raise ConnectionError("AimHarder no responde al abrir la sesión") from None
        if not session.ok:
            raise ConnectionError(f"AimHarder no ha abierto la sesión ({session.status_code})")

    def classes(self, day: date) -> list[dict]:
        return self._request("GET", "bookings", params={"day": f"{day:%Y%m%d}", "box": BOX_ID})["bookings"]

    def book(self, class_id: int, day: date) -> dict:
        # insist=0: si se ha agotado la tarifa, AimHarder avisa en vez de cobrar la clase aparte.
        return self._request("POST", "book", data={"id": class_id, "day": f"{day:%Y%m%d}", "insist": 0, "familyId": ""})

    def cancel(self, booking_id: int) -> dict:
        # late=0: si ya no se puede cancelar gratis, AimHarder avisa en vez de quitar el crédito.
        return self._request("POST", "cancelBook", data={"id": booking_id, "late": 0, "familyId": ""})

    def _request(self, method: str, action: str, **kwargs) -> dict:
        response = self.http.request(method, f"{BOX_URL}/api/{action}", timeout=TIMEOUT, **kwargs)
        response.raise_for_status()
        result = response.json()
        if result.get("sessionLost") == 1 or "logout" in result:
            raise SessionExpired
        return result
