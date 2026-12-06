"""School restrictions must not become eligibility or exclusion by guesswork."""
import datetime as dt

import pytest

from api.matching import assess

DAY = dt.date(2026, 10, 29)
REQUIREMENT = "○ 상지대학교 재학생 중 2~3학년 학생"


def notice(text=REQUIREMENT, **extra):
    return {
        "code": "school-only", "org": "상지학원발전기금재단", "org_type": "기타",
        "deadline": "2026-11-09", "fields": {
            "학년구분": "대학5학기; 대학6학기", "소득기준": "해당없음",
            "지역거주구분": "해당없음", "성적기준": "제한없음",
            "대학구분": "특정대학", "특정자격": text, **extra,
        },
    }


def profile(school=None):
    return {"grade": "3", "income": "9", "sido": "대전", "sigungu": "서구",
            "gpa": "3.5", "school_name": school}


@pytest.mark.parametrize("school", ["충남대학교", "상지영서대학교"])
def test_known_other_school_is_ineligible_even_when_basic_conditions_match(school):
    result = assess(profile(school), notice(), [], DAY)
    assert result["status"] == "불가"
    failed = [c for c in result["conditions"] if c["result"] == "불가"]
    assert any(c["evidence"] == REQUIREMENT and c["source"] == "상세:특정자격" for c in failed)


@pytest.mark.parametrize("school", [None, "", "   ", "모름", "상지대", "상지대학교 원주캠퍼스"])
def test_missing_or_unresolved_school_name_requires_review(school):
    result = assess(profile(school), notice(), [], DAY)
    assert result["status"] == "확인 필요"
    assert any(c["id"] == "C25" and c["result"] == "확인 필요" for c in result["conditions"])


@pytest.mark.parametrize("school", ["상지대학교", " 상지대학교 "])
def test_matching_school_confirms_only_school_not_all_eligibility(school):
    result = assess(profile(school), notice(성적기준="○ 직전학기 성적 B학점 이상"), [], DAY)
    assert any(c["id"] == "C25" and c["result"] == "가능" for c in result["conditions"])
    assert result["status"] == "확인 필요"


@pytest.mark.parametrize("text", [
    "상지대학교 재학생 또는 지역 주민",
    "상지대학교 재학생 제외",
    "상지대학교 재학생 우대",
    "상지대학교 재학생의 자녀",
    "상지대학교 및 연세대학교 재학생",
    "상지대학교 재학생 중 일부 학과는 제외",
    "상지대학교 재학생\n※ 지역 주민도 신청 가능",
    "상지대학교 재학생\n또는 타 대학 재학생",
])
def test_unparsed_school_relations_do_not_reject_other_schools(text):
    assert assess(profile("충남대학교"), notice(text), [], DAY)["status"] == "확인 필요"


def test_exception_in_another_field_prevents_false_school_rejection():
    item = notice(기타조건="다만 재단이 추천한 타 대학 학생은 예외")
    assert assess(profile("충남대학교"), item, [], DAY)["status"] == "확인 필요"


def test_school_named_only_as_provider_is_not_an_eligibility_requirement():
    item = notice("제한없음", 대학구분="제한없음")
    assert assess(profile("충남대학교"), item, [], DAY)["status"] == "가능"


def test_school_verdict_reaches_saved_profile_matches_and_alerts(client, auth_headers, add_notice):
    add_notice(code="school-only", fields=notice()["fields"])
    supplied = profile("충남대학교")
    assert client.put("/me/profile", headers=auth_headers, json=supplied).status_code == 200
    response = client.get("/me/matches", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["summary"]["ineligible"] == 1
    detail = client.get("/me/matches/school-only", headers=auth_headers).json()
    assert detail["status"] == "불가"
    special = next(c for c in detail["checks"] if c["key"] == "special")
    assert special["result"] == "불가"
    assert "상지대학교" in special["reason"]
    assert client.get("/me/alerts", headers=auth_headers).json()["items"] == []
    supplied["school_name"] = None
    assert client.put("/me/profile", headers=auth_headers, json=supplied).status_code == 200
    result = client.get("/me/matches", headers=auth_headers).json()
    assert result["summary"]["eligible"] == 0
    assert result["items"][0]["status"] == "확인 필요"
    assert client.get("/me/profile", headers=auth_headers).json()["school_name"] is None


@pytest.mark.parametrize("school", ["상지대학", "전문대학", "일반대학", "국립대학", "원격대학", "기술대학", "타대학", "기타대학"])
def test_alias_or_school_category_is_not_a_confirmed_other_school(school):
    assert assess(profile(school), notice(), [], DAY)["status"] == "확인 필요"


@pytest.mark.parametrize("text", ["전문대학 재학생", "일반대학 재학생", "국립대학 재학생",
                                  "원격대학 재학생", "기술대학 재학생", "타대학 재학생", "기타대학 재학생"])
def test_school_category_in_notice_is_not_a_specific_school(text):
    assert assess(profile("상지대학교"), notice(text), [], DAY)["status"] == "확인 필요"


@pytest.mark.parametrize("extra", [
    {"기타조건": "지역 주민도 신청 가능"},
    {"기타조건": "재단 추천자는 학교 무관"},
    {"지역거주구분": "상지대학교 재학 또는 대전 거주"},
])
def test_cross_field_school_alternative_remains_visible(client, auth_headers, add_notice, extra):
    add_notice(code="school-alternative", fields=notice(**extra)["fields"])
    assert client.put("/me/profile", headers=auth_headers, json=profile("충남대학교")).status_code == 200
    result = client.get("/me/matches", headers=auth_headers).json()
    assert [r["code"] for r in result["items"]] == ["school-alternative"]
    assert result["items"][0]["status"] == "확인 필요"


def test_conflicting_named_school_fields_require_review():
    item = notice(대학구분="충남대학교 재학생")
    assert assess(profile("충남대학교"), item, [], DAY)["status"] == "확인 필요"


def test_direct_matching_accepts_school_name(client, auth_headers, add_notice):
    add_notice(code="school-only", fields=notice()["fields"])
    result = client.post("/scholarships/match", headers=auth_headers, json=profile("충남대학교"))
    assert result.status_code == 200
    assert result.json()["items"] == []
    assert result.json()["summary"]["ineligible"] == 1
