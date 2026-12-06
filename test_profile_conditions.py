"""The optional profile answers (docs/conditions.md 2절) must change the verdict.

An answered field is compared with the notice and gives 가능/불가. A field left empty is 확인 필요 under
the conservative rules and ignored under the balanced rules, which only judge what they can see.
"""
import datetime as dt

import pytest

from api import matching

DAY = dt.date(2026, 10, 29)
STUDENT = {"grade": "3", "income": "5", "sido": "광주", "sigungu": "광산구", "gpa": "3.5"}
POLICIES = ["conservative", "balanced"]


def notice(**fields):
    return {"code": "fields", "org": "테스트 장학재단", "org_type": "기타", "deadline": "2026-11-09",
            "fields": {"학년구분": "제한없음", "소득기준": "제한없음", "성적기준": "제한없음",
                       "지역거주구분": "해당없음", **fields}}


def assess(profile, item):
    return matching.assess(profile, item, [], DAY)


def row(result, key):
    return next((c for c in result["conditions"] if c["key"] == key), None)


def verdict(result, key):
    """The row's result, or None when the check did not produce a row."""
    found = row(result, key)
    return found["result"] if found else None


@pytest.fixture(params=POLICIES)
def policy(request, monkeypatch):
    monkeypatch.setenv("MATCH_POLICY", request.param)
    return request.param


def use(monkeypatch, policy):
    monkeypatch.setenv("MATCH_POLICY", policy)


# ---------- 대학구분 C04 ----------

@pytest.mark.parametrize("mine,expected", [("4년제(5~6년제포함)", "가능"), ("원격대학", "불가")])
def test_university_type_is_compared_with_the_listed_types(policy, mine, expected):
    result = assess({**STUDENT, "university_type": mine}, notice(대학구분="4년제(5~6년제포함); 전문대(2~3년제)"))
    assert verdict(result, "university") == expected
    assert result["status"] != "불가" if expected == "가능" else result["status"] == "불가"


def test_unanswered_university_type_is_review_only_under_conservative(monkeypatch):
    item = notice(대학구분="4년제(5~6년제포함)")
    use(monkeypatch, "conservative")
    unanswered = row(assess(STUDENT, item), "university")
    assert unanswered and unanswered["result"] == "확인 필요" and "대학구분" in unanswered["reason"]
    use(monkeypatch, "balanced")
    assert row(assess(STUDENT, item), "university") is None


def test_a_list_with_no_restriction_does_not_hold_back_the_notice(policy):
    item = notice(대학구분="4년제(5~6년제포함); 원격대학; 제한없음", 학과구분="공학계열; 인문계열; 제한없음")
    result = assess({**STUDENT, "university_type": "해외대학", "department_group": "의약계열"}, item)
    held = [c for c in result["conditions"] if c["source"] in ("상세:대학구분", "상세:학과구분") and c["result"] != "가능"]
    assert held == []


@pytest.mark.parametrize("value", [";", "특정대학"])
def test_a_notice_side_gap_is_review_under_conservative_and_ignored_under_balanced(monkeypatch, value):
    profile = {**STUDENT, "university_type": "4년제(5~6년제포함)"}
    use(monkeypatch, "conservative")
    assert verdict(assess(profile, notice(대학구분=value)), "university") == "확인 필요"
    use(monkeypatch, "balanced")
    assert row(assess(profile, notice(대학구분=value)), "university") is None


# ---------- 계열 C06 ----------

@pytest.mark.parametrize("mine,expected", [("자연계열", "가능"), ("인문계열", "불가")])
def test_department_group_is_compared_with_the_listed_groups(policy, mine, expected):
    result = assess({**STUDENT, "department_group": mine}, notice(학과구분="공학계열; 자연계열"))
    assert verdict(result, "department") == expected


def test_a_specific_department_option_is_never_a_rejection(monkeypatch):
    profile = {**STUDENT, "department_group": "인문계열"}
    item = notice(학과구분="공학계열; 특정학과")  # 인문계열이라도 원문의 특정 학과에 들 수 있다
    use(monkeypatch, "conservative")
    assert verdict(assess(profile, item), "department") == "확인 필요"
    use(monkeypatch, "balanced")
    assert row(assess(profile, item), "department") is None


# ---------- 나이 C14 ----------

@pytest.mark.parametrize("birth_year,expected", [(2000, "가능"), (1996, "확인 필요"), (1995, "불가")])
def test_birth_year_is_compared_with_the_age_limit(policy, birth_year, expected):
    # 2026년에 2000년생은 만 25~26세, 1996년생은 생일에 따라 만 29 또는 30세, 1995년생은 만 30~31세
    result = assess({**STUDENT, "birth_year": birth_year}, notice(특정자격="○ 만 29세 이하 대학생"))
    assert verdict(result, "age") == expected


def test_a_guardian_age_limit_is_not_the_students(policy):
    result = assess({**STUDENT, "birth_year": 1980}, notice(특정자격="○ 세대주가 만 65세 이하"))
    assert row(result, "age") is None


# ---------- 국가장학금 신청 C16 ----------

@pytest.mark.parametrize("applied,kind,expected", [(True, None, "가능"), (False, None, "불가")])
def test_national_scholarship_application_is_required_when_the_notice_says_so(policy, applied, kind, expected):
    item = notice(특정자격="○ 2026년 2학기 한국장학재단 국가장학금 신청자")
    result = assess({**STUDENT, "national_scholarship_applied": applied, "national_scholarship_type": kind}, item)
    assert verdict(result, "national") == expected


@pytest.mark.parametrize("text,kind,expected", [
    ("○ 2026년도 2학기 국가장학금 I유형(또는 다자녀)을 신청한 자", "I유형", "가능"),
    ("○ 2026년도 2학기 국가장학금 I유형(또는 다자녀)을 신청한 자", "다자녀 유형", "가능"),
    ("○ 2026년도 2학기 국가장학금 I유형을 신청한 자", "II유형", "불가"),  # '또는'이 있으면 conservative는 불가를 낮춘다
])
def test_national_scholarship_type_must_be_one_the_notice_names(policy, text, kind, expected):
    result = assess({**STUDENT, "national_scholarship_applied": True, "national_scholarship_type": kind}, notice(특정자격=text))
    assert verdict(result, "national") == expected


def test_a_loan_alternative_keeps_a_non_applicant_in_review(policy):
    item = notice(특정자격="○ 2026-2학기 한국장학재단 국가장학금 또는 대출 신청 대학생")
    assert verdict(assess({**STUDENT, "national_scholarship_applied": False}, item), "national") == "확인 필요"


def test_mentioning_the_national_scholarship_is_not_a_requirement(policy):
    item = notice(특정자격="○ 한국장학재단의 국가장학금 신청 및 수혜가 가능한 학교 재학생")
    assert row(assess({**STUDENT, "national_scholarship_applied": False}, item), "national") is None


# ---------- 거주기간 C19 ----------

EITHER = "○ 공고일 현재 학생 또는 보호자가 진주시에 1년 이상 주소를 두고 계속 거주중인 자"
JINJU = {"province": "경남", "city": "진주시", "district": None}


def resident(months, guardian=None):
    return {**STUDENT, "sido": "경남", "sigungu": "진주시", "residence": {**JINJU, "months": months},
            "guardian_residence": guardian}


@pytest.mark.parametrize("months,expected", [(24, "가능"), (12, "가능")])
def test_residence_period_long_enough_passes(policy, months, expected):
    assert verdict(assess(resident(months), notice(지역거주구분=EITHER)), "residence_period") == expected


def test_a_short_stay_with_an_unanswered_guardian_is_not_rejected(monkeypatch):
    # 부모님 거주지를 비우면 balanced는 '나와 같은 곳'으로 보지만 부모님이 산 기간은 모른다
    use(monkeypatch, "balanced")
    assert verdict(assess(resident(6), notice(지역거주구분=EITHER)), "residence_period") is None
    use(monkeypatch, "conservative")
    assert verdict(assess(resident(6), notice(지역거주구분=EITHER)), "residence_period") == "확인 필요"


def test_a_short_stay_fails_when_the_guardian_lives_elsewhere(policy):
    profile = resident(6, guardian={"province": "서울", "city": "관악구", "district": None, "months": 120})
    assert verdict(assess(profile, notice(지역거주구분=EITHER)), "residence_period") == "불가"


def test_the_guardians_stay_counts_when_the_notice_accepts_either(policy):
    profile = resident(6, guardian={**JINJU, "months": 120})
    assert verdict(assess(profile, notice(지역거주구분=EITHER)), "residence_period") == "가능"


@pytest.mark.parametrize("guardian_months,expected", [(48, "가능"), (12, "불가")])
def test_a_guardian_only_period_ignores_the_students_stay(policy, guardian_months, expected):
    text = "○ 보호자가 공고일 현재 3년 이상 계속하여 영광군에 주민등록을 두고 있어야 함"
    profile = {**STUDENT, "residence": {"province": "전남", "city": "영광군", "district": None, "months": 240},
               "guardian_residence": {"province": "전남", "city": "영광군", "district": None, "months": guardian_months}}
    assert verdict(assess(profile, notice(지역거주구분=text)), "residence_period") == expected


@pytest.mark.parametrize("months,expected", [(18, "가능"), (8, "확인 필요")])
def test_two_periods_decide_only_above_the_longer_one(policy, months, expected):
    text = "○ 본인 또는 보호자의 주소가 공고일 기준 6개월(1년) 이상 익산시에 연속하여 주소를 두고 있는 자"
    profile = {**STUDENT, "sido": "전북", "sigungu": "익산시",
               "residence": {"province": "전북", "city": "익산시", "district": None, "months": months},
               "guardian_residence": {"province": "서울", "city": "관악구", "district": None, "months": 120}}
    assert verdict(assess(profile, notice(지역거주구분=text)), "residence_period") == expected


def test_unanswered_period_is_review_only_under_conservative(monkeypatch):
    profile = {**STUDENT, "sido": "경남", "sigungu": "진주시"}
    use(monkeypatch, "conservative")
    assert verdict(assess(profile, notice(지역거주구분=EITHER)), "residence_period") == "확인 필요"
    use(monkeypatch, "balanced")
    assert row(assess(profile, notice(지역거주구분=EITHER)), "residence_period") is None


def test_no_period_row_when_nobody_lives_there(policy):
    profile = {**STUDENT, "residence": {"province": "광주", "city": "광산구", "district": None, "months": 240}}
    assert row(assess(profile, notice(지역거주구분=EITHER)), "residence_period") is None


# ---------- 이수학점 C22 ----------

@pytest.mark.parametrize("credits,expected", [(12, "가능"), (9, "불가")])
def test_previous_semester_credits_are_compared(policy, credits, expected):
    item = notice(성적기준="○ 직전학기 10학점 이상 이수하고 평균평점 2.5 이상")
    assert verdict(assess({**STUDENT, "credits": credits}, item), "credits") == expected


def test_an_exception_keeps_too_few_credits_in_review(policy):
    item = notice(성적기준="○ 재학생: 직전학기 12학점 이상 이수 ○ 신입생/편입생/재입학생: 첫 학기에 한해 이수학점 미적용")
    assert verdict(assess({**STUDENT, "credits": 9}, item), "credits") == "확인 필요"


def test_unanswered_credits_give_one_review_row_under_conservative(monkeypatch):
    item = notice(성적기준="○ 직전학기 12학점 이상 이수")
    use(monkeypatch, "conservative")
    rows = [c for c in assess(STUDENT, item)["conditions"] if c["key"] == "credits"]
    assert [c["result"] for c in rows] == ["확인 필요"] and "이수학점" in rows[0]["reason"]
    use(monkeypatch, "balanced")
    assert row(assess(STUDENT, item), "credits") is None


def test_a_gpa_written_in_credits_is_not_a_credit_requirement(policy):
    item = notice(성적기준="○ 직전학기 평균 3.5학점 이상 취득")
    assert row(assess({**STUDENT, "credits": 4}, item), "credits") is None


# ---------- 학기 C05 ----------

def test_balanced_uses_the_semester_the_member_picked(monkeypatch):
    use(monkeypatch, "balanced")  # 10월이라 학년만으로는 3학년 2학기(대학6학기)로 본다
    result = assess({**STUDENT, "semester": "대학5학기"}, notice(학년구분="대학5학기"))
    assert verdict(result, "grade") == "가능"


def test_conservative_reads_a_grade_list_that_includes_no_restriction(monkeypatch):
    use(monkeypatch, "conservative")
    grades = "제한없음; 대학신입생; 대학2학기; 대학3학기; 대학4학기; 대학5학기; 대학6학기; 대학7학기; 대학8학기이상"
    assert verdict(assess(STUDENT, notice(학년구분=grades)), "grade") == "가능"


# ---------- 화면 계약 ----------

def test_the_web_rows_show_the_new_checks_inside_the_five_rows(client, auth_headers, add_notice, monkeypatch):
    monkeypatch.setenv("MATCH_POLICY", "balanced")
    add_notice(code="stay-and-credits", days_until=10, fields={
        "학년구분": "제한없음", "소득기준": "제한없음", "대학구분": "제한없음", "학과구분": "제한없음",
        "지역거주구분": "○ 공고일 기준 광주광역시 광산구에 1년 이상 거주하는 자",
        "성적기준": "○ 직전학기 12학점 이상 이수"})
    current = client.get("/me/profile", headers=auth_headers).json()
    profile = {**current, **STUDENT, "credits": 9,
               "residence": {"province": "광주", "city": "광산구", "district": None, "months": 6}}
    assert client.put("/me/profile", headers=auth_headers, json=profile).status_code == 200
    assert client.get("/me/matches", headers=auth_headers).json()["items"] == []  # 불가는 목록에서 빠진다
    rows = {r["label"]: r["result"] for r in client.get("/me/matches/stay-and-credits", headers=auth_headers).json()["checks"]}
    assert rows == {"학년": "가능", "소득": "가능", "지역": "불가", "성적": "불가", "특정 자격": "가능"}


# ---------- 해당 사항 C15 ----------

def tag(name, group="가구"):
    return {"group": group, "tag": name, "kind": "자격", "source": "상세:특정자격", "evidence": name}


def with_tags(profile, item_tags):
    return matching.assess(profile, notice(특정자격="○ 대상 가구의 자녀"), item_tags, DAY)


@pytest.mark.parametrize("mine,expected", [([], "불가"), (["다자녀"], "가능"), (None, "확인 필요")])
def test_none_of_the_household_tags_rejects_a_household_only_notice(policy, mine, expected):
    assert verdict(with_tags({**STUDENT, "tags": mine}, [tag("다자녀")]), "special") == expected


def test_none_of_several_household_tags_still_rejects(policy):
    assert verdict(with_tags({**STUDENT, "tags": []}, [tag("다자녀"), tag("한부모")]), "special") == "불가"


@pytest.mark.parametrize("required", [[tag("저소득")], [tag("다자녀"), tag("저소득")], [tag("이공계", "전공")]])
def test_a_tag_the_form_does_not_ask_keeps_the_notice_in_review(policy, required):
    # 저소득·기초·차상위는 소득분위로, 전공 태그는 계열로 정해지므로 '해당 사항: 해당 없음'으로는 거르지 않는다
    assert verdict(with_tags({**STUDENT, "tags": []}, required), "special") == "확인 필요"


def test_the_web_list_drops_a_household_notice_after_choosing_none(client, auth_headers, add_notice, monkeypatch):
    monkeypatch.setenv("MATCH_POLICY", "balanced")
    add_notice(code="multi-child", days_until=10, tags=[{"tag": "다자녀", "group": "가구", "kind": "자격"}])
    add_notice(code="anyone", days_until=12)
    current = client.get("/me/profile", headers=auth_headers).json()
    assert client.put("/me/profile", headers=auth_headers, json={**current, **STUDENT, "tags": []}).status_code == 200
    assert [item["code"] for item in client.get("/me/matches", headers=auth_headers).json()["items"]] == ["anyone"]


# ---------- 계열로 정하는 전공 태그, 계열 '해당없음'(본부 직속), 자율전공 ----------

@pytest.mark.parametrize("group,expected", [("공학계열", "가능"), ("자연계열", "가능"), ("사회계열", "불가")])
def test_a_science_and_engineering_notice_is_judged_by_the_department_group(policy, group, expected):
    assert verdict(with_tags({**STUDENT, "department_group": group}, [tag("이공계", "전공")]), "special") == expected


def test_an_unanswered_group_asks_for_the_group_not_the_household_list(policy):
    special = row(with_tags(STUDENT, [tag("이공계", "전공")]), "special")
    assert special["result"] == "확인 필요" and "계열" in special["reason"] and "해당 사항" not in special["reason"]


@pytest.mark.parametrize("undeclared,expected", [(None, "불가"), (False, "불가"), (True, "확인 필요")])
def test_no_group_is_rejected_unless_the_major_is_still_open(policy, undeclared, expected):
    # 본부 직속(계열 해당없음)은 이공계가 아니다. 자율전공이면 아직 전공을 정하기 전이라 정할 수 없다
    profile = {**STUDENT, "department_group": "해당없음", "undeclared_major": undeclared}
    assert verdict(with_tags(profile, [tag("이공계", "전공")]), "special") == expected


def test_an_open_major_inside_a_group_counts_as_that_group(policy):
    profile = {**STUDENT, "department_group": "공학계열", "undeclared_major": True}
    assert verdict(with_tags(profile, [tag("이공계", "전공")]), "special") == "가능"


@pytest.mark.parametrize("group,expected", [("자연계열", "확인 필요"), ("인문계열", "불가")])
def test_a_field_spanning_groups_is_decided_only_outside_them(policy, group, expected):
    # 농림·수산은 자연·공학 계열 어느 학과일지 몰라 그 계열이면 정할 수 없다
    assert verdict(with_tags({**STUDENT, "department_group": group}, [tag("농림·수산", "전공")]), "special") == expected


def test_a_religion_tag_is_not_a_department(policy):
    assert verdict(with_tags({**STUDENT, "department_group": "사회계열"}, [tag("종교·신학", "전공")]), "special") == "확인 필요"


def test_household_and_major_tags_both_missing_rejects(policy):
    profile = {**STUDENT, "tags": [], "department_group": "사회계열"}
    assert verdict(with_tags(profile, [tag("다자녀"), tag("이공계", "전공")]), "special") == "불가"


@pytest.mark.parametrize("undeclared,expected", [(None, "불가"), (True, "확인 필요")])
def test_the_department_checkbox_reads_no_group_and_open_major(policy, undeclared, expected):
    profile = {**STUDENT, "department_group": "해당없음", "undeclared_major": undeclared}
    assert verdict(assess(profile, notice(학과구분="공학계열; 자연계열")), "department") == expected


def test_the_profile_keeps_no_group_and_open_major(client, auth_headers):
    current = client.get("/me/profile", headers=auth_headers).json()
    saved = client.put("/me/profile", headers=auth_headers,
                       json={**current, **STUDENT, "department_group": "해당없음", "undeclared_major": True})
    assert saved.status_code == 200, saved.text
    again = client.get("/me/profile", headers=auth_headers).json()
    assert (again["department_group"], again["undeclared_major"]) == ("해당없음", True)


# ---------- 학년구분 선택지가 빈 공고: 특정자격 문장의 학년 ----------
# KOSAF 원문에서 학년구분이 빈 칸(<li> </li>)인데 특정자격에만 학년이 적힌 공고가 있다(꿈도전지원금).

DREAM = "○ 현역 군인 및 군무원의 자녀 중 2026년도 대학 신입생(1학기)"


def blank_boxes(**fields):
    return notice(학년구분="; ", 대학구분="; ", 학과구분="; ", **fields)


@pytest.mark.parametrize("grade,expected", [("1", "가능"), ("3", "불가")])
def test_an_empty_grade_box_takes_the_grade_from_the_eligibility_text(policy, grade, expected):
    # '2026년도 신입생'은 그해 입학한 1학년 전체다. 마감이 10월이면 대상은 지금 1학년 2학기다
    result = assess({**STUDENT, "grade": grade}, blank_boxes(특정자격=DREAM))
    grade_row = row(result, "grade")
    assert grade_row["result"] == expected
    assert grade_row["source"] == "상세:특정자격" and "신입생" in grade_row["evidence"]


@pytest.mark.parametrize("grade,expected", [("2", "가능"), ("4", "불가")])
def test_a_year_range_in_the_text_is_read(policy, grade, expected):
    item = blank_boxes(특정자격="○ 국내 대학 2~3학년 재학생")
    assert verdict(assess({**STUDENT, "grade": grade}, item), "grade") == expected


@pytest.mark.parametrize("text", ["○ 교육부에서 인정하는 국내외 대학에 재학중인 대학생(신입생포함)",
                                  "○ 2026년도 2학기 국가장학금 I유형(또는 다자녀)을 신청한 자",
                                  "○ 2026학년도 1학기 재학생"])
def test_text_that_only_mentions_a_term_or_includes_freshmen_is_not_a_grade_limit(monkeypatch, text):
    use(monkeypatch, "balanced")
    assert verdict(assess({**STUDENT, "grade": "3"}, blank_boxes(특정자격=text)), "grade") == "가능"


def test_a_filled_grade_box_wins_over_the_text(policy):
    item = notice(학년구분="대학5학기; 대학6학기", 특정자격="○ 대학 신입생")
    assert verdict(assess({**STUDENT, "grade": "3"}, item), "grade") == "가능"


def test_the_keyword_table_takes_the_grade_from_the_text_too():
    from keywords import condition_keywords
    rows = [r for r in condition_keywords(blank_boxes(특정자격=DREAM)["fields"], "국방부", "기타", []) if r["kind"] == "학년"]
    assert sorted(r["value"] for r in rows) == ["대학2학기", "대학신입생"]
    assert all(r["source"] == "상세:특정자격" for r in rows)


# ---------- 군인·군무원 자녀 ----------

def test_a_soldier_or_military_civilian_family_is_tagged():
    from tags import tag_item
    found = {(group, name, kind) for group, name, kind, *_ in tag_item("꿈도전지원금", {"특정자격": DREAM})}
    assert ("가구", "제대군인·군인", "자격") in found


@pytest.mark.parametrize("mine,expected", [(None, "확인 필요"), ([], "불가"), (["제대군인·군인"], "확인 필요")])
def test_the_broad_military_tag_never_confirms_a_specific_military_group(policy, mine, expected):
    # '제대군인·군인'은 현역·제대·장기복무·군무원·자녀를 묶은 선택지라 '현역 군인·군무원 자녀'인지는 원문으로 확인한다
    profile = {**STUDENT, "grade": "1", "tags": mine}
    result = matching.assess(profile, blank_boxes(특정자격=DREAM), [tag("제대군인·군인")], DAY)
    assert verdict(result, "special") == expected
