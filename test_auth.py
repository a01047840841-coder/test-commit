"""Authentication and user-owned data remain compatible with existing clients."""
import datetime as dt

import jwt
import pytest


def test_signup_form_login_and_duplicate_username(client):
    result = client.post("/auth/signup", json={"username": "  TeSt_User ", "password": "password123", "name": "테스트"})
    assert result.status_code == 201
    assert result.json()["token_type"] == "bearer"
    headers = {"Authorization": "Bearer " + result.json()["access_token"]}
    assert client.get("/me", headers=headers).json()["username"] == "test_user"
    assert client.post("/auth/signup", json={"username": "test_user", "password": "password123"}).status_code == 409
    assert client.post("/auth/login", data={"username": "TEST_USER", "password": "password123"}).status_code == 200
    assert client.post("/auth/login", data={"username": "test_user", "password": "incorrect"}).status_code == 401
    assert client.post("/auth/login", json={"username": "test_user", "password": "password123"}).status_code == 422


@pytest.mark.parametrize("path", ["/me", "/me/profile", "/me/recommendations", "/me/bookmarks", "/me/scholarships/unknown/assessment"])
def test_protected_routes_require_authentication(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer not-a-token"}).status_code == 401


def test_expired_or_nonexistent_account_token_is_rejected(client):
    from api import auth

    expired = jwt.encode({"sub": "1", "exp": dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)}, auth.SECRET_KEY, algorithm="HS256")
    assert client.get("/me", headers={"Authorization": "Bearer " + expired}).status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer " + auth.create_token(999)}).status_code == 401


@pytest.mark.parametrize("stored", ["bad", "scrypt$zz$abcd", "wrong$abcd$abcd", "scrypt$$",
                                    "scrypt$" + "ab" * 16 + "$" + "é" * 128])
def test_corrupt_password_hash_fails_closed(stored):
    from api.auth import verify_password

    assert verify_password("password123", stored) is False


def test_recommendation_status_is_validated(client, auth_headers):
    assert client.get("/me/recommendations?status=invalid", headers=auth_headers).status_code == 422


def test_assessment_missing_scholarship_returns_404(client, auth_headers):
    assert client.get("/me/scholarships/does-not-exist/assessment", headers=auth_headers).status_code == 404


def test_token_without_expiry_is_rejected(client, auth_headers):
    from api import auth

    user_id = client.get("/me", headers=auth_headers).json()["id"]
    token = jwt.encode({"sub": str(user_id)}, auth.SECRET_KEY, algorithm="HS256")
    assert client.get("/me", headers={"Authorization": "Bearer " + token}).status_code == 401


@pytest.mark.parametrize("subject", [None, False, [], "not-a-number", "9" * 128])
def test_malformed_token_subject_is_rejected(client, subject):
    from api import auth

    token = jwt.encode({"sub": subject, "exp": dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)}, auth.SECRET_KEY, algorithm="HS256")
    assert client.get("/me", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_bookmarks_are_idempotent_and_owned_by_account(client, auth_headers, add_notice, scholarship_db):
    from contextlib import closing
    import sqlite3

    code = add_notice()
    assert client.put(f"/me/bookmarks/{code}", headers=auth_headers).status_code == 204
    assert client.put(f"/me/bookmarks/{code}", headers=auth_headers).status_code == 204
    assert len(client.get("/me/bookmarks", headers=auth_headers).json()) == 1
    token = client.post("/auth/signup", json={"username": "other_user", "password": "password123"}).json()["access_token"]
    other = {"Authorization": "Bearer " + token}
    assert client.get("/me/bookmarks", headers=other).json() == []
    assert client.delete(f"/me/bookmarks/{code}", headers=other).status_code == 204
    assert len(client.get("/me/bookmarks", headers=auth_headers).json()) == 1
    assert client.put("/me/bookmarks/missing", headers=auth_headers).status_code == 404
    with closing(sqlite3.connect(scholarship_db)) as connection:
        connection.execute("DELETE FROM items WHERE code=?", (code,))
        connection.commit()
    assert client.get("/me/bookmarks", headers=auth_headers).json() == [{"code": code, "missing": True}]
    assert client.delete(f"/me/bookmarks/{code}", headers=auth_headers).status_code == 204
    assert client.delete(f"/me/bookmarks/{code}", headers=auth_headers).status_code == 204
    assert client.get("/me/bookmarks", headers=auth_headers).json() == []
