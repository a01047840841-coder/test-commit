"""MATCH_POLICY picks the verdict rules: main runs balanced in docker and Vercel, the default stays conservative."""
import datetime as dt

import pytest

from api import matching

DAY = dt.date(2026, 10, 29)  # 10월이라 3학년은 대학6학기
STUDENT = {"grade": "3", "income": "5", "sido": "광주", "sigungu": "광산구", "gpa": "3.5"}


def notice(deadline="2026-11-09", **fields):
    """Every structured criterion fits STUDENT; the free text and the attachment are what conservative refuses to pass."""
    return {
        "code": "policy", "org": "테스트 장학재단", "org_type": "기타", "deadline": deadline,
        "attachment_keys": '["policy-attachment"]',
        "fields": {"학년구분": "대학5학기; 대학6학기", "소득기준": "8구간 이하", "성적기준": "직전학기 3.0/4.5 이상",
                   "지역거주구분": "해당없음", "대학구분": "전문대(2~3년제); 4년제(5~6년제포함)",
                   "특정자격": "○ 공고일 현재 대학교에 재학중인 자", **fields},
    }


def check(result, key):
    return next(row for row in result["conditions"] if row["key"] == key)


@pytest.fixture
def balanced(monkeypatch):
    monkeypatch.setenv("MATCH_POLICY", "balanced")


@pytest.mark.parametrize("value,expected", [(None, "확인 필요"), ("", "확인 필요"), ("lenient", "확인 필요"),
                                            ("balanced", "가능"), (" Balanced ", "가능")])
def test_policy_is_read_from_the_environment_and_unknown_values_stay_conservative(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("MATCH_POLICY", raising=False)
    else:
        monkeypatch.setenv("MATCH_POLICY", value)
    assert matching.assess(STUDENT, notice(), [], DAY)["status"] == expected


def test_each_policy_labels_its_own_verdicts(monkeypatch):
    monkeypatch.delenv("MATCH_POLICY", raising=False)
    conservative = matching.assess(STUDENT, notice(), [], DAY)["policy_version"]
    monkeypatch.setenv("MATCH_POLICY", "balanced")
    balanced = matching.assess(STUDENT, notice(), [], DAY)["policy_version"]
    assert conservative.startswith("conservative") and balanced.startswith("balanced")


def test_balanced_still_excludes_a_notice_for_another_named_school(balanced):
    single_school = notice(대학구분="특정대학", 특정자격="○ 상지대학교 재학생 중 2~3학년 학생")
    result = matching.assess({**STUDENT, "school_name": "충남대학교"}, single_school, [], DAY)
    assert result["status"] == "불가"
    assert check(result, "school")["result"] == "불가"


@pytest.mark.parametrize("deadline,expected", [("2026-10-28", "불가"), ("2026-10-29", "가능"), ("", "가능")])
def test_balanced_excludes_only_a_passed_deadline(balanced, deadline, expected):
    assert matching.assess(STUDENT, notice(deadline=deadline), [], DAY)["status"] == expected


@pytest.mark.parametrize("gpa,scale,expected", [(3.9, 4.3, "가능"), (3.9, 4.5, "불가")])
def test_balanced_converts_a_numeric_gpa_to_the_45_scale_bucket(balanced, gpa, scale, expected):
    # 3.9/4.3 → 4.08/4.5 → '4.0' 구간, 3.9/4.5 → '3.5' 구간(3.5~4.0)이라 4.0 이상 기준에 못 미친다
    result = matching.assess({**STUDENT, "gpa": gpa, "gpa_scale": scale}, notice(성적기준="직전학기 4.0/4.5 이상"), [], DAY)
    assert check(result, "gpa")["result"] == expected


def test_balanced_reads_a_city_and_district_residence(balanced):
    profile = {"grade": "3", "income": "5", "gpa": "3.5",
               "residence": {"province": "경기", "city": "수원시", "district": "장안구"}}
    result = matching.assess(profile, notice(지역거주구분="○ 수원시 거주자"), [], DAY)
    assert check(result, "region")["result"] == "가능"


def test_web_matches_list_balanced_verdicts(client, auth_headers, add_notice, monkeypatch):
    monkeypatch.setenv("MATCH_POLICY", "balanced")
    add_notice(code="with-file", days_until=10, attachment_text="붙임 공고문",
               fields={**notice()["fields"], "학년구분": "제한없음"})
    current = client.get("/me/profile", headers=auth_headers).json()
    assert client.put("/me/profile", headers=auth_headers, json={**current, **STUDENT}).status_code == 200
    result = client.get("/me/matches", headers=auth_headers).json()
    assert [(item["code"], item["status"]) for item in result["items"]] == [("with-file", "가능")]
    assert [row["label"] for row in result["items"][0]["checks"]] == ["학년", "소득", "지역", "성적", "특정 자격"]
