"""Deadline inbox behavior: consent, eligibility and ownership are checked live."""

import sqlite3

import pytest


def enable(client, headers, include_needs_review=False):
    response = client.put(
        "/me/notification-preferences", headers=headers,
        json={"enabled": True, "include_needs_review": include_needs_review},
    )
    assert response.status_code == 200


def refresh(client, headers):
    response = client.post("/me/notifications/refresh", headers=headers)
    assert response.status_code == 200
    return response.json()


def inbox(client, headers, **params):
    response = client.get("/me/notifications", headers=headers, params=params)
    assert response.status_code == 200
    return response.json()


def test_notification_preferences_require_login(client):
    response = client.get("/me/notification-preferences")
    assert response.status_code == 401


def test_notification_preferences_start_disabled(client, auth_headers):
    response = client.get("/me/notification-preferences", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {
        "enabled": False,
        "channel": "web",
        "policy_version": "deadline-v1",
        "days_before": [7, 1],
        "include_needs_review": False,
    }


def test_notification_preferences_are_saved_for_only_the_owner(client, auth_headers):
    response = client.put(
        "/me/notification-preferences",
        headers=auth_headers,
        json={"enabled": True, "include_needs_review": True},
    )
    assert response.status_code == 200
    assert client.get("/me/notification-preferences", headers=auth_headers).json()["enabled"] is True
    other = client.post("/auth/signup", json={"username": "notify_other", "password": "password123"})
    other_headers = {"Authorization": "Bearer " + other.json()["access_token"]}
    assert client.get("/me/notification-preferences", headers=other_headers).json()["enabled"] is False


def test_notification_preferences_reject_unsupported_delivery(client, auth_headers):
    response = client.put(
        "/me/notification-preferences", headers=auth_headers,
        json={"enabled": True, "channel": "email"},
    )
    assert response.status_code == 422


def test_notifications_require_explicit_consent(client, auth_headers, add_notice):
    add_notice(days_until=7)
    assert refresh(client, auth_headers)["created"] == 0
    assert inbox(client, auth_headers)["total"] == 0


def test_only_day_seven_and_day_one_events_are_created_once(client, auth_headers, add_notice):
    for code, days in [("seven", 7), ("one", 1), ("two", 2), ("today", 0), ("past", -1)]:
        add_notice(code=code, days_until=days)
    enable(client, auth_headers)
    assert refresh(client, auth_headers)["created"] == 2
    assert refresh(client, auth_headers)["created"] == 0
    result = inbox(client, auth_headers)
    assert result["total"] == 2
    assert {(item["code"], item["days_before"]) for item in result["items"]} == {("seven", 7), ("one", 1)}
    assert all(item["source_url"].startswith("https://") for item in result["items"])


def test_inbox_and_read_updates_are_isolated_between_accounts(client, auth_headers, add_notice):
    add_notice(days_until=7)
    enable(client, auth_headers)
    refresh(client, auth_headers)
    event = inbox(client, auth_headers)["items"][0]
    signup = client.post("/auth/signup", json={"username": "other_reader", "password": "password123"})
    other_headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    assert inbox(client, other_headers)["total"] == 0
    assert client.put(f"/me/notifications/{event['id']}/read", headers=other_headers).status_code == 404
    assert inbox(client, auth_headers)["items"][0]["read"] is False


def test_read_state_is_persisted_and_inbox_is_paginated(client, auth_headers, add_notice):
    add_notice(code="seven", days_until=7)
    add_notice(code="one", days_until=1)
    enable(client, auth_headers)
    refresh(client, auth_headers)
    first = inbox(client, auth_headers, page=1, size=1)
    assert first["total"] == 2
    assert first["unread_total"] == 2
    assert len(first["items"]) == 1
    event_id = first["items"][0]["id"]
    assert client.put(f"/me/notifications/{event_id}/read", headers=auth_headers).status_code == 204
    assert client.put(f"/me/notifications/{event_id}/read", headers=auth_headers).status_code == 204
    unread = inbox(client, auth_headers, read="false")
    assert unread["total"] == 1
    assert unread["unread_total"] == 1
    assert unread["items"][0]["id"] != event_id
    assert inbox(client, auth_headers, read="true")["items"][0]["read"] is True


def test_opt_out_removes_existing_events_without_refresh(client, auth_headers, add_notice):
    add_notice(days_until=7)
    enable(client, auth_headers)
    refresh(client, auth_headers)
    assert inbox(client, auth_headers)["total"] == 1
    assert client.put("/me/notification-preferences", headers=auth_headers, json={"enabled": False}).status_code == 200
    assert inbox(client, auth_headers)["total"] == 0
    assert refresh(client, auth_headers)["created"] == 0


def test_muted_notice_is_hidden_and_new_events_are_suppressed(client, auth_headers, add_notice):
    add_notice(code="seven", days_until=7)
    add_notice(code="one", days_until=1)
    enable(client, auth_headers)
    assert client.put("/me/notification-mutes/one", headers=auth_headers).status_code == 204
    assert client.put("/me/notification-mutes/one", headers=auth_headers).status_code == 204
    assert refresh(client, auth_headers)["created"] == 1
    assert client.put("/me/notification-mutes/seven", headers=auth_headers).status_code == 204
    assert inbox(client, auth_headers)["total"] == 0
    assert client.delete("/me/notification-mutes/one", headers=auth_headers).status_code == 204
    assert client.delete("/me/notification-mutes/one", headers=auth_headers).status_code == 204
    assert refresh(client, auth_headers)["created"] == 1
    assert inbox(client, auth_headers)["items"][0]["code"] == "one"


def test_changed_profile_prevents_stale_eligible_event(client, auth_headers, add_notice):
    add_notice(fields={"성적기준": "직전학기 3.2/4.5 이상"}, days_until=7)
    assert client.put("/me/profile", headers=auth_headers,
                      json={"gpa": 3.5, "gpa_scale": 4.5, "semester": "대학4학기"}).status_code == 200
    enable(client, auth_headers, include_needs_review=True)
    assert refresh(client, auth_headers)["created"] == 1
    assert client.put("/me/profile", headers=auth_headers,
                      json={"gpa": 3.0, "gpa_scale": 4.5, "semester": "대학4학기"}).status_code == 200
    assert inbox(client, auth_headers)["total"] == 0


def test_unknown_eligibility_requires_separate_consent(client, auth_headers, add_notice):
    add_notice(fields={"성적기준": "기관확인필요"}, days_until=7)
    enable(client, auth_headers)
    assert refresh(client, auth_headers)["created"] == 0
    enable(client, auth_headers, include_needs_review=True)
    assert refresh(client, auth_headers)["created"] == 1
    assert inbox(client, auth_headers)["items"][0]["status"] == "확인 필요"
    enable(client, auth_headers)
    assert inbox(client, auth_headers)["total"] == 0


@pytest.mark.parametrize("deadline", ["2000-01-01", "2099-12-31"])
def test_changed_deadline_invalidates_previous_event(client, auth_headers, add_notice, scholarship_db, deadline):
    add_notice(code="changed", days_until=7)
    enable(client, auth_headers)
    refresh(client, auth_headers)
    with sqlite3.connect(scholarship_db) as connection:
        connection.execute("UPDATE items SET deadline = ? WHERE code = 'changed'", (deadline,))
    assert inbox(client, auth_headers)["total"] == 0


def test_removed_notice_invalidates_previous_event(client, auth_headers, add_notice, scholarship_db):
    add_notice(code="removed", days_until=7)
    enable(client, auth_headers)
    refresh(client, auth_headers)
    with sqlite3.connect(scholarship_db) as connection:
        connection.execute("DELETE FROM items WHERE code = 'removed'")
    assert inbox(client, auth_headers)["total"] == 0


def test_unknown_notice_cannot_be_muted(client, auth_headers):
    assert client.put("/me/notification-mutes/unknown", headers=auth_headers).status_code == 404


def test_scheduled_generation_creates_due_events_for_only_consented_accounts(client, auth_headers, add_notice):
    from api import notifications

    add_notice(days_until=7)
    enable(client, auth_headers)
    signup = client.post("/auth/signup", json={"username": "no_notifications", "password": "password123"})
    other_headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    assert notifications.generate_due_notifications() == 1
    assert inbox(client, auth_headers)["total"] == 1
    assert inbox(client, other_headers)["total"] == 0
    assert notifications.generate_due_notifications() == 0


@pytest.mark.parametrize("cancellation", ["opt_out", "mute", "eligibility"])
def test_due_event_returns_after_eligibility_or_consent_is_restored(
    client, auth_headers, add_notice, cancellation,
):
    add_notice(code="restorable", fields={"성적기준": "직전학기 3.2/4.5 이상"}, days_until=7)
    profile = {"gpa": 3.5, "gpa_scale": 4.5, "semester": "대학4학기"}
    assert client.put("/me/profile", headers=auth_headers, json=profile).status_code == 200
    enable(client, auth_headers, include_needs_review=True)
    assert refresh(client, auth_headers)["created"] == 1
    original = inbox(client, auth_headers)["items"][0]
    assert client.put(f"/me/notifications/{original['id']}/read", headers=auth_headers).status_code == 204
    original = inbox(client, auth_headers)["items"][0]

    if cancellation == "opt_out":
        assert client.put("/me/notification-preferences", headers=auth_headers,
                          json={"enabled": False}).status_code == 200
    elif cancellation == "mute":
        assert client.put("/me/notification-mutes/restorable", headers=auth_headers).status_code == 204
    else:
        assert client.put("/me/profile", headers=auth_headers,
                          json={**profile, "gpa": 3.0}).status_code == 200
    assert inbox(client, auth_headers)["total"] == 0

    if cancellation == "opt_out":
        enable(client, auth_headers, include_needs_review=True)
    elif cancellation == "mute":
        assert client.delete("/me/notification-mutes/restorable", headers=auth_headers).status_code == 204
    else:
        assert client.put("/me/profile", headers=auth_headers, json=profile).status_code == 200
    # Restoring an existing event must not count it as a newly created event.
    assert refresh(client, auth_headers)["created"] == 0
    restored = inbox(client, auth_headers)
    assert restored["total"] == 1
    assert restored["items"][0]["id"] == original["id"]
    assert restored["items"][0]["read_at"] == original["read_at"]
    assert restored["items"][0]["created_at"] == original["created_at"]
    assert restored["items"][0]["read"] is True
    assert refresh(client, auth_headers)["created"] == 0
    assert inbox(client, auth_headers)["total"] == 1


def test_cancelled_event_does_not_return_on_a_non_notification_day(
    client, auth_headers, add_notice, monkeypatch,
):
    import datetime as dt
    from api import scholarships

    add_notice(days_until=7)
    enable(client, auth_headers)
    assert refresh(client, auth_headers)["created"] == 1
    assert client.put("/me/notification-preferences", headers=auth_headers,
                      json={"enabled": False}).status_code == 200
    tomorrow = (dt.date.fromisoformat(scholarships.today()) + dt.timedelta(days=1)).isoformat()
    monkeypatch.setattr(scholarships, "today", lambda: tomorrow)
    enable(client, auth_headers)
    assert refresh(client, auth_headers)["created"] == 0
    assert inbox(client, auth_headers)["total"] == 0
