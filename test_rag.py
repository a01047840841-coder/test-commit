"""RAG pieces without network or models: chunking, keywords, stored chunks, fusion, embedding cache, gateway."""
import json
import sqlite3
from contextlib import closing

import pytest

ITEM = dict(code="n1", title="행복나눔 장학생", org="광주남구장학회", org_type="지자체(출자출연기관)",
            product_type="장학금", deadline="2026-12-01")


# ---------- chunking ----------

def test_overview_and_grouped_fields():
    from chunking import build_chunks
    fields = {"지원금액": "○ 1인당 100만원", "신청기간": "○ 2026-11-01~2026-12-01", "성적기준": "○ 평점 3.0 이상",
              "소득기준": "해당없음", "선발인원": "○ 12명"}
    chunks = build_chunks(ITEM, fields, [])
    assert [c["source"] for c in chunks] == ["개요", "상세:자격요건", "상세:신청 안내"]
    assert "장학금명: 행복나눔 장학생" in chunks[0]["text"] and "지원금액: ○ 1인당 100만원" in chunks[0]["text"]
    assert "성적기준: ○ 평점 3.0 이상" in chunks[1]["text"] and "소득기준: 해당없음" in chunks[1]["text"]
    assert chunks[2]["text"].startswith("지원금액:")
    assert chunks[1]["context"] == "행복나눔 장학생 (광주남구장학회) > 자격요건"


def test_pdf_line_without_breaks_is_split_at_inline_markers():
    from chunking import TARGET, build_chunks
    line = " ".join(f"{n}. 항목{n} 안내 : " + "세부 내용이 이어집니다 " * 30 + "가. 하위 항목 나. 다른 하위 항목" for n in range(1, 6))
    chunks = [c for c in build_chunks(ITEM, {}, [("첨부:a", line)]) if c["source"] == "첨부:a"]
    assert len(chunks) >= 3
    assert all(len(c["text"]) <= TARGET + 600 for c in chunks)
    joined = "\n".join(c["text"] for c in chunks)
    assert all(f"{n}. 항목{n} 안내" in joined for n in range(1, 6)), "no text is dropped while splitting"


def test_only_short_numbered_lines_start_sections():
    from chunking import build_chunks
    text = "\n".join(["1. 신청 자격", "재학생 " * 70, "2. 제출 서류",
                      "1. 주민등록등본 1부 또는 가족관계를 증명할 수 있는 서류 1부(정보시스템으로 확인 가능하면 생략)",
                      "2. 재학증명서 1부 또는 휴학 사유를 확인할 수 있는 서류 1부(해당자에 한함)", "제출 서류 안내 " * 20])
    headings = {c["heading"] for c in build_chunks(ITEM, {}, [("첨부:a", text)]) if c["source"] == "첨부:a"}
    assert headings == {"1. 신청 자격", "2. 제출 서류"}, "long numbered list items are not headings"


def test_table_cells_are_packed_without_losing_text():
    from chunking import build_chunks
    cells = [f"칸{n}" for n in range(400)]
    chunks = [c for c in build_chunks(ITEM, {}, [("첨부:a", "\n".join(cells))]) if c["source"] == "첨부:a"]
    assert 1 < len(chunks) < 60
    joined = "\n".join(c["text"] for c in chunks)
    assert all(cell in joined for cell in cells)


def test_chunks_are_deterministic_and_text_stays_verbatim():
    from chunking import build_chunks, embedding_input
    first = build_chunks(ITEM, {"성적기준": "평점 3.0"}, [("첨부:a", "1. 신청 자격\n재학생")])
    again = build_chunks(ITEM, {"성적기준": "평점 3.0"}, [("첨부:a", "1. 신청 자격\n재학생")])
    assert [c["input_hash"] for c in first] == [c["input_hash"] for c in again]
    attachment = next(c for c in first if c["source"] == "첨부:a")
    assert attachment["text"] == "1. 신청 자격\n재학생", "the context prefix must not leak into the quotable text"
    assert embedding_input(attachment).startswith("행복나눔 장학생 (광주남구장학회) > 1. 신청 자격\n")


# ---------- keywords ----------


@pytest.mark.parametrize("value", ["해당없음", "제한없음", "○ 성적 제한 없음"])
def test_explicit_no_grade_limit_survives_crawler_chunking(value):
    from chunking import build_chunks
    chunks = build_chunks(ITEM, {"성적기준": value, "소득기준": ""}, [])
    eligibility = [c for c in chunks if c["source"] == "상세:자격요건"]
    assert len(eligibility) == 1
    assert f"성적기준: {value}" in eligibility[0]["text"]
    assert "소득기준" not in eligibility[0]["text"]

def test_condition_keywords_are_typed_for_sql():
    from keywords import condition_keywords
    fields = {"학년구분": "대학3학기; 대학4학기", "소득기준": "○ 학자금 지원 8구간 이하",
              "성적기준": "○ 평균평점 3.0 이상(4.5 만점)", "지역거주구분": "○ 학생 또는 보호자가 진주시에 주소를 두고 있는 자",
              "특정자격": "○ 만 30세 미만", "지원금액": "○ 1인당 100만원, 우수자 200만원", "선발인원": "○ 12명",
              "추천필요여부": "해당없음"}
    tags = [dict(group="가구", tag="다자녀", kind="자격", source="장학금명", evidence="다자녀")]
    rows = {(r["kind"], r["value"]): r["num"] for r in condition_keywords(fields, "진주시청", "지자체(출자출연기관)", tags)}
    assert ("학년", "대학3학기") in rows and ("학년", "대학4학기") in rows
    assert rows[("소득구간상한", "8구간")] == 8
    assert rows[("성적하한", "3.0/4.5")] == 3.0
    assert ("지역", "경남 진주시") in rows and ("보호자거주인정", "예") in rows
    assert rows[("나이상한", "만 29세")] == 29
    assert rows[("지원금액", "2,000,000원")] == 2_000_000
    assert rows[("선발인원", "12명")] == 12
    assert ("추천", "불필요") in rows and ("태그:자격", "다자녀") in rows
    assert ("대학구분", "제한없음") in rows


def test_noun_keywords_prefer_distinctive_words():
    pytest.importorskip("kiwipiepy")
    from keywords import noun_keywords
    words = noun_keywords({
        "a": [(3, "간호학과 간호사 장학금"), (1, "간호대학 재학생 지원")],
        "b": [(3, "다자녀 가정 장학금"), (1, "다자녀 가구 지원")],
        "c": [(3, "체육 특기자 장학금"), (1, "대회 입상 실적")],
    })
    assert "간호" in {w for w, _ in words["a"]} or "간호학과" in {w for w, _ in words["a"]}
    assert "다자녀" in {w for w, _ in words["b"]}
    assert all(w != "장학금" for code in words for w, _ in words[code])


def make_dataset(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE items (code TEXT PRIMARY KEY, org TEXT, title TEXT, org_type TEXT, product_type TEXT,
                contact TEXT, deadline TEXT, fields TEXT, attachment_keys TEXT, first_seen TEXT, last_seen TEXT);
            CREATE TABLE attachments (key TEXT PRIMARY KEY, filename TEXT, ext TEXT, sha256 TEXT, path TEXT,
                status TEXT, text TEXT, fetched_at TEXT);
            CREATE TABLE item_tags (code TEXT, tag_group TEXT, tag TEXT, kind TEXT, source TEXT, evidence TEXT);
            CREATE TABLE chunks (code TEXT, seq INTEGER, source TEXT, heading TEXT, context TEXT, text TEXT,
                input_hash TEXT, chunk_version TEXT, PRIMARY KEY (code, seq));
        """)
        for code, deadline in (("open", "2099-01-01"), ("closed", "2000-01-01")):
            db.execute("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (code, "기관", f"{code} 장학금", "기타", "장학금", "", deadline,
                        json.dumps({"성적기준": "평점 3.0 이상"}, ensure_ascii=False), json.dumps([f"{code}-a"]), "", ""))
            db.execute("INSERT INTO attachments VALUES (?,?,?,?,?,?,?,?)",
                       (f"{code}-a", "a.txt", "txt", "", "", "ok", "1. 신청 자격\n간호학과 재학생", ""))
        db.commit()


def test_rebuild_writes_keywords(tmp_path):
    import keywords
    path = tmp_path / "data.db"
    make_dataset(path)
    with closing(sqlite3.connect(path)) as db:
        assert keywords.rebuild(db) == 2
        kinds = {row[0] for row in db.execute("SELECT DISTINCT kind FROM item_keywords")}
    assert {"학년", "소득", "성적하한", "지역"} <= kinds


# ---------- retrieval ----------

def store_chunks(path, rows):
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM chunks")
        db.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?)", rows)
        db.commit()


def test_stored_chunks_are_read_with_their_context(tmp_path):
    from api.retrieval import dataset_chunks
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "개요", "개요", "open 장학금 > 개요", "장학금명: open 장학금", "h", "v1")])
    chunks = dataset_chunks(path)
    assert len(chunks) == 1 and chunks[0].context == "open 장학금 > 개요"


def test_old_stored_chunks_recover_omitted_absence_from_original_field(tmp_path):
    from api.retrieval import dataset_chunks, search
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "개요", "개요", "open 장학금 > 개요", "장학금명: open 장학금", "h", "v1")])
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE items SET fields=? WHERE code='open'", (json.dumps({"성적기준": "해당없음"}),))
        db.commit()
    chunks = dataset_chunks(path)
    result = search("성적 기준", chunks, allowed_codes={"open"})
    assert result and result[0].text == "해당없음"
    assert result[0].source == "상세:성적기준"
    assert next(c for c in chunks if c.seq == 0 and c.code == "open").text == "장학금명: open 장학금"
    assert len({(c.code, c.seq) for c in chunks}) == len(chunks)


def test_hybrid_retrieval_fuses_bm25_and_dense(tmp_path, monkeypatch):
    from api import retrieval
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "첨부:a", "1.", "", "간호학과 재학생 지원", "h0", "v1"),
                        ("open", 1, "첨부:a", "2.", "", "다자녀 가정 우대", "h1", "v1"),
                        ("closed", 0, "첨부:a", "1.", "", "간호학과", "h2", "v1")])
    assert retrieval.retrieve("간호학과", path, allowed_codes={"open"})[1] == "bm25"
    monkeypatch.setattr(retrieval, "dense_search", lambda *a, **k: [("open", 1), ("open", 0)])
    chunks, mode = retrieval.retrieve("간호학과", path, allowed_codes={"open"}, per_notice=5)
    assert mode == "hybrid"
    assert [c.seq for c in chunks] == [0, 1], "a chunk ranked by both retrievers comes first"
    assert {c.code for c in chunks} == {"open"}


def test_dense_search_ranks_by_cosine(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    from api import retrieval
    path = tmp_path / "data.db"
    make_dataset(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE chunk_vectors (code TEXT, seq INTEGER, model TEXT, dim INTEGER, input_hash TEXT, vector BLOB)")
        for seq, vector in enumerate(([1, 0], [0, 1], [0.6, 0.8])):
            db.execute("INSERT INTO chunk_vectors VALUES ('open', ?, 'fake', 2, 'h', ?)",
                       (seq, np.asarray(vector, dtype=np.float16).tobytes()))
        db.commit()

    class FakeModel:
        def encode(self, texts, **kwargs):
            return np.asarray([[0.0, 1.0]], dtype=np.float32)

    monkeypatch.setenv("RAG_EMBED_MODEL", "fake")
    monkeypatch.setattr(retrieval, "_query_model", lambda name: FakeModel())
    assert retrieval.dense_search("질문", path, allowed_codes={"open"}) == [("open", 1), ("open", 2), ("open", 0)]


# ---------- embedding cache ----------

def test_embedding_reuses_unchanged_chunks_and_drops_closed_notices(tmp_path):
    np = pytest.importorskip("numpy")
    import rag_embed
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "개요", "개요", "c", "a", "h0", "v1"), ("open", 1, "첨부:a", "1.", "c", "b", "h1", "v1"),
                        ("closed", 0, "개요", "개요", "c", "x", "h2", "v1")])
    calls = []

    class FakeModel:
        def encode(self, texts, **kwargs):
            calls.append(len(texts))
            return np.ones((len(texts), 4), dtype=np.float32) / 2

    with closing(sqlite3.connect(path)) as db:
        assert rag_embed.embed(db, "fake", model=FakeModel()) == (2, 0, 0)
        db.execute("INSERT INTO chunk_vectors VALUES ('closed', 0, 'fake', 4, 'h2', ?)", (b"\0" * 8,))
        db.execute("UPDATE chunks SET input_hash = 'changed' WHERE code = 'open' AND seq = 1")
        db.commit()
        assert rag_embed.embed(db, "fake", model=FakeModel()) == (1, 1, 1)
        stored = db.execute("SELECT dim, length(vector) FROM chunk_vectors WHERE code = 'open'").fetchall()
    assert calls == [2, 1]
    assert stored == [(4, 8), (4, 8)], "float16 vectors"


# ---------- gateway ----------

class FakeResponse:
    def __init__(self, status, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        return self._payload


def configure(monkeypatch, **extra):
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "test-key")
    monkeypatch.setenv("AI_GATEWAY_BASE_URL", "https://gateway.example.test/v1")
    monkeypatch.setenv("AI_MODEL_ANSWER", "provider/test-model")
    for key, value in extra.items():
        monkeypatch.setenv(key, value)


def test_gateway_needs_key_url_and_model(monkeypatch):
    from api import llm
    for key in ("AI_GATEWAY_API_KEY", "AI_GATEWAY_BASE_URL", "AI_MODEL_ANSWER"):
        monkeypatch.delenv(key, raising=False)
    assert llm.gateway() is None
    configure(monkeypatch)
    assert llm.gateway().model == "provider/test-model"
    monkeypatch.setenv("AI_GATEWAY_BASE_URL", "http://insecure.example.test")
    with pytest.raises(ValueError):
        llm.gateway()


def test_chat_json_parses_fenced_json_and_retries_without_json_mode(monkeypatch):
    from api import llm
    configure(monkeypatch)
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(dict(json))
        if "response_format" in json:
            return FakeResponse(400, text="response_format is not supported")
        content = '```json\n{"status": "답변", "answer": "네"}\n```'
        return FakeResponse(200, {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 9}})

    monkeypatch.setattr(llm.requests, "post", fake_post)
    data, usage = llm.chat_json(llm.gateway(), [{"role": "user", "content": "질문"}])
    assert data == {"status": "답변", "answer": "네"} and usage == {"prompt_tokens": 9}
    assert "response_format" in sent[0] and "response_format" not in sent[1]
    assert sent[0]["model"] == "provider/test-model"


@pytest.mark.parametrize("failure, status", [("timeout", 504), (401, 503), (500, 503)])
def test_gateway_failures_map_to_api_errors(monkeypatch, failure, status):
    from fastapi import HTTPException
    from api import llm
    configure(monkeypatch)

    def fake_post(*args, **kwargs):
        if failure == "timeout":
            raise llm.requests.Timeout()
        return FakeResponse(failure, {}, "error")

    monkeypatch.setattr(llm.requests, "post", fake_post)
    with pytest.raises(HTTPException) as error:
        llm.chat_json(llm.gateway(), [])
    assert error.value.status_code == status
    assert "test-key" not in str(error.value.detail)


# ---------- gateway embeddings ----------

def fake_embeddings(monkeypatch, replies=(), vector=None):
    """Replace the gateway's /embeddings. replies: status codes or 'timeout' for the next requests (then 200).
    A 4096-dimension answer starts with the input's position, and comes back shuffled, to check the order."""
    from api import embedding
    sent, replies = [], list(replies)

    def post(url, json=None, headers=None, timeout=None):
        sent.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        status = replies.pop(0) if replies else 200
        if status == "timeout":
            raise embedding.requests.Timeout()
        if status != 200:
            return FakeResponse(status, {}, "error")
        data = [{"index": i, "embedding": vector or [float(i + 1)] + [1.0] * 4095} for i in range(len(json["input"]))]
        return FakeResponse(200, {"data": data[::-1], "usage": {"prompt_tokens": 3}})

    monkeypatch.setattr(embedding.requests, "post", post)
    monkeypatch.setattr(embedding.time, "sleep", lambda seconds: None)
    return sent


def test_embedding_model_defaults_to_the_gateway_and_can_be_turned_off(monkeypatch):
    from api import embedding
    monkeypatch.delenv("RAG_EMBED_MODEL")
    assert embedding.model_name() == "gateway:alibaba/qwen3-embedding-8b"
    monkeypatch.setenv("RAG_EMBED_MODEL", "off")
    assert embedding.model_name() == ""
    monkeypatch.setenv("RAG_EMBED_MODEL", "nlpai-lab/KURE-v1")
    assert embedding.model_name() == "nlpai-lab/KURE-v1" and not embedding.is_gateway(embedding.model_name())


def test_gateway_embeddings_need_only_the_key_and_an_https_url(monkeypatch):
    from api import embedding
    for key in ("AI_GATEWAY_API_KEY", "AI_GATEWAY_BASE_URL"):
        monkeypatch.setenv(key, "")
    assert embedding.gateway_model(embedding.DEFAULT_MODEL) is None
    configure(monkeypatch, AI_MODEL_ANSWER="")
    assert embedding.gateway_model(embedding.DEFAULT_MODEL).model == "alibaba/qwen3-embedding-8b"
    monkeypatch.setenv("AI_GATEWAY_BASE_URL", "http://insecure.example.test")
    with pytest.raises(ValueError):
        embedding.gateway_model(embedding.DEFAULT_MODEL)


def test_gateway_documents_are_batched_cut_to_1024_dimensions_and_normalized(monkeypatch):
    np = pytest.importorskip("numpy")
    from api import embedding
    configure(monkeypatch)
    sent = fake_embeddings(monkeypatch)
    vectors = embedding.gateway_model(embedding.DEFAULT_MODEL).encode([f"조각 {n}" for n in range(70)], batch_size=16)
    assert [len(request["json"]["input"]) for request in sent] == [32, 32, 6]
    assert sent[0]["url"] == "https://gateway.example.test/v1/embeddings"
    assert sent[0]["json"]["model"] == "alibaba/qwen3-embedding-8b"
    assert sent[0]["json"]["input"][0] == "조각 0", "documents get no query instruction"
    assert sent[0]["headers"]["Authorization"] == "Bearer test-key"
    assert vectors.shape == (70, 1024)
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1)
    assert vectors[0, 0] < vectors[1, 0], "answers are put back in input order"


def test_gateway_question_gets_the_qwen_instruction_and_a_single_short_attempt(monkeypatch):
    from api import embedding
    configure(monkeypatch, RAG_EMBED_TIMEOUT_SECONDS="2.5")
    sent = fake_embeddings(monkeypatch, replies=[200, 503])
    model = embedding.gateway_model(embedding.DEFAULT_MODEL)
    assert model.encode_query("휴학생도 되나요?").shape == (1024,)
    assert sent[0]["json"]["input"] == [
        "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:휴학생도 되나요?"]
    assert sent[0]["timeout"] == 2.5
    with pytest.raises(embedding.GatewayError) as error:
        model.encode_query("다시")
    assert len(sent) == 2, "a question is not retried"
    assert "503" in str(error.value) and "test-key" not in str(error.value)


def test_gateway_documents_retry_busy_or_slow_answers_but_not_a_bad_key(monkeypatch):
    from api import embedding
    configure(monkeypatch)
    model = embedding.gateway_model(embedding.DEFAULT_MODEL)
    sent = fake_embeddings(monkeypatch, replies=[429, "timeout", 200])
    assert model.encode(["가", "나"]).shape == (2, 1024) and len(sent) == 3
    sent = fake_embeddings(monkeypatch, replies=[401])
    with pytest.raises(embedding.GatewayError) as error:
        model.encode(["가"])
    assert len(sent) == 1 and "401" in str(error.value) and "test-key" not in str(error.value)


def test_retrieval_embeds_the_question_through_the_gateway_and_falls_back_to_bm25(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    from api import embedding, retrieval
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "첨부:a", "1.", "", "간호학과 재학생 지원", "h0", "v1"),
                        ("open", 1, "첨부:a", "2.", "", "다자녀 가정 우대", "h1", "v1")])
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE chunk_vectors (code TEXT, seq INTEGER, model TEXT, dim INTEGER, input_hash TEXT, vector BLOB)")
        for seq in (0, 1):
            vector = np.zeros(1024, dtype=np.float16)
            vector[seq] = 1
            db.execute("INSERT INTO chunk_vectors VALUES ('open', ?, ?, 1024, 'h', ?)",
                       (seq, embedding.DEFAULT_MODEL, vector.tobytes()))
        db.commit()
    configure(monkeypatch)
    monkeypatch.setenv("RAG_EMBED_MODEL", embedding.DEFAULT_MODEL)
    fake_embeddings(monkeypatch, vector=[0.0, 1.0] + [0.0] * 4094)  # the question points at chunk 1
    assert retrieval.dense_search("다자녀", path, allowed_codes={"open"}) == [("open", 1), ("open", 0)]
    chunks, mode = retrieval.retrieve("간호학과", path, allowed_codes={"open"}, per_notice=5)
    assert mode == "hybrid" and [c.seq for c in chunks] == [0, 1]
    fake_embeddings(monkeypatch, replies=["timeout"])
    chunks, mode = retrieval.retrieve("간호학과", path, allowed_codes={"open"}, per_notice=5)
    assert mode == "bm25" and [c.seq for c in chunks] == [0], "a slow gateway means BM25, not an error"


def test_rag_embed_stores_gateway_vectors_as_1024_dimension_float16(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    import rag_embed
    from api import embedding
    configure(monkeypatch)
    sent = fake_embeddings(monkeypatch)
    path = tmp_path / "data.db"
    make_dataset(path)
    store_chunks(path, [("open", 0, "개요", "개요", "c", "a", "h0", "v1"), ("open", 1, "첨부:a", "1.", "c", "b", "h1", "v1")])
    with closing(sqlite3.connect(path)) as db:
        assert rag_embed.embed(db, embedding.DEFAULT_MODEL) == (2, 0, 0)
        assert rag_embed.embed(db, embedding.DEFAULT_MODEL) == (0, 2, 0)
        stored = db.execute("SELECT model, dim, length(vector) FROM chunk_vectors").fetchall()
    assert len(sent) == 1, "unchanged chunks are not sent again"
    assert stored == [(embedding.DEFAULT_MODEL, 1024, 2048)] * 2


def test_rag_embed_says_which_gateway_settings_are_missing(monkeypatch):
    import rag_embed
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "")
    with pytest.raises(RuntimeError, match="AI_GATEWAY_API_KEY"):
        rag_embed.load_model("gateway:alibaba/qwen3-embedding-8b")


# ---------- question API with the model replaced ----------

QUOTE = "휴학 중인 학생은 신청 전 재단에 문의하세요."


@pytest.fixture
def answering(monkeypatch):
    from api import llm
    configure(monkeypatch)
    replies = []

    def fake_chat(cfg, messages):
        reply = replies.pop(0) if replies else {}
        return reply, {"prompt_tokens": 120, "completion_tokens": 30}

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    return replies


def usage_rows():
    from sqlalchemy import select
    from api import database, llm
    with database.engine.connect() as connection:
        return connection.execute(select(llm.ai_usage.c.operation, llm.ai_usage.c.status, llm.ai_usage.c.input_tokens)).all()


def test_answer_with_a_real_quote_is_verified(client, auth_headers, add_notice, answering):
    add_notice(attachment_text=QUOTE)
    answering.append({"status": "답변", "answer": "휴학생은 재단에 먼저 문의해야 해요.", "evidence": [{"id": 1, "quote": QUOTE}]})
    result = client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "휴학"}).json()
    assert result["status"] == "답변" and result["verified"] is True
    assert result["evidence"][0]["quote"] == QUOTE and result["evidence"][0]["source"].startswith("첨부:")
    assert usage_rows() == [("ask_notice", "ok", 120)]


def test_invented_quote_is_not_trusted(client, auth_headers, add_notice, answering):
    add_notice(attachment_text=QUOTE)
    answering.append({"status": "답변", "answer": "휴학생도 바로 받을 수 있어요.",
                      "evidence": [{"id": 1, "quote": "휴학생도 지원할 수 있다"}]})
    result = client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "휴학"}).json()
    assert result["status"] == "확인 필요" and result["verified"] is False


def test_multi_question_keeps_only_retrieved_candidates(client, auth_headers, add_notice, answering):
    add_notice(attachment_text=QUOTE)
    answering.append({"status": "답변", "answer": "1건이 관련 있어요.", "items": [
        {"code": "notice-1", "reason": "휴학 안내가 있어요", "evidence": [{"id": 1, "quote": QUOTE}]},
        {"code": "made-up", "reason": "없는 공고", "evidence": [{"id": 1, "quote": QUOTE}]}]})
    result = client.post("/ask", headers=auth_headers, json={"question": "휴학"}).json()
    assert result["status"] == "답변"
    assert [item["code"] for item in result["items"]] == ["notice-1"]
    assert result["items"][0]["verified"] is True


def test_daily_limit_per_member(client, auth_headers, add_notice, answering, monkeypatch):
    monkeypatch.setenv("AI_DAILY_LIMIT_PER_USER", "1")
    add_notice(attachment_text=QUOTE)
    answering.extend([{"status": "확인 필요", "answer": "", "evidence": []}] * 2)
    assert client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "휴학"}).status_code == 200
    second = client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "휴학"})
    assert second.status_code == 429 and second.json()["detail"]["code"] == "AI_LIMIT"


def test_gateway_error_is_recorded(client, auth_headers, add_notice, monkeypatch):
    from fastapi import HTTPException
    from api import llm
    configure(monkeypatch)
    add_notice(attachment_text=QUOTE)

    def failing(cfg, messages):
        raise HTTPException(503, {"code": "AI_UNAVAILABLE", "message": "x", "retryable": True})

    monkeypatch.setattr(llm, "chat_json", failing)
    assert client.post("/scholarships/notice-1/ask", headers=auth_headers, json={"question": "휴학"}).status_code == 503
    assert usage_rows() == [("ask_notice", "error", None)]


def test_multi_question_prefers_notices_whose_region_matches(client, auth_headers, add_notice, monkeypatch):
    from api import llm
    configure(monkeypatch)
    add_notice(code="far", attachment_text="다자녀 가정 장학금 안내", fields={
        "지역거주구분": "○ 학생 또는 보호자가 진주시에 1년 이상 주소를 두고 있는 자"})
    add_notice(code="near", attachment_text="다자녀 가정 장학금 안내")
    current = client.get("/me/profile", headers=auth_headers).json()
    client.put("/me/profile", headers=auth_headers, json={**current, "grade": "2", "income": "5", "sido": "부산"})
    seen = []

    def fake_chat(cfg, messages):
        seen.append(messages[-1]["content"])
        return {"status": "확인 필요", "answer": "", "items": []}, {}

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    assert client.post("/ask", headers=auth_headers, json={"question": "다자녀 장학금"}).status_code == 200
    assert "상품코드 near | 판정 " in seen[0], "each excerpt carries the member's verdict for that notice"
    assert seen[0].index("상품코드 near") < seen[0].index("상품코드 far"), "another region's notice comes after local ones"
    far_header = seen[0][seen[0].index("상품코드 far"):].splitlines()[0]
    assert "지역" in far_header, "the model is told why the other region's notice needs checking"
