import pytest


@pytest.mark.parametrize("path", ["/ask", "/scholarships/notice-1/ask"])
def test_questions_require_authentication(client, path):
    response = client.post(path, json={"question": "지원 서류는 무엇인가요?"})
    assert response.status_code == 401


@pytest.mark.parametrize("question", ["", "   ", "가" * 1001])
def test_question_limits(client, auth_headers, question):
    assert client.post("/ask", headers=auth_headers, json={"question": question}).status_code == 422


def test_single_question_unknown_notice(client, auth_headers):
    assert client.post("/scholarships/missing/ask", headers=auth_headers,
                       json={"question": "서류?"}).status_code == 404


def test_no_candidates_does_not_invent_answer(client, auth_headers):
    response = client.post("/ask", headers=auth_headers, json={"question": "휴학"})
    assert response.status_code == 200
    assert response.json()["status"] == "확인 필요"
    assert response.json()["items"] == []


def test_provider_unconfigured_is_explicit_503(client, auth_headers, add_notice):
    add_notice(attachment_text="휴학 중인 학생은 신청 전 재단에 문의하세요.")
    for path in ["/ask", "/scholarships/notice-1/ask"]:
        response = client.post(path, headers=auth_headers, json={"question": "휴학"})
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "AI_UNAVAILABLE"
        assert "answer" not in response.json()


def test_failed_attachment_is_not_evidence(client, auth_headers, add_notice, scholarship_db):
    import sqlite3
    from contextlib import closing
    add_notice(fields={}, attachment_text="휴학 가능")
    with closing(sqlite3.connect(scholarship_db)) as db:
        db.execute("UPDATE attachments SET status='error'")
        db.commit()
    response = client.post("/scholarships/notice-1/ask", headers=auth_headers,
                           json={"question": "휴학"})
    assert response.status_code == 200
    assert response.json()["status"] == "확인 필요"
    assert response.json()["verified"] is False
