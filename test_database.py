"""Persistence starts explicitly and never destroys an existing account DB."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_auth_import_does_not_create_database(tmp_path):
    target = tmp_path / "not-created.db"
    environ = dict(os.environ, DATABASE_URL="sqlite:///" + target.as_posix(), APP_ENV="development")
    environ["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run([sys.executable, "-c", "import api.auth"], cwd=tmp_path,
                            env=environ, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert not target.exists(), "Import must not connect to or initialize the user database"


def test_settings_reject_unsafe_production_configuration():
    from api.config import load_settings

    with pytest.raises(ValueError, match="SECRET_KEY"):
        load_settings({"APP_ENV": "production", "CORS_ORIGINS": "https://example.org"})
    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        load_settings({"APP_ENV": "production", "SECRET_KEY": "a" * 40, "CORS_ORIGINS": "*"})


def test_settings_normalize_postgres_and_explicit_origins():
    from api.config import load_settings

    settings = load_settings({"APP_ENV": "production", "SECRET_KEY": "a" * 40,
                              "DATABASE_URL": "postgres://user:pass@localhost/sumtech",
                              "CORS_ORIGINS": "https://example.org, https://example.net"})
    assert settings.database_url == "postgresql+psycopg://user:pass@localhost/sumtech"
    assert settings.cors_origins == ["https://example.org", "https://example.net"]


def test_versioned_migration_preserves_existing_users_and_profile_json(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from api.migrations import initialize_database

    engine = create_engine("sqlite:///" + (tmp_path / "legacy.db").as_posix())
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(20) UNIQUE NOT NULL, password_hash VARCHAR(255) NOT NULL, name VARCHAR(100) NOT NULL, created_at DATETIME NOT NULL)"))
        connection.execute(text("INSERT INTO users VALUES (7, 'legacy', 'hash', '기존 사용자', '2026-01-01')"))
        connection.execute(text("CREATE TABLE profiles (user_id INTEGER PRIMARY KEY, data TEXT NOT NULL, updated_at DATETIME NOT NULL)"))
        connection.execute(text("INSERT INTO profiles VALUES (7, '{\"tags\": []}', '2026-01-01')"))
    initialize_database(engine)
    initialize_database(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT username FROM users WHERE id=7")).scalar_one() == "legacy"
        assert connection.execute(text("SELECT data FROM profiles WHERE user_id=7")).scalar_one() == '{"tags": []}'
        assert connection.execute(text("SELECT version FROM schema_migrations ORDER BY version")).scalars().all() == [1, 2, 3, 4, 5]
    assert "bookmarks" in inspect(engine).get_table_names()
    assert "notification_preferences" in inspect(engine).get_table_names()
    assert {"push_subscriptions", "push_deliveries"} <= set(inspect(engine).get_table_names())
    engine.dispose()


def test_seed_is_opt_in_and_idempotent(client, monkeypatch):
    from sqlalchemy import select
    from api import database
    from api.auth import verify_password
    from api.seed import seed_from_environment

    for key in ("SEED_USER_USERNAME", "SEED_USER_EMAIL", "SEED_USER_PASSWORD", "SEED_USER_NAME"):
        monkeypatch.delenv(key, raising=False)
    assert seed_from_environment() is False
    monkeypatch.setenv("SEED_USER_USERNAME", "demo_user")
    monkeypatch.setenv("SEED_USER_PASSWORD", "development-password")
    monkeypatch.setenv("SEED_USER_NAME", "데모")
    assert seed_from_environment() is True
    assert seed_from_environment() is False
    with database.engine.connect() as connection:
        records = connection.execute(select(database.users)).mappings().all()
    assert len(records) == 1
    assert records[0]["username"] == "demo_user"
    assert records[0]["name"] == "데모"
    assert verify_password("development-password", records[0]["password_hash"])
