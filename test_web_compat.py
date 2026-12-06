"""The contract of the web app on main (web/lib/api.ts) and its E2E S1~S4 against this backend."""
import datetime as dt
import json
import sqlite3

import pytest

WEB_PROFILE = {"grade": "3", "income": "5", "sido": "광주", "sigungu": "광산구", "gpa": "3.5"}
FIVE_ROWS = ["학년", "소득", "지역", "성적", "특정 자격"]


def save(client, headers, **changes):
    """What the web app does: take GET /me/profile, change fields, PUT the whole object back."""
    current = client.get("/me/profile", headers=headers).json()
    response = client.put("/me/profile", headers=headers, json={**current, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_profile_round_trips_the_web_fields(client, auth_headers):
    saved = save(client, auth_headers, **{**WEB_PROFILE, "sido": "광주광역시"})
    again = client.get("/me/profile", headers=auth_headers).json()
    for profile in (saved, again):
        assert {key: profile[key] for key in WEB_PROFILE} == WEB_PROFILE  # 시·도는 표준 이름으로
        assert profile["alerts_enabled"] is False


def test_profile_keeps_exact_numeric_gpa_for_structured_clients(client, auth_headers):
    assert save(client, auth_headers, gpa=3.7, gpa_scale=4.5)["gpa"] == 3.7
    assert save(client, auth_headers, gpa="3.0미만", gpa_scale=None)["gpa"] == "3.0미만"


@pytest.mark.parametrize("change", [{"sido": "화성"}, {"grade": "5"}, {"income": "11"}, {"gpa": "A+"}, {"gpa": 4.8}])
def test_profile_rejects_values_the_web_cannot_send(client, auth_headers, change):
    current = client.get("/me/profile", headers=auth_headers).json()
    assert client.put("/me/profile", headers=auth_headers, json={**current, **change}).status_code == 422


def test_profile_saved_by_mains_api_still_loads(client, auth_headers):
    from sqlalchemy import insert
    from api import database

    user_id = client.get("/me", headers=auth_headers).json()["id"]
    legacy = {"tags": [], "region": None, "age": None, "product_type": None, **WEB_PROFILE, "alerts_enabled": True}
    with database.engine.begin() as connection:
        connection.execute(insert(database.profiles).values(
            user_id=user_id, data=json.dumps(legacy, ensure_ascii=False), updated_at=dt.datetime.now(dt.timezone.utc)))
    profile = client.get("/me/profile", headers=auth_headers).json()
    assert {key: profile[key] for key in WEB_PROFILE} == WEB_PROFILE
    assert profile["alerts_enabled"] is True, "main's opt-in is honored until a preference row exists"


def test_alerts_enabled_is_the_notification_preference(client, auth_headers):
    save(client, auth_headers, **WEB_PROFILE, alerts_enabled=True)
    preferences = client.get("/me/notification-preferences", headers=auth_headers).json()
    assert preferences["enabled"] is True
    assert preferences["include_needs_review"] is True, "the web app lists 확인 필요 notices as matches"
    client.put("/me/notification-preferences", headers=auth_headers, json={"enabled": False})
    assert client.get("/me/profile", headers=auth_headers).json()["alerts_enabled"] is False
    save(client, auth_headers, alerts_enabled=None)  # a client that does not know the field changes nothing
    assert client.get("/me/notification-preferences", headers=auth_headers).json()["enabled"] is False


def test_matches_require_the_three_inputs(client, auth_headers):
    save(client, auth_headers, grade="3", income="5")
    response = client.get("/me/matches", headers=auth_headers)
    assert response.status_code == 400
    assert response.json()["detail"] == "내 조건(학년·소득분위·거주지)을 먼저 입력하세요."
    assert client.get("/me/matches/any", headers=auth_headers).status_code == 400


def test_matches_follow_the_web_contract(client, auth_headers, add_notice):
    add_notice(code="open-late", days_until=30)
    add_notice(code="open-soon", days_until=3)
    add_notice(code="with-file", days_until=10, attachment_text="붙임 공고문")
    add_notice(code="graduate-only", days_until=5, fields={"학년구분": "석사신입생(1학기)"})
    save(client, auth_headers, **WEB_PROFILE)
    result = client.get("/me/matches", headers=auth_headers).json()
    assert [item["code"] for item in result["items"]] == ["open-soon", "with-file", "open-late"]  # 마감 임박순
    assert result["total"] == 3
    assert result["summary"] == {"eligible": 2, "check": 1, "ineligible": 1, "closing_this_week": 1}
    assert {key: result["profile"][key] for key in WEB_PROFILE} == WEB_PROFILE
    for item in result["items"]:
        assert item["status"] in ("가능", "확인 필요")
        assert [row["label"] for row in item["checks"]] == FIVE_ROWS
        assert {"id", "key", "label", "result", "reason", "evidence"} <= set(item["checks"][0])
        assert item["deadline"].startswith("20") and isinstance(item["d_day"], int)
        assert item["source_url"].startswith("https://")
    with_file = next(item for item in result["items"] if item["code"] == "with-file")
    special = next(row for row in with_file["checks"] if row["label"] == "특정 자격")
    assert with_file["status"] == "확인 필요" and special["result"] == "확인 필요", \
        "the attachment check must show up in a visible row"


def test_one_match_has_five_rows_and_404_for_unknown_code(client, auth_headers, add_notice):
    add_notice(code="graduate-only", days_until=5, fields={"학년구분": "석사신입생(1학기)"})
    save(client, auth_headers, **WEB_PROFILE)
    result = client.get("/me/matches/graduate-only", headers=auth_headers).json()
    assert result["status"] == "불가"
    assert [row["label"] for row in result["checks"]] == FIVE_ROWS
    assert next(row for row in result["checks"] if row["label"] == "학년")["result"] == "불가"
    assert result["d_day"] == 5
    assert client.get("/me/matches/missing", headers=auth_headers).status_code == 404


def test_extra_backend_checks_are_folded_into_the_five_rows():
    from api.web_compat import screen_checks

    def row(key, result, reason=""):
        return {"key": key, "label": key, "result": result, "reason": reason, "evidence": ""}

    rows = [row("grade", "가능"), row("income", "가능"), row("region", "가능"), row("gpa", "가능", "기준 없음"),
            row("special", "가능", "특정 자격 없음"), row("deadline", "불가", "신청 기간이 지났어요"),
            row("credits", "확인 필요", "이수학점 확인"), row("unparsed", "확인 필요", "대학구분 확인"),
            row("exclusion", "불가", "제외 대상")]
    folded = {item["key"]: item for item in screen_checks(rows)}
    assert list(folded) == ["grade", "income", "region", "gpa", "special"]
    assert folded["gpa"]["result"] == "확인 필요" and "이수학점 확인" in folded["gpa"]["reason"]
    assert folded["special"]["result"] == "불가" and "제외 대상" in folded["special"]["reason"]
    assert folded["grade"]["result"] == "가능", "the deadline is not one of the rows"


def test_alerts_list_upcoming_alert_dates(client, auth_headers, add_notice):
    add_notice(code="ten-days", days_until=10)
    add_notice(code="three-days", days_until=3)
    add_notice(code="today", days_until=0)
    add_notice(code="graduate-only", days_until=10, fields={"학년구분": "석사신입생(1학기)"})
    add_notice(code="muted", days_until=10)
    save(client, auth_headers, **WEB_PROFILE, alerts_enabled=True)
    assert client.put("/me/notification-mutes/muted", headers=auth_headers).status_code == 204
    result = client.get("/me/alerts", headers=auth_headers).json()
    assert result["alerts_enabled"] is True
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date()
    by_code = {item["code"]: item for item in result["items"]}
    assert list(by_code) == ["three-days", "ten-days"]
    assert by_code["ten-days"]["schedule"] == [
        {"label": "마감 1주일 전", "date": (today + dt.timedelta(days=3)).isoformat()},
        {"label": "마감 하루 전", "date": (today + dt.timedelta(days=9)).isoformat()},
    ]
    assert [point["label"] for point in by_code["three-days"]["schedule"]] == ["마감 하루 전"]


def test_alerts_are_empty_until_the_profile_is_complete(client, auth_headers, add_notice):
    add_notice(days_until=10)
    assert client.get("/me/alerts", headers=auth_headers).json() == {"alerts_enabled": False, "items": []}


def test_kit_seed_account_has_mains_saved_conditions(client, monkeypatch):
    from api.seed import kit_username, seed_from_environment

    for key in ("SEED_USER_USERNAME", "SEED_USER_NAME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SEED_USER_EMAIL", "student")
    monkeypatch.setenv("SEED_USER_PASSWORD", "loopthon-2026")
    assert seed_from_environment() is True
    assert seed_from_environment() is False
    token = client.post("/auth/login", data={"username": "student", "password": "loopthon-2026"}).json()["access_token"]
    profile = client.get("/me/profile", headers={"Authorization": f"Bearer {token}"}).json()
    assert {key: profile[key] for key in WEB_PROFILE} == WEB_PROFILE
    assert kit_username("Kit.User@example.com") == "kit_user"
    assert kit_username("ab") == "ab__"


def test_migration_four_carries_over_mains_alert_opt_ins(tmp_path):
    from sqlalchemy import create_engine, text
    from api.migrations import initialize_database

    engine = create_engine("sqlite:///" + (tmp_path / "main-era.db").as_posix())
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(20) UNIQUE NOT NULL, password_hash VARCHAR(255) NOT NULL, name VARCHAR(100) NOT NULL, created_at DATETIME NOT NULL)"))
        connection.execute(text("CREATE TABLE profiles (user_id INTEGER PRIMARY KEY, data TEXT NOT NULL, updated_at DATETIME NOT NULL)"))
        for user_id, enabled in ((1, True), (2, False)):
            connection.execute(text("INSERT INTO users VALUES (:id, :name, 'hash', '학생', '2026-10-29')"), {"id": user_id, "name": f"user{user_id}"})
            connection.execute(text("INSERT INTO profiles VALUES (:id, :data, '2026-10-29')"),
                               {"id": user_id, "data": json.dumps({**WEB_PROFILE, "alerts_enabled": enabled})})
    initialize_database(engine)
    initialize_database(engine)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT user_id, enabled, include_needs_review FROM notification_preferences")).all()
    assert [(row[0], bool(row[1]), bool(row[2])) for row in rows] == [(1, True, True)]
    engine.dispose()


def test_first_request_migrates_when_the_startup_event_did_not_run(tmp_path, scholarship_db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from api import auth, database, scholarships
    from api.main import app

    fresh = create_engine(f"sqlite:///{(tmp_path / 'serverless.db').as_posix()}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", fresh)
    monkeypatch.setattr(auth, "engine", fresh)
    monkeypatch.setattr(scholarships, "DB_PATH", scholarship_db)
    client = TestClient(app)  # no `with`: the ASGI lifespan (startup) is not run, as on some serverless hosts
    assert client.post("/auth/signup", json={"username": "serverless", "password": "test-password-123"}).status_code == 201
    with sqlite3.connect(tmp_path / "serverless.db") as connection:
        assert connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 5
    fresh.dispose()


@pytest.mark.parametrize("vercel, expected", [(None, [60.0]), ("1", [])])
def test_in_process_alert_loop_is_off_on_vercel(tmp_path, scholarship_db, monkeypatch, vercel, expected):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from api import auth, database, main, scholarships

    started = []

    async def fake_loop(stop, interval):
        started.append(interval)
        await stop.wait()

    engine = create_engine(f"sqlite:///{(tmp_path / 'loop.db').as_posix()}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(auth, "engine", engine)
    monkeypatch.setattr(scholarships, "DB_PATH", scholarship_db)
    monkeypatch.setattr(main, "run_periodically", fake_loop)
    monkeypatch.delenv("NOTIFICATION_INTERVAL_SECONDS", raising=False)
    if vercel:
        monkeypatch.setenv("VERCEL", vercel)
    else:
        monkeypatch.delenv("VERCEL", raising=False)
    with TestClient(main.app):
        pass
    assert started == expected
    engine.dispose()


def test_health_reports_the_vercel_commit(client, monkeypatch):
    monkeypatch.delenv("RELEASE_ID", raising=False)
    monkeypatch.setenv("VERCEL_GIT_COMMIT_SHA", "abc1234")
    assert client.get("/__health").json() == {"ok": True, "releaseId": "abc1234"}


def test_vercel_installs_the_same_packages_as_requirements_txt():
    """Vercel reads pyproject.toml instead of requirements.txt; a missing package breaks every request."""
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    requirements = [line.split("#")[0].strip() for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    assert sorted(pyproject["project"]["dependencies"]) == sorted(line for line in requirements if line)
    assert pyproject["tool"]["vercel"]["entrypoint"] == "api.main:app"
