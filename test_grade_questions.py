"""Grade absence must come from the source field, not a missing keyword or a guessed exception."""
import pytest


def fields(gpa):
    return {"학년구분": "제한없음", "소득기준": "제한없음", "지역거주구분": "해당없음",
            "대학구분": "제한없음", "성적기준": gpa}


@pytest.mark.parametrize("policy", ["conservative", "balanced"])
def test_grade_absence_uses_source_fields_without_ai(client, auth_headers, add_notice, monkeypatch, policy):
    monkeypatch.setenv("MATCH_POLICY", policy)
    add_notice(code="explicit", fields=fields("○ 성적 제한 없음"), days_until=5)
    add_notice(code="not-applicable", fields=fields("해당없음"), days_until=2)
    for code, gpa in [("empty", ""), ("refer", "공고문 참조"),
                      ("conditional", "장애학생은 성적 제한 없음"),
                      ("threshold", "직전학기 3.0/4.5 이상")]:
        add_notice(code=code, fields=fields(gpa))
    response = client.post("/ask", headers=auth_headers, json={"question": "성적 기준이 없는 장학금은?"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "답변"
    assert [i["code"] for i in result["items"]] == ["not-applicable", "explicit"]
    assert result["items"][0]["evidence"][0]["quote"] == "해당없음"
    assert result["items"][0]["evidence"][0]["source"] == "상세:성적기준"
    assert all(i["verified"] for i in result["items"])
    assert "원문" in result["answer"] and "성적" in result["answer"]


def test_grade_answer_keeps_member_scope_and_only_open_scholarships(client, auth_headers, add_notice):
    assert client.put("/me/profile", headers=auth_headers,
                      json={"grade": "2", "income": "8", "sido": "서울"}).status_code == 200
    add_notice(code="valid", fields=fields("제한없음"))
    add_notice(code="loan", fields=fields("제한없음"), product_type="학자금대출")
    add_notice(code="closed", fields=fields("제한없음"), days_until=-1)
    add_notice(code="ineligible", fields={**fields("제한없음"), "소득기준": "학자금 지원 3구간 이하"})
    response = client.post("/ask", headers=auth_headers, json={"question": "성적 제한이 없다고 표시된 장학금은?"})
    assert response.status_code == 200, response.text
    assert [i["code"] for i in response.json()["items"]] == ["valid"]


def test_missing_grade_is_not_reported_as_unrestricted(client, auth_headers, add_notice):
    add_notice(fields=fields(""))
    response = client.post("/ask", headers=auth_headers, json={"question": "성적 안 보는 장학금 있어?"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "확인 필요" and result["items"] == []
    assert "정보" in result["answer"] and "없음" in result["answer"]


def test_grade_list_does_not_call_unknown_deadlines_open(client, auth_headers, add_notice):
    add_notice(code="valid", fields=fields("해당없음"))
    for code, deadline in [("unknown", "미정"), ("always", "상시"), ("invalid", "2099-99-99")]:
        add_notice(code=code, deadline=deadline, fields=fields("해당없음"))
    response = client.post("/ask", headers=auth_headers, json={"question": "성적 기준이 없는 장학금은?"})
    assert response.status_code == 200, response.text
    assert [item["code"] for item in response.json()["items"]] == ["valid"]


def test_grade_results_report_total_and_keep_nearest_deadlines(client, auth_headers, add_notice):
    for n in range(8):
        add_notice(code=f"notice-{n}", days_until=n + 1, fields=fields("해당없음"))
    response = client.post("/ask", headers=auth_headers, json={"question": "성적 상관없는 장학금 알려줘"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["total"] == 8
    assert [i["code"] for i in result["items"]] == [f"notice-{n}" for n in range(5)]
    assert "8건" in result["answer"] and "5건" in result["answer"]


@pytest.mark.parametrize("question", ["성적 기준이 없는 장학금 중 소득 3구간 대상은?",
                                      "성적 제한이 없는 장학금의 제출 서류는?",
                                      "성적 기준이 3.0 이상인 장학금은?"])
def test_other_constraints_are_not_silently_answered_by_grade_only(client, auth_headers, add_notice, question):
    add_notice(fields=fields("성적 제한 없음"), attachment_text="성적 기준 3.0 이상, 소득 3구간, 제출 서류 안내")
    response = client.post("/ask", headers=auth_headers, json={"question": question})
    # These questions still require the normal AI answer path (unconfigured in this fixture).
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "AI_UNAVAILABLE"


@pytest.mark.parametrize("value,expected", [
    ("○ 해당 없음", True), ("성적과 관계없음", True), ("성적 무관", True),
    ("", False), ("-", False), ("공고문 참조", False),
    ("신입생은 성적 무관", False), ("성적 제한 없음\n재학생은 3.0 이상", False),
    ("장애학생에 한하여 성적 기준 없음", False),
])
def test_grade_absence_requires_the_entire_source_to_be_unconditional(value, expected):
    from api.grade_questions import explicit_no_grade_limit
    assert explicit_no_grade_limit(value) is expected


@pytest.mark.parametrize("question,expected", [
    ("마감이 가장 가까운 장학금은?", "nearest"),
    ("맞춤 장학금의 지원 금액을 알려줘", "지원금액"),
])
def test_all_other_list_suggestions_answer_from_db_without_ai(client, auth_headers, add_notice, question, expected):
    add_notice(code="later", days_until=7, fields={**fields("제한없음"), "지원금액": "100만원"})
    add_notice(code="nearest", days_until=1, fields={**fields("제한없음"), "지원금액": "200만원"})
    add_notice(code="expired", days_until=-1, fields={**fields("제한없음"), "지원금액": "500만원"})
    add_notice(code="loan", days_until=1, product_type="학자금대출", fields=fields("제한없음"))
    result = client.post("/ask", headers=auth_headers, json={"question": question})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "답변" and body["retrieval"] == "structured"
    assert body["items"][0]["code"] == "nearest"
    assert {i["code"] for i in body["items"]} <= {"nearest", "later"}
    if expected == "지원금액":
        assert "200만원" in body["answer"] and body["items"][0]["evidence"][0]["source"] == "상세:지원금액"
    else:
        assert body["items"][0]["deadline"] in body["answer"]


@pytest.mark.parametrize("question,field,quote", [
    ("제출 서류는 뭐가 필요해?", "제출처 및제출서류", "재학증명서와 가족관계증명서 각 1부"),
    ("이 공고의 성적 기준은?", "성적기준", "해당없음"),
    ("신청 기간과 마감일을 알려줘", "신청기간", "2026년 10월 1일부터 온라인 접수"),
])
def test_every_notice_suggestion_answers_exact_source_without_ai(client, auth_headers, add_notice, question, field, quote):
    add_notice(code="target", fields={**fields("해당없음"), field: quote})
    add_notice(code="other", fields={**fields("해당없음"), field: "다른 공고 자료"})
    response = client.post("/scholarships/target/ask", headers=auth_headers, json={"question": question})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "답변" and quote in body["answer"]
    assert body["verified"] is True
    assert any(e["source"] == f"상세:{field}" and e["quote"] == quote for e in body["evidence"])
    assert "다른 공고 자료" not in body["answer"]


def test_missing_document_list_never_means_no_documents_required(client, auth_headers, add_notice):
    add_notice(fields={**fields("해당없음"), "제출처 및제출서류": ""})
    response = client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "제출 서류는 뭐가 필요해?"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "확인 필요" and body["verified"] is False
    assert "원문" in body["answer"] and "안내" in body["answer"]


def test_deadline_question_does_not_drop_an_extra_requested_condition(client, auth_headers, add_notice):
    add_notice(attachment_text="마감이 가장 가까운 장학금의 제출 서류 안내")
    response = client.post("/ask", headers=auth_headers, json={"question": "마감이 가장 가까운 장학금의 제출 서류는?"})
    assert response.status_code == 503
