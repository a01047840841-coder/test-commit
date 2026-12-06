import pytest

#메롱
@pytest.mark.parametrize("method,path,body", [
    ("get", "/scholarships", None),
    ("get", "/scholarships/tags", None),
    ("get", "/scholarships/regions", None),
    ("get", "/scholarships/meta", None),
    ("get", "/scholarships/notice-1", None),
    ("post", "/scholarships/match", {"grade": "2", "income": "3", "sido": "서울"}),
])
def test_all_scholarship_data_requires_membership(client, method, path, body):
    response = client.request(method, path, **({"json": body} if body else {}))
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_health_remains_public_and_root_describes_login_requirement(client, monkeypatch):
    monkeypatch.setenv("RELEASE_ID", "test-commit")
    assert client.get("/__health").json() == {"ok": True, "releaseId": "test-commit"}
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["authentication_required"] is True


def test_startup_initializes_accounts_and_authenticated_search(client, auth_headers, add_notice):
    add_notice()
    assert client.get("/me", headers=auth_headers).json()["username"] == "testuser"
    response = client.get("/scholarships", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["items"][0]["code"] == "notice-1"


def test_readiness_detects_missing_dataset(client, monkeypatch, tmp_path):
    from api import scholarships
    monkeypatch.setattr(scholarships, "DB_PATH", tmp_path / "missing.db")
    assert client.get("/__ready").status_code == 503
