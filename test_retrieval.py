def test_bigrams_preserve_two_character_korean_queries():
    from api.retrieval import tokenize
    assert "휴학" in tokenize("휴학 중에도 신청 가능한가요?")
    assert "gpa" in tokenize("GPA 3.5")


def test_evidence_is_scoped_to_the_declared_source():
    from api.retrieval import verify_evidence
    sources = {"상세:성적기준": "평점 3.5 이상", "첨부:a": "재학 중인 학생"}
    assert verify_evidence("평점  3.5\n이상", "상세:성적기준", sources)
    assert not verify_evidence("평점 3.5 이상", "첨부:a", sources)
    assert not verify_evidence("평점 4.0 이상", "상세:성적기준", sources)
    assert not verify_evidence("", "첨부:a", sources)


def test_retrieval_limits_each_notice_and_only_returns_candidates():
    from api.retrieval import Chunk, search
    chunks = [Chunk(code, n, "상세:자격", "자격", f"휴학 신청 조건 {n}")
              for code in ["a", "b", "c"] for n in range(5)]
    result = search("휴학", chunks, allowed_codes={"a", "b"}, limit=12, per_notice=3)
    assert len(result) == 6
    assert {chunk.code for chunk in result} == {"a", "b"}
    assert sum(chunk.code == "a" for chunk in result) == 3
    assert search("완전히다른단어", chunks, allowed_codes={"a"}) == []


def test_chunks_keep_source_and_all_text():
    from api.retrieval import build_chunks
    text = "성적 기준 | 3.5 이상\n" + "휴학 관련 안내입니다. " * 100
    chunks = build_chunks("a", {"성적기준": "3.5 이상"}, [("첨부:key", text)])
    assert chunks[0].source == "상세:성적기준"
    attachment_chunks = [c for c in chunks if c.source == "첨부:key"]
    assert all(len(c.text) <= 800 for c in attachment_chunks)
    assert "성적 기준 | 3.5 이상" in attachment_chunks[0].text
    assert "".join(c.text for c in attachment_chunks).replace("\n", "") == text.strip().replace("\n", "")


def test_field_name_makes_short_grade_evidence_searchable_without_changing_quote():
    from api.retrieval import build_chunks, search, verify_evidence
    chunks = build_chunks("a", {"성적기준": "해당없음", "소득기준": "해당없음"}, [])
    result = search("성적 기준", chunks, allowed_codes={"a"})
    assert result and result[0].heading == "성적기준"
    assert result[0].text == "해당없음"
    assert verify_evidence(result[0].text, result[0].source, {"상세:성적기준": "해당없음"})
