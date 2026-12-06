import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import scholarships


FIELDS = {"학년구분": "제한없음", "소득기준": "제한없음", "성적기준": "제한없음", "지역거주구분": "해당없음"}


def create_public_db(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, title TEXT, org TEXT, org_type TEXT,
              product_type TEXT, contact TEXT, deadline TEXT, fields TEXT, attachment_keys TEXT,
              first_seen TEXT, last_seen TEXT);
            CREATE TABLE item_tags (code TEXT, tag_group TEXT, tag TEXT, kind TEXT, source TEXT, evidence TEXT);
            CREATE TABLE attachments (key TEXT PRIMARY KEY, filename TEXT, status TEXT, text TEXT);
        """)
        for code, deadline, overrides in rows:
            db.execute("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)", (code, code + " 장학금", "재단", "기타", "장학금", "", deadline,
                json.dumps({**FIELDS, **overrides}, ensure_ascii=False), "[]", "2026-10-01", "2026-10-29"))
        db.commit()


@pytest.fixture
def public_db(tmp_path, monkeypatch):
    path = tmp_path / "scholarships.sqlite"
    day = dt.date.fromisoformat(scholarships.today())
    create_public_db(path, [("open", day.isoformat(), {}), ("unknown", day.isoformat(), {"학년구분": "대학4학기"}),
                            ("excluded", day.isoformat(), {"소득기준": "3구간 이하"}),
                            ("closed", (day - dt.timedelta(days=1)).isoformat(), {})])
    monkeypatch.setattr(scholarships, "DB_PATH", path)
    return path


@pytest.fixture
def public_client(public_db):
    app = FastAPI()
    app.include_router(scholarships.router)
    with TestClient(app) as client:
        yield client


def test_recommend_uses_conservative_assessment_and_status_filters(public_db):
    rows = scholarships.recommend({"income_bracket": 8})
    assert {r["code"] for r in rows} == {"open", "unknown"}
    assert {r["code"] for r in scholarships.recommend({"income_bracket": 8}, status="ineligible")} == {"excluded"}
    assert {r["code"] for r in scholarships.recommend({"income_bracket": 8}, status="possible")} == {"open"}
    assert len(scholarships.recommend({"income_bracket": 8}, status="all")) == 3
    assert {r["code"] for r in scholarships.recommend({}, status="needs_review")} == {"unknown", "excluded"}
    for row in rows:
        assert {"score", "matched", "preferred", "region_match", "conditions", "source_url", "snapshot_id", "evaluated_at", "policy_version"} <= row.keys()


def test_single_assessment_has_same_result_and_missing_code_404(public_db):
    selected = scholarships.assess_code("excluded", {"income_bracket": 8})
    assert selected["status"] == "불가"
    assert selected["snapshot_id"]
    with pytest.raises(Exception) as error:
        scholarships.assess_code("missing", {})
    assert error.value.status_code == 404


def test_search_paging_detail_and_tags_remain_compatible(public_client):
    response = public_client.get("/scholarships", params={"size": 2})
    assert response.status_code == 200
    assert response.json()["total"] == 3 and len(response.json()["items"]) == 2
    assert public_client.get("/scholarships/open").json()["code"] == "open"
    assert public_client.get("/scholarships/missing").status_code == 404
    assert public_client.get("/scholarships/tags").status_code == 200
    assert public_client.get("/scholarships/meta").json()["open"] == 3


def test_match_uses_as_of_for_both_deadline_filter_and_assessment(public_client):
    response = public_client.post("/scholarships/match", json={"grade": "2", "income": "8", "sido": "부산", "as_of": "2099-01-01"})
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["summary"] == {"eligible": 0, "check": 0, "ineligible": 0, "closing_this_week": 0}


def test_match_keeps_legacy_check_names(public_client):
    response = public_client.post("/scholarships/match", json={"grade": "2", "income": "8", "sido": "부산"})
    assert response.status_code == 200
    data = response.json()
    assert "judged_as" in data and "relax" in data
    assert data["items"] and "checks" in data["items"][0]
    assert data["items"][0]["status"] in {"가능", "확인 필요"}


def test_extraction_cache_changes_when_db_path_changes_with_same_mtime(public_db, tmp_path, monkeypatch):
    with closing(scholarships.connect()) as db:
        assert scholarships.extracted(db)["open"]["grade"] is None
    second = tmp_path / "other.sqlite"
    create_public_db(second, [("open", scholarships.today(), {"학년구분": "대학3학기"})])
    stat = public_db.stat()
    os.utime(second, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    monkeypatch.setattr(scholarships, "DB_PATH", second)
    with closing(scholarships.connect()) as db:
        assert scholarships.extracted(db)["open"]["grade"] == ["대학3학기"]


def test_public_database_remains_read_only(public_db):
    with closing(scholarships.connect()) as db:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM items")


@pytest.mark.parametrize("kind", ["directory", "corrupt", "missing"])
def test_unavailable_public_database_returns_503(tmp_path, monkeypatch, kind):
    path = tmp_path / kind
    if kind == "directory":
        path.mkdir()
    elif kind == "corrupt":
        path.write_bytes(b"not a sqlite database")
    monkeypatch.setattr(scholarships, "DB_PATH", path)
    with pytest.raises(Exception) as error:
        scholarships.connect()
    assert error.value.status_code == 503


def test_blank_database_environment_uses_default_file():
    process = subprocess.run([sys.executable, "-c", "from api.scholarships import DB_PATH; print(DB_PATH.name)"],
                             env={**os.environ, "KOSAF_DB": ""}, text=True, capture_output=True)
    assert process.returncode == 0, process.stderr
    assert process.stdout.strip() == "kosaf.db"
