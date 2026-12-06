"""test Isolated API fixtures: never write to the tracked dataset or local user DB."""
import datetime as dt
import json
import os
import sqlite3
from contextlib import closing

import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-only-signing-key-at-least-32-characters"
os.environ["APP_ENV"] = "test"
os.environ["NOTIFICATION_INTERVAL_SECONDS"] = "0"
# Never let a developer's .env reach tests: a real AI key would make paid gateway calls.
# Empty values count as set, so python-dotenv (override=False) leaves them empty.
for _name in ("AI_GATEWAY_API_KEY", "AI_GATEWAY_BASE_URL", "AI_MODEL_ANSWER",
              "VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT", "PUSH_CLICK_URL",
              "SEED_USER_USERNAME", "SEED_USER_EMAIL", "SEED_USER_PASSWORD", "SEED_USER_NAME"):
    os.environ[_name] = ""
os.environ["RAG_EMBED_MODEL"] = "off"  # empty would mean the default gateway model; tests that need vectors set it


@pytest.fixture
def scholarship_db(tmp_path):
    path = tmp_path / "scholarships.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE items (
                code TEXT PRIMARY KEY, org TEXT, title TEXT, org_type TEXT,
                product_type TEXT, contact TEXT, deadline TEXT, fields TEXT,
                attachment_keys TEXT, first_seen TEXT, last_seen TEXT
            );
            CREATE TABLE attachments (
                key TEXT PRIMARY KEY, filename TEXT, ext TEXT, sha256 TEXT,
                path TEXT, status TEXT, text TEXT, fetched_at TEXT
            );
            CREATE TABLE item_tags (
                code TEXT, tag_group TEXT, tag TEXT, kind TEXT, source TEXT, evidence TEXT
            );
        """)
        db.commit()
    return path


@pytest.fixture
def add_notice(scholarship_db):
    def add(code="notice-1", days_until=7, fields=None, attachment_text=None, tags=None, **overrides):
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
        values = dict(
            code=code, org="테스트 장학재단", title=f"{code} 장학금", org_type="기타",
            product_type="장학금", contact="", deadline=(now.date() + dt.timedelta(days=days_until)).isoformat(),
            fields=json.dumps(fields if fields is not None else {
                "학년구분": "제한없음", "대학구분": "제한없음", "학과구분": "제한없음",
                "소득기준": "제한없음", "성적기준": "제한없음", "지역거주구분": "해당없음",
            }, ensure_ascii=False),
            attachment_keys=json.dumps([f"{code}-attachment"] if attachment_text is not None else []),
            first_seen=now.isoformat(), last_seen=now.isoformat(),
        )
        values.update(overrides)
        with closing(sqlite3.connect(scholarship_db)) as db:
            db.execute(f"INSERT OR REPLACE INTO items ({','.join(values)}) VALUES ({','.join('?' for _ in values)})", list(values.values()))
            if attachment_text is not None:
                db.execute("INSERT OR REPLACE INTO attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (f"{code}-attachment", "notice.txt", "txt", "fixture", "", "ok", attachment_text, now.isoformat()))
            for tag in tags or []:
                db.execute("INSERT INTO item_tags VALUES (?, ?, ?, ?, ?, ?)",
                           (code, tag.get("group", "가구"), tag["tag"], tag.get("kind", "자격"),
                            tag.get("source", "특정자격"), tag.get("evidence", tag["tag"])))
            db.commit()
        return code
    return add


@pytest.fixture
def client(tmp_path, scholarship_db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from api import auth, scholarships
    from api.main import app

    isolated = create_engine(f"sqlite:///{(tmp_path / 'accounts.db').as_posix()}",
                             connect_args={"check_same_thread": False})
    monkeypatch.setattr(auth, "engine", isolated)
    monkeypatch.setattr(scholarships, "DB_PATH", scholarship_db)
    if hasattr(scholarships, "_extract_cache"):
        scholarships._extract_cache.clear()
    from api import database
    monkeypatch.setattr(database, "engine", isolated)
    app.dependency_overrides.clear()
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        isolated.dispose()


@pytest.fixture
def auth_headers(client):
    result = client.post("/auth/signup", json={"username": "testuser", "password": "test-password-123"})
    assert result.status_code == 201, result.text
    return {"Authorization": f"Bearer {result.json()['access_token']}"}
