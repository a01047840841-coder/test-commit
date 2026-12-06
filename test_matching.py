import datetime as dt

import pytest

from api import matching


DAY = dt.date(2026, 10, 29)


def notice(**fields):
    return {
        "code": "test", "org": "재단", "org_type": "기타", "deadline": "2026-10-29",
        "fields": {"학년구분": "제한없음", "소득기준": "제한없음", "성적기준": "제한없음",
                   "지역거주구분": "해당없음", **fields},
    }


def check(result, key):
    return next(row for row in result["conditions"] if row["key"] == key)


def test_empty_profile_does_not_exclude_unknown_eligibility():
    result = matching.assess({}, notice(학년구분="대학4학기"), [], DAY)
    assert result["status"] == "확인 필요"
    assert check(result, "grade")["result"] == "확인 필요"
    assert result["evaluated_at"] and result["policy_version"]


def test_explicit_semester_overrides_calendar_inference():
    result = matching.assess({"semester": "대학3학기", "grade": "2"}, notice(학년구분="대학3학기"), [], DAY)
    assert check(result, "grade")["result"] == "가능"


@pytest.mark.parametrize("gpa,scale,expected", [(3.19, 4.5, "불가"), (3.2, 4.5, "가능"), (3.1, 4.3, "확인 필요"), (0, 4.5, "불가"), (3.5, None, "확인 필요")])
def test_exact_gpa_compares_only_matching_explicit_scales(gpa, scale, expected):
    result = matching.assess({"semester": "대학4학기", "gpa": gpa, "gpa_scale": scale}, notice(성적기준="직전학기 3.2/4.5 이상"), [], DAY)
    assert check(result, "gpa")["result"] == expected


def test_numeric_gpa_does_not_guess_notice_scale():
    result = matching.assess({"gpa": 2.5, "gpa_scale": 4.5}, notice(성적기준="평점 3.0 이상"), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"


def test_unknown_guardian_residence_is_not_ineligible():
    profile = {"residence": {"province": "부산"}}
    result = matching.assess(profile, notice(지역거주구분="본인 또는 보호자가 서울에 거주"), [], DAY)
    assert check(result, "region")["result"] == "확인 필요"
    assert result["status"] == "확인 필요"


@pytest.mark.parametrize("text", ["본인 및 보호자가 서울 거주", "본인과 보호자가 모두 서울 거주"])
def test_guardian_and_requirement_cannot_pass_with_only_student_match(text):
    result = matching.assess({"residence": {"province": "서울"}}, notice(지역거주구분=text), [], DAY)
    assert check(result, "region")["result"] == "확인 필요"


def test_ambiguous_alternative_does_not_make_income_failure_definitive():
    result = matching.assess({"income_bracket": 10}, notice(소득기준="지원구간 3구간 이하 또는 다자녀"), [], DAY)
    assert result["status"] == "확인 필요"


def test_conjunctive_tags_do_not_pass_if_only_one_tag_matches():
    tags = [{"group": "가구", "tag": tag, "kind": "자격", "evidence": "다자녀 및 한부모", "source": "특정자격"} for tag in ("다자녀", "한부모")]
    result = matching.assess({"tags": ["다자녀"]}, notice(), tags, DAY)
    assert check(result, "special")["result"] == "확인 필요"


def test_unparsed_conditions_and_missing_evidence_need_review():
    result = matching.assess({}, notice(자격제한="타 장학금 수혜자 제외, 휴학생 불가"), [], DAY)
    assert result["status"] == "확인 필요"
    pending = [c for c in result["conditions"] if c["result"] == "확인 필요"]
    assert pending and all(c["source"] and c["reason"] for c in pending)
    assert matching.assess({}, {"code": "empty", "fields": {}}, [], DAY)["status"] == "확인 필요"


def test_deadline_includes_today_and_excludes_yesterday():
    assert check(matching.assess({}, notice(), [], DAY), "deadline")["result"] == "가능"
    yesterday = notice()
    yesterday["deadline"] = "2026-10-28"
    assert matching.assess({}, yesterday, [], DAY)["status"] == "불가"


def test_conditions_include_original_evidence_and_source():
    result = matching.assess({"income_bracket": 8}, notice(소득기준="학자금 지원 3구간 이하"), [], DAY)
    condition = check(result, "income")
    assert condition["result"] == "불가"
    assert condition["evidence"] == "학자금 지원 3구간 이하"
    assert condition["source"] == "상세:소득기준"


def test_preference_mismatch_does_not_exclude():
    tags = [{"group": "가구", "tag": "다자녀", "kind": "우대", "source": "선발방법", "evidence": "다자녀 우대"}]
    assert matching.assess({"tags": []}, notice(), tags, DAY)["status"] == "가능"


def test_cross_field_alternative_prevents_false_rejection():
    result = matching.assess({"income_bracket": 8}, notice(소득기준="3구간 이하", 특정자격="소득 조건 충족 또는 봉사활동 우수자"), [], DAY)
    assert result["status"] == "확인 필요"


def test_exact_43_gpa_keeps_original_scale():
    result = matching.assess({"gpa": 3.2, "gpa_scale": 4.3}, notice(성적기준="직전학기 3.2/4.3 이상"), [], DAY)
    assert check(result, "gpa")["result"] == "가능"


def test_unrecognized_grade_option_prevents_false_rejection():
    result = matching.assess({"semester": "대학4학기"}, notice(학년구분="대학3학기;특별대상"), [], DAY)
    assert check(result, "grade")["result"] == "확인 필요"


def test_explicit_exclusion_needs_current_source_evidence():
    tag = {"group": "가구", "tag": "다자녀", "kind": "제외", "source": "자격제한", "evidence": "다자녀 제외"}
    result = matching.assess({"tags": ["다자녀"]}, notice(자격제한="다자녀 제외"), [tag], DAY)
    assert result["status"] == "불가"
    result = matching.assess({"tags": ["다자녀"]}, notice(), [tag], DAY)
    assert result["status"] == "확인 필요"


def test_ambiguous_tag_exclusion_is_not_definitive():
    tag = {"group": "가구", "tag": "다자녀", "kind": "제외", "source": "자격제한", "evidence": "다자녀 중 고소득자 제외"}
    result = matching.assess({"tags": ["다자녀"]}, notice(자격제한=tag["evidence"]), [tag], DAY)
    assert result["status"] == "확인 필요"


def test_credit_requirement_is_not_satisfied_by_gpa_alone():
    result = matching.assess({"gpa": 3.5, "gpa_scale": 4.5}, notice(성적기준="3.0/4.5 이상 및 12학점 이상 이수"), [], DAY)
    assert result["status"] == "확인 필요"


@pytest.mark.parametrize("field", ["성적기준", "소득기준"])
def test_conditional_exemption_is_not_a_blanket_pass(field):
    result = matching.assess({}, notice(**{field: "장애인은 제한없음"}), [], DAY)
    assert result["status"] == "확인 필요"


def test_income_without_clear_comparator_is_not_ineligible():
    result = matching.assess({"income_bracket": 8}, notice(소득기준="지원구간 3구간"), [], DAY)
    assert result["status"] == "확인 필요"


def test_gpa_strict_threshold_does_not_pass_equality():
    result = matching.assess({"gpa": 3.0, "gpa_scale": 4.5}, notice(성적기준="3.0/4.5 초과"), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"


def test_gpa_footnote_exemption_is_not_discarded_before_judgment():
    result = matching.assess({"gpa": 2.5, "gpa_scale": 4.5, "tags": ["다자녀"]},
                             notice(성적기준="직전학기 3.0/4.5 이상\n※ 다자녀 학생 성적기준 면제"), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"
    assert result["status"] == "확인 필요"


@pytest.mark.parametrize("text", [
    "직전 학기까지 누계 평균평점 3.5이상 (4.5만점 기준)",
    "졸업 직전 최종 2개 학기 평점 평균 3.5학점 이상 (4.5 기준)",
    "고등학교 평균평점 3.5/4.5 이상",
    "서울대 재학생 평점 3.5/4.5 이상",
    "2025학년도 평균평점 3.5/4.5 이상",
])
@pytest.mark.parametrize("gpa", [2.5, 4.0])
def test_gpa_unknown_period_or_school_applicability_needs_review(text, gpa):
    result = matching.assess({"gpa": gpa, "gpa_scale": 4.5}, notice(성적기준=text), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"


@pytest.mark.parametrize("guardian", [False, True])
def test_city_match_is_preserved_when_profile_also_has_a_district(guardian):
    address = {"province": "경기", "city": "수원시", "district": "영통구"}
    if guardian:
        profile = {"residence": {"province": "부산"}, "guardian_residence": address}
        text = "본인 또는 보호자가 경기도 수원시 거주"
    else:
        profile = {"residence": address}
        text = "경기도 수원시 거주"
    result = matching.assess(profile, notice(지역거주구분=text), [], DAY)
    assert check(result, "region")["result"] == "가능"


@pytest.mark.parametrize("text", ["서울 소재 대학 재학생", "서울 소재 대학 재학생으로 부산 거주", "서울 이외 지역 거주자",
                                  "서울 거주자 제외", "서울 거주자 또는 이공계 학생", "서울 근무자", "서울 출생자", "서울 미거주자"])
@pytest.mark.parametrize("province", ["부산", "서울"])
def test_region_names_require_unambiguous_positive_residency(text, province):
    result = matching.assess({"residence": {"province": province}}, notice(지역거주구분=text), [], DAY)
    assert check(result, "region")["result"] == "확인 필요"


def test_explicit_region_residence_still_rejects_confirmed_mismatch():
    result = matching.assess({"residence": {"province": "부산"}}, notice(지역거주구분="서울 거주자"), [], DAY)
    assert check(result, "region")["result"] == "불가"


def test_gpa_exception_without_footnote_marker_still_needs_review():
    result = matching.assess({"gpa": 2.5, "gpa_scale": 4.5}, notice(성적기준="직전학기 3.0/4.5 이상, 장애학생 성적 무관"), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"


def test_unparsed_source_district_cannot_be_satisfied_by_city_alone():
    result = matching.assess({"residence": {"province": "경기", "city": "수원시", "district": "장안구"}},
                             notice(지역거주구분="경기도 수원시 영통구 거주"), [], DAY)
    assert check(result, "region")["result"] == "확인 필요"


@pytest.mark.parametrize("text", ["직전학년 평점 3.0/4.5 이상", "2개 학기 평균 평점 3.0/4.5 이상"])
def test_gpa_year_or_multiple_semester_aggregate_is_not_prior_semester(text):
    result = matching.assess({"gpa": 2.5, "gpa_scale": 4.5}, notice(성적기준=text), [], DAY)
    assert check(result, "gpa")["result"] == "확인 필요"
    assert result["status"] == "확인 필요"
