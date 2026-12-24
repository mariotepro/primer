"""Tests of the AimHarder client, with the network mocked."""

import json
from datetime import date
from unittest.mock import Mock, patch

import pytest
import requests

from aimharder import BOX_ID, AimHarder, LoginError, SessionExpired, explain
from conftest import box_class

DAY = date(2027, 1, 7)
TOKEN = "secret-token"
LOGIN_ANSWER = {"data": {"auth": {"refreshToken": TOKEN}}}


def response(answer=None, status=200):
    """Real response object with the given JSON and status."""
    result = requests.Response()
    result.status_code = status
    result.json = Mock(return_value=answer)
    result._content = json.dumps(answer).encode()
    return result


@pytest.fixture
def http():
    """Mocked HTTP session that accepts the sign-in."""
    with patch("aimharder.requests.Session") as session:
        session.return_value.headers = {}
        session.return_value.post.return_value = response(LOGIN_ANSWER)
        session.return_value.get.return_value = response()
        yield session.return_value


def test_sign_in_opens_the_session_with_the_token(http):
    # Invoke method
    AimHarder("ana", "clave", Mock())

    # Asserts
    credentials = http.post.call_args.kwargs["json"]
    params = http.get.call_args.kwargs["params"]
    assert (credentials["username"], credentials["password"]) == ("ana", "clave")
    assert params["token"] == TOKEN
    assert params["fingerprint"] == credentials["fingerprint"]


@pytest.mark.parametrize(
    ("answer", "status", "error"),
    [
        (None, 401, LoginError),
        (None, 500, requests.HTTPError),
        ({}, 200, ConnectionError),
        ({"data": None}, 200, ConnectionError),
    ],
)
def test_sign_in_rejected(http, answer, status, error):
    # Mock methods
    http.post.return_value = response(answer, status)

    # Asserts
    with pytest.raises(error):
        AimHarder("ana", "clave", Mock())
    http.get.assert_not_called()


def test_sign_in_answer_that_is_not_json(http):
    # Mock methods
    http.post.return_value.json.side_effect = requests.JSONDecodeError("", "", 0)

    # Asserts
    with pytest.raises(ConnectionError):
        AimHarder("ana", "clave", Mock())


@pytest.mark.parametrize("outcome", [requests.ConnectionError(f"/setrefresh?token={TOKEN}"), response(status=500)])
def test_session_errors_do_not_show_the_token(http, outcome):
    # Mock methods
    http.get.side_effect = [outcome]

    # Invoke method
    with pytest.raises(ConnectionError) as raised:
        AimHarder("ana", "clave", Mock())

    # Asserts
    assert TOKEN not in str(raised.value)
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


@pytest.mark.parametrize(
    ("method", "arguments", "verb", "path", "sent"),
    [
        ("classes", (DAY,), "GET", "bookings", {"params": {"day": "20270107", "box": BOX_ID}}),
        ("book", (7, DAY), "POST", "book", {"data": {"id": 7, "day": "20270107", "insist": 0, "familyId": ""}}),
        ("cancel", (9, False), "POST", "cancelBook", {"data": {"id": 9, "late": 0, "familyId": ""}}),
        ("cancel", (9, True), "POST", "cancelBook", {"data": {"id": 9, "late": 1, "familyId": ""}}),
    ],
)
def test_calls_to_the_box(http, method, arguments, verb, path, sent):
    # Data
    answer = {"bookings": [box_class(7, "19", "WOD")]}
    expected = answer["bookings"] if method == "classes" else answer

    # Mock methods
    http.request.return_value = response(answer)

    # Invoke method
    result = getattr(AimHarder("ana", "clave", Mock()), method)(*arguments)

    # Asserts
    call = http.request.call_args
    assert result == expected
    assert call.args[0] == verb
    assert call.args[1].endswith(f"/api/{path}")
    assert call.kwargs.items() >= sent.items()


@pytest.mark.parametrize(
    ("answer", "status", "error"),
    [
        ({"sessionLost": 1}, 200, SessionExpired),
        ({"logout": 1}, 200, SessionExpired),
        (None, 503, requests.HTTPError),
    ],
)
def test_box_errors(http, answer, status, error):
    # Data
    client = AimHarder("ana", "clave", Mock())

    # Mock methods
    http.request.return_value = response(answer, status)

    # Asserts
    with pytest.raises(error):
        client.classes(DAY)


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {},
        {"bookings": None},
        {"bookings": [{"id": 7}]},
        {"bookings": ["WOD"]},
        {"bookings": [{**box_class(7, "19", "WOD"), "timeid": ""}]},
        {"bookings": [{**box_class(7, "19", "WOD"), "timeid": None}]},
    ],
)
def test_a_schedule_with_another_format_is_a_connection_error(http, answer):
    # Data
    client = AimHarder("ana", "clave", Mock())

    # Mock methods
    http.request.return_value = response(answer)

    # Asserts
    with pytest.raises(ConnectionError, match="AimHarder ha cambiado"):
        client.classes(DAY)


def test_answers_are_recorded_without_secrets(http):
    # Data
    record = Mock()
    client = AimHarder("ana", "clave", record)

    # Mock methods
    http.request.side_effect = [
        response({"bookings": []}),
        response({"bookState": 1}),
        response({"cancelState": 1}),
        response({"bookings": None}),
        requests.Timeout("https://aimharder.com"),
    ]

    # Invoke method
    client.classes(DAY)
    client.book(7, DAY)
    client.cancel(9, False)
    with pytest.raises(ConnectionError):
        client.classes(DAY)
    with pytest.raises(requests.Timeout):
        client.book(7, DAY)

    # Asserts
    assert [call.args for call in record.call_args_list] == [
        ("book", "7 20270107", '200 {"bookState": 1}'),
        ("cancel", "9 0", '200 {"cancelState": 1}'),
        ("classes", "20270107", 'ConnectionError: 200 {"bookings": null}'),
        ("book", "7 20270107", "Timeout: no answer"),
    ]


def test_a_rejected_sign_in_only_records_its_code(http):
    # Data
    record = Mock()

    # Mock methods
    http.post.return_value = response({"username": "ana"}, 401)

    # Invoke method
    with pytest.raises(LoginError):
        AimHarder("ana", "clave", record)

    # Asserts
    record.assert_called_once_with("login", "", "LoginError: 401")


def test_a_session_that_does_not_open_is_not_recorded_with_the_previous_answer(http):
    # Data
    record = Mock()

    # Mock methods
    http.get.side_effect = requests.Timeout

    # Invoke method
    with pytest.raises(ConnectionError):
        AimHarder("ana", "clave", record)

    # Asserts
    record.assert_called_once_with("login", "", "ConnectionError: no answer")


@pytest.mark.parametrize("answer", [[], {"bookState": "1"}, {"bookState": -12, "errorMssg": ["No"]}])
def test_a_booking_with_another_format_is_a_connection_error(http, answer):
    # Data
    client = AimHarder("ana", "clave", Mock())

    # Mock methods
    http.request.return_value = response(answer)

    # Asserts
    with pytest.raises(ConnectionError, match="AimHarder ha cambiado"):
        client.book(7, DAY)


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (requests.ReadTimeout("https://aimharder.com"), "AimHarder no ha respondido bien (ReadTimeout)"),
        (requests.HTTPError(response=Mock(status_code=503)), "AimHarder no ha respondido bien (503)"),
        (LoginError("Usuario o contraseña incorrectos"), "Usuario o contraseña incorrectos"),
    ],
)
def test_errors_are_explained_without_addresses(error, text):
    # Invoke method
    explained = explain(error)

    # Asserts
    assert explained == text
