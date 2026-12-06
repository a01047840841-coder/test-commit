"""Browser Web Push: subscriptions are per member, each inbox event reaches each browser once."""
import dataclasses
import datetime as dt
import json

import pytest


def browser(n=1):
    return {
        "endpoint": f"https://push.example.test/send/browser-{n}",
        "keys": {"p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlUls0VJXg7A8u-Ts1XbjhazAkj7I99e8QcYP7DkM",
                 "auth": "tBHItJI5svbpez7KI4CCXg"},
        "expirationTime": None,
    }


@pytest.fixture
def push_on(monkeypatch):
    from api import config

    monkeypatch.setattr(config, "settings", dataclasses.replace(
        config.settings, vapid_public_key="BPublicKeyForTestsOnly", vapid_private_key="private-key-for-tests",
        vapid_subject="mailto:team@example.test", push_click_url="/notifications?code={code}",
    ))


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code
        self.text = ""
        self.headers = {}


@pytest.fixture
def sent(monkeypatch):
    """Records webpush calls; set `sent.status` to make the push service answer with an HTTP error."""
    from pywebpush import WebPushException
    from api import push

    class Calls(list):
        status = None

        def set_status(self, status):
            self.status = status

    calls = Calls()

    def fake_webpush(**kwargs):
        calls.append(kwargs)
        if calls.status:
            raise WebPushException("push failed", response=FakeResponse(calls.status))

    monkeypatch.setattr(push, "webpush", fake_webpush)
    return calls


def signup(client, username):
    result = client.post("/auth/signup", json={"username": username, "password": "test-password-123"})
    assert result.status_code == 201, result.text
    return {"Authorization": f"Bearer {result.json()['access_token']}"}


def subscribe(client, headers, n=1):
    return client.put("/me/push-subscriptions", headers=headers, json=browser(n))


def due_event(client, headers, add_notice, days=7):
    add_notice(days_until=days)
    assert client.put("/me/notification-preferences", headers=headers, json={"enabled": True}).status_code == 200


def run_worker():
    from api import worker
    return worker.tick()


def test_public_key_reports_disabled_without_vapid_keys(client):
    assert client.get("/push/public-key").json() == {"enabled": False, "public_key": None}


def test_public_key_is_available_without_login(client, push_on):
    assert client.get("/push/public-key").json() == {"enabled": True, "public_key": "BPublicKeyForTestsOnly"}


def test_subscribe_requires_login(client, push_on):
    assert client.put("/me/push-subscriptions", json=browser()).status_code == 401


def test_subscribe_reports_unavailable_push(client, auth_headers):
    response = subscribe(client, auth_headers)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "PUSH_UNAVAILABLE"


@pytest.mark.parametrize("change", [
    {"endpoint": "http://push.example.test/insecure"},
    {"keys": {"p256dh": "not base64 url!!!!!!!!", "auth": "tBHItJI5svbpez7KI4CCXg"}},
    {"keys": {"p256dh": browser()["keys"]["p256dh"], "auth": "short"}},
])
def test_subscribe_rejects_invalid_browser_subscription(client, auth_headers, push_on, change):
    assert client.put("/me/push-subscriptions", headers=auth_headers, json={**browser(), **change}).status_code == 422


def test_subscribe_is_idempotent_and_list_hides_keys(client, auth_headers, push_on):
    assert subscribe(client, auth_headers).status_code == 201
    assert subscribe(client, auth_headers).status_code == 200
    result = client.get("/me/push-subscriptions", headers=auth_headers).json()
    assert result["enabled"] is True
    assert len(result["items"]) == 1
    assert not {"endpoint", "p256dh", "auth"} & set(result["items"][0])


def test_shared_browser_moves_to_the_member_who_logged_in_last(client, auth_headers, push_on):
    other = signup(client, "push_other")
    assert subscribe(client, auth_headers).status_code == 201
    assert subscribe(client, other).status_code == 200
    assert client.get("/me/push-subscriptions", headers=auth_headers).json()["items"] == []
    assert len(client.get("/me/push-subscriptions", headers=other).json()["items"]) == 1


def test_unsubscribe_removes_only_the_callers_browser(client, auth_headers, push_on):
    other = signup(client, "push_other")
    subscribe(client, auth_headers)
    body = {"endpoint": browser()["endpoint"]}
    assert client.request("DELETE", "/me/push-subscriptions", headers=other, json=body).status_code == 204
    assert len(client.get("/me/push-subscriptions", headers=auth_headers).json()["items"]) == 1
    assert client.request("DELETE", "/me/push-subscriptions", headers=auth_headers, json=body).status_code == 204
    assert client.get("/me/push-subscriptions", headers=auth_headers).json()["items"] == []


def test_due_event_is_pushed_once_to_each_browser(client, auth_headers, add_notice, push_on, sent):
    due_event(client, auth_headers, add_notice, days=7)
    subscribe(client, auth_headers, 1)
    subscribe(client, auth_headers, 2)
    assert run_worker() == 1
    assert {call["subscription_info"]["endpoint"] for call in sent} == {browser(1)["endpoint"], browser(2)["endpoint"]}
    payload = json.loads(sent[0]["data"])
    assert payload["type"] == "deadline"
    assert payload["title"] == "[마감 7일 전] notice-1 장학금"
    assert payload["days_before"] == 7
    assert payload["url"] == "/notifications?code=notice-1"
    assert sent[0]["vapid_claims"] == {"sub": "mailto:team@example.test"}
    run_worker()
    assert len(sent) == 2, "A second tick must not push the same event again"


def test_day_before_message_says_tomorrow(client, auth_headers, add_notice, push_on, sent):
    due_event(client, auth_headers, add_notice, days=1)
    subscribe(client, auth_headers)
    run_worker()
    assert json.loads(sent[0]["data"])["title"].startswith("[내일 마감]")


def test_expired_subscription_is_removed(client, auth_headers, add_notice, push_on, sent):
    due_event(client, auth_headers, add_notice)
    subscribe(client, auth_headers)
    sent.set_status(410)
    from api import notifications, push
    notifications.generate_due_notifications()
    assert push.deliver_pending() == {"sent": 0, "failed": 0, "removed": 1}
    assert client.get("/me/push-subscriptions", headers=auth_headers).json()["items"] == []


def test_failed_delivery_is_retried_at_most_three_times(client, auth_headers, add_notice, push_on, sent):
    due_event(client, auth_headers, add_notice)
    subscribe(client, auth_headers)
    sent.set_status(500)
    for _ in range(5):
        run_worker()
    assert len(sent) == 3
    item = client.get("/me/push-subscriptions", headers=auth_headers).json()["items"][0]
    assert item["failure_count"] == 3


def test_read_and_muted_events_are_not_pushed(client, auth_headers, add_notice, push_on, sent):
    from api import notifications
    add_notice(code="read-me", days_until=7)
    add_notice(code="mute-me", days_until=1)
    assert client.put("/me/notification-preferences", headers=auth_headers, json={"enabled": True}).status_code == 200
    subscribe(client, auth_headers)
    notifications.generate_due_notifications()
    inbox = client.get("/me/notifications", headers=auth_headers).json()["items"]
    read_id = next(item["id"] for item in inbox if item["code"] == "read-me")
    assert client.put(f"/me/notifications/{read_id}/read", headers=auth_headers).status_code == 204
    assert client.put("/me/notification-mutes/mute-me", headers=auth_headers).status_code == 204
    run_worker()
    assert sent == []


def test_old_events_are_not_pushed_to_a_new_browser(client, auth_headers, add_notice, push_on, sent):
    from sqlalchemy import update
    from api import database, notifications
    due_event(client, auth_headers, add_notice)
    notifications.generate_due_notifications()
    with database.engine.begin() as connection:
        connection.execute(update(notifications.notification_jobs).values(
            created_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=25)))
    subscribe(client, auth_headers)
    run_worker()
    assert sent == []


def test_disabled_push_never_calls_the_push_service(client, auth_headers, add_notice, sent):
    due_event(client, auth_headers, add_notice)
    assert run_worker() == 1
    assert sent == []


def test_test_push_reaches_only_own_browsers(client, auth_headers, push_on, sent):
    assert client.post("/me/push-subscriptions/test", headers=auth_headers).status_code == 404
    other = signup(client, "push_other")
    subscribe(client, auth_headers, 1)
    subscribe(client, other, 2)
    assert client.post("/me/push-subscriptions/test", headers=auth_headers).json() == {"sent": 1, "failed": 0, "removed": 0}
    assert [call["subscription_info"]["endpoint"] for call in sent] == [browser(1)["endpoint"]]
    assert json.loads(sent[0]["data"])["type"] == "test"


def test_real_keys_sign_and_encrypt_a_message_the_browser_can_read(client, auth_headers, monkeypatch):
    """No mock of the crypto: real VAPID keys, real pywebpush, only the HTTP request is captured."""
    import base64
    import functools
    import http_ece
    import jwt
    import os
    import pywebpush
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from api import config, push

    public, private = push.generate_vapid_keys()
    monkeypatch.setattr(config, "settings", dataclasses.replace(
        config.settings, vapid_public_key=public, vapid_private_key=private, vapid_subject="mailto:team@example.test"))
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    browser_key = ec.generate_private_key(ec.SECP256R1())
    auth_secret = os.urandom(16)
    subscription = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/real-format-endpoint",
        "keys": {"p256dh": b64(browser_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)), "auth": b64(auth_secret)},
    }
    assert client.put("/me/push-subscriptions", headers=auth_headers, json=subscription).status_code == 201

    captured = {}

    class Session:
        def post(self, url, data=None, headers=None, timeout=None):
            captured.update(url=url, data=data, headers=headers)
            return FakeResponse(201)

    monkeypatch.setattr(push, "webpush", functools.partial(pywebpush.webpush, requests_session=Session()))
    assert client.post("/me/push-subscriptions/test", headers=auth_headers).json()["sent"] == 1

    assert captured["url"] == subscription["endpoint"]
    scheme, _, params = captured["headers"]["Authorization"].partition(" ")
    assert scheme == "vapid"
    fields = dict(part.strip().split("=", 1) for part in params.split(","))
    assert fields["k"] == public, "The browser checks this against the applicationServerKey it subscribed with"
    point = base64.urlsafe_b64decode(public + "=" * (-len(public) % 4))
    verifier = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    claims = jwt.decode(fields["t"], verifier, algorithms=["ES256"], audience="https://fcm.googleapis.com")
    assert claims["sub"] == "mailto:team@example.test"
    message = http_ece.decrypt(captured["data"], private_key=browser_key, auth_secret=auth_secret, version="aes128gcm")
    assert json.loads(message)["type"] == "test"


@pytest.mark.parametrize("environ, message", [
    ({"VAPID_PUBLIC_KEY": "public"}, "set together"),
    ({"VAPID_PUBLIC_KEY": "public", "VAPID_PRIVATE_KEY": "private"}, "VAPID_SUBJECT"),
])
def test_vapid_settings_are_validated(environ, message):
    from api.config import load_settings
    with pytest.raises(ValueError, match=message):
        load_settings(environ)


def test_vapid_settings_enable_push():
    from api.config import load_settings
    settings = load_settings({"VAPID_PUBLIC_KEY": "public", "VAPID_PRIVATE_KEY": "private",
                              "VAPID_SUBJECT": "mailto:team@example.test"})
    assert settings.push_enabled is True
    assert load_settings({}).push_enabled is False
