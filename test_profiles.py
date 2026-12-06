"""Profile v2 keeps unknown facts distinct from confirmed answers."""
import json

import pytest
from pydantic import ValidationError


def test_profile_defaults_are_unknown():
    from api.auth import Profile

    profile = Profile().model_dump()
    assert profile.get("schema_version") == 2
    assert profile["tags"] is None
    assert profile.get("graduating") is None


def test_profile_preserves_explicit_semester_gpa_and_negative_answers():
    from api.auth import Profile

    profile = Profile(
        tags=[], semester=5, gpa=3.51, gpa_scale=4.3,
        graduating=False, scholarship_types=[], national_scholarship_applied=False,
        residence={"province": "서울", "city": None, "district": "중구", "months": 0},
    ).model_dump()
    assert profile["tags"] == []
    assert profile.get("semester") == 5
    assert profile.get("gpa") == 3.51
    assert profile.get("graduating") is False
    assert profile.get("scholarship_types") == []
    assert profile["residence"]["months"] == 0


@pytest.mark.parametrize("invalid", [
    {"gpa": -0.1, "gpa_scale": 4.5},
    {"gpa": 4.4, "gpa_scale": 4.3},
    {"gpa": 4.6},
    {"gpa_scale": 4.0},
    {"credits": -1},
    {"income_bracket": 0},
    {"income_bracket": 11},
    {"residence": {"months": -1}},
    {"guardian_residence": {"months": -1}},
    {"semester": 1.5},
])
def test_profile_rejects_invalid_ranges(invalid):
    from api.auth import Profile

    with pytest.raises(ValidationError):
        Profile(**invalid)


def test_profile_round_trip_and_account_isolation(client, auth_headers):
    body = {
        "tags": [], "region": "서울", "age": 22, "product_type": "장학금",
        "university_type": "대학교", "semester": 5, "department_group": "이공계",
        "school_name": "한빛대학교", "department_name": "컴퓨터공학",
        "gpa": 3.51, "gpa_scale": 4.3, "credits": 15, "income_bracket": 4,
        "residence": {"province": "서울", "city": None, "district": "중구", "months": 24},
        "guardian_residence": None, "birth_year": 2004,
        "national_scholarship_applied": False, "national_scholarship_type": None,
        "scholarship_types": [], "scholarship_names": [], "enrollment_status": "재학",
        "graduating": False, "extra_semester": False, "graduation_deferred": None,
        "transferred": False, "readmitted": None, "high_school_region": None,
        "discipline_history": False, "academic_warning": None,
    }
    saved = client.put("/me/profile", headers=auth_headers, json=body)
    assert saved.status_code == 200
    for key, value in body.items():
        assert saved.json()[key] == value
    assert client.get("/me/profile", headers=auth_headers).json() == saved.json()
    other = client.post("/auth/signup", json={"username": "other_user", "password": "password123"})
    headers = {"Authorization": "Bearer " + other.json()["access_token"]}
    assert client.get("/me/profile", headers=headers).json()["tags"] is None


def test_legacy_profile_loaded_without_inventing_negative_facts(client, auth_headers):
    from sqlalchemy import insert
    from api import auth

    user_id = client.get("/me", headers=auth_headers).json()["id"]
    legacy = {"tags": [], "region": "부산", "age": 21, "product_type": "장학금"}
    with auth.engine.begin() as connection:
        connection.execute(insert(auth.profiles).values(
            user_id=user_id, data=json.dumps(legacy), updated_at=auth.now(),
        ))
    result = client.get("/me/profile", headers=auth_headers)
    assert result.status_code == 200
    assert result.json()["schema_version"] == 2
    assert result.json()["tags"] is None
    assert result.json()["region"] == "부산"
    assert result.json()["graduating"] is None


def test_invalid_profile_rejected_without_overwriting_saved_data(client, auth_headers):
    assert client.put("/me/profile", headers=auth_headers, json={"gpa": 3.5, "gpa_scale": 4.5}).status_code == 200
    assert client.put("/me/profile", headers=auth_headers, json={"gpa": 4.6, "gpa_scale": 4.5}).status_code == 422
    assert client.get("/me/profile", headers=auth_headers).json()["gpa"] == 3.5
