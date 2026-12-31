"""Unit tests for Stage 2: CommentFilter, QAEngine Tier 1 + CSV log, ShopeeOpenAPIClient HMAC."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import sys
from pathlib import Path

BRAIN_DIR = Path(__file__).resolve().parent.parent
if str(BRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(BRAIN_DIR))

from qa_engine import CommentFilter, QAEngine, normalize_vi, normalize_vi_search  # noqa: E402
from shopee_reader import ShopeeOpenAPIClient  # noqa: E402

DATA_DIR = BRAIN_DIR.parent / "data"


def test_normalize_vi():
    assert normalize_vi("Mã A12 giá bao nhiêu???") == "ma a12 gia bao nhieu"
    assert normalize_vi("Đổi trả") == "doi tra"


def test_comment_filter_rules():
    cf = CommentFilter(dedupe_window_sec=30.0, max_age_sec=45.0)
    assert cf.check("😂😂😂", now=100)[0] is False
    assert cf.check("xem thêm tại https://spam.example", now=100)[0] is False
    assert cf.check("Mã A12 giá sao?", now=100) == (True, "ok")
    assert cf.check("ma a12 gia sao", now=110) == (False, "duplicate_within_window")
    assert cf.check("Mã A12 giá sao?", now=135) == (True, "ok")
    assert cf.is_stale(100, now=146) is True
    assert cf.is_stale(100, now=120) is False


def test_qa_engine_tier1_and_unanswered_csv(tmp_path: Path):
    csv_path = tmp_path / "unanswered.csv"
    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=csv_path, llm_provider="none", llm_api_key="")

    r1 = asyncio.run(engine.answer("Lan", "Sách Outliers giá bao nhiêu vậy shop?"))
    assert r1.layer == "rule_catalog"
    assert r1.matched_id == "S01"
    assert "112 nghìn" in r1.answer

    r2 = asyncio.run(engine.answer("Hùng", "co freeship ko shop"))
    assert r2.layer == "rule_faq"
    assert r2.matched_id == "freeship"

    r3 = asyncio.run(engine.answer("Mai", "Shop có bán máy giặt không?"))
    assert r3.layer == "fallback"
    assert csv_path.exists()
    rows = engine.read_unanswered()
    assert len(rows) == 1
    assert rows[0]["question"] == "Shop có bán máy giặt không?"
    assert rows[0]["user"] == "Mai"
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")


def test_shopee_openapi_hmac_and_dedupe():
    client = ShopeeOpenAPIClient("12345", "secret_key", "tok_abc", "sess_99")
    params = client.build_signed_params(timestamp=1700000000)
    expected_base = f"12345{client.COMMENT_PATH}1700000000tok_abcsess_99"
    expected_sign = hmac.new(b"secret_key", expected_base.encode("utf-8"), hashlib.sha256).hexdigest()
    assert params["sign"] == expected_sign
    assert params["partner_id"] == 12345

    payload = {
        "response": {
            "list": [
                {"comment_id": "c1", "user_name": "Lan", "comment_content": "giá sao", "comment_time": 100},
                {"comment_id": "c2", "user_name": "Nam", "comment_content": "freeship?", "comment_time": 101},
            ]
        }
    }
    first = client.extract_new_comments(payload)
    second = client.extract_new_comments(payload)
    assert len(first) == 2
    assert len(second) == 0


def test_crud_and_teach_persistence(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    csv_path = tmp_path / "unanswered.csv"
    engine = QAEngine(data_dir=data_dir, unanswered_csv=csv_path, llm_provider="none", llm_api_key="")

    # Unknown question logged to CSV
    r0 = asyncio.run(engine.answer("An", "Có tặng kèm băng keo không?"))
    assert r0.layer == "fallback"
    assert len(engine.read_unanswered()) == 1

    # Teach FAQ + remove unanswered
    saved = engine.upsert_faq(None, ["tặng kèm", "quà tặng"], "Dạ đơn 3 cuộn tặng kèm 1 băng keo nhỏ ạ!")
    removed = engine.remove_unanswered("Có tặng kèm băng keo không?")
    assert removed == 1
    assert engine.read_unanswered() == []

    # Immediately matched at Tier 1 without restart
    r1 = asyncio.run(engine.answer("Bình", "shop co tang kem qua khong"))
    assert r1.layer == "rule_faq"
    assert r1.matched_id == saved["id"]
    assert "băng keo nhỏ" in r1.answer

    # Delete FAQ
    assert engine.delete_faq(saved["id"]) is True
    assert engine.delete_faq(saved["id"]) is False

    # Catalog CRUD
    cat = engine.upsert_catalog(
        {"code": "d05", "name": "Túi zip khóa kéo", "price": 50000, "promo_price": 39000, "unit": "xấp 50 túi", "aliases": "tui zip"}
    )
    assert cat["code"] == "D05"
    r2 = asyncio.run(engine.answer("Chi", "mã D05 giá sao"))
    assert r2.layer == "rule_catalog"
    assert "39 nghìn" in r2.answer
    assert engine.delete_catalog("D05") is True
    assert engine.delete_catalog("D05") is False


def test_adaptive_retrieval_modes(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")

    # <= 120 products -> full_prefix_cache
    for i in range(1, 6):
        engine.catalog.append({"code": f"P{i:02d}", "name": f"Sản phẩm {i}", "price": 50000, "promo_price": 45000, "aliases": [], "highlight": ""})
    assert engine.retrieval_mode() == "full_prefix_cache"
    assert len(engine.retrieve_products("câu bất kỳ")) == 5

    # > 120 products -> top_k_retrieval, target at index #125 must appear in Top 8
    engine.catalog = [
        {"code": f"SP{i:03d}", "name": f"Túi đóng hàng mẫu {i}", "price": 50000, "promo_price": 45000, "aliases": [], "highlight": "chống nước"}
        for i in range(1, 131)
    ]
    engine.catalog[124]["name"] = "Bình giữ nhiệt Titanium cao cấp"
    engine.catalog[124]["aliases"] = ["binh titanium"]
    assert engine.retrieval_mode() == "top_k_retrieval"
    top = engine.retrieve_products("cho hỏi bình titanium giá sao", top_k=8)
    assert 1 <= len(top) <= 8
    assert top[0]["code"] == "SP125"


def test_price_guardrail(tmp_path: Path):
    csv_path = tmp_path / "un.csv"
    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=csv_path, llm_provider="none", llm_api_key="")

    # Hallucinated 99k for S04 (Đọc Vị Người Lạ: bìa 229k, live 162k, sau voucher 142k) -> blocked & replaced
    safe_txt, guarded = engine.verify_price_guardrail("Dạ mã S04 hôm nay sale sốc chỉ 99k thôi nha!", "S04")
    assert guarded is True
    assert "142 nghìn" in safe_txt

    # Correct 162k -> 142k after 20k voucher + FAQ 150k threshold -> kept untouched
    ok_msg = "Dạ mã S04 giá live 162k, đơn từ 150 nghìn áp voucher 20k còn 142k nha chị!"
    safe_ok, guarded_ok = engine.verify_price_guardrail(ok_msg, "S04")
    assert guarded_ok is False
    assert safe_ok == ok_msg

    # Rounded spoken prices (111k / 112k for S14 Deep Work 111.300đ) -> accepted within ±1000 VND
    dw_msg_111 = "Cuốn Deep Work hôm nay trên live chỉ 111k thôi nha!"
    assert engine.verify_price_guardrail(dw_msg_111, "S14") == (dw_msg_111, False)
    dw_msg_112 = "Cuốn Deep Work trên live tầm 112 nghìn một cuốn ạ!"
    assert engine.verify_price_guardrail(dw_msg_112, "S14") == (dw_msg_112, False)

    # Playful non-SKU chitchat banter mentioning a casual amount -> never overwritten
    banter = "Máy giặt shop không có, nhưng 100k hơn xíu là có ngay sách hay chữa lành tâm trí nè!"
    assert engine.verify_price_guardrail(banter, None, action="chitchat") == (banter, False)


def test_vi_i_y_search_and_needs_review_preserves_speech(tmp_path: Path, monkeypatch):
    assert normalize_vi_search("phi lí trí") == normalize_vi_search("Phi Lý Trí")
    csv_path = tmp_path / "un.csv"
    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=csv_path, llm_provider="none", llm_api_key="")
    r_local = asyncio.run(engine.answer("Lan", "Cuốn phi lí trí như nào nhỉ"))
    assert r_local.layer == "rule_catalog"
    assert r_local.matched_id == "S16"
    assert "119 nghìn" in r_local.answer

    engine.update_llm_config(llm_provider="deepseek", llm_api_key="ds-test")

    async def mock_review(prov, key, model_override, system_prompt, user_content, timeout_sec):
        return {
            "action": "reply",
            "tone": "shopee_mc",
            "sku": "",
            "needs_review": True,
            "speech": "Dạ anh chị nhắn tin mã đơn giúp em để shop check liền nha!",
        }

    monkeypatch.setattr(engine, "_call_provider_json", mock_review)
    r_rev = asyncio.run(engine.answer("Minh", "Đơn #123456 của mình giao chưa?"))
    assert r_rev.layer == "llm:deepseek"
    assert "check liền nha" in r_rev.answer
    rows = engine.read_unanswered()
    assert len(rows) == 1
    assert rows[0]["reason"] == "needs_review:deepseek"


def test_llm_failover_chain_and_tones(tmp_path: Path, monkeypatch):
    csv_path = tmp_path / "un.csv"
    engine = QAEngine(
        data_dir=DATA_DIR,
        unanswered_csv=csv_path,
        llm_provider="deepseek",
        llm_api_key="ds-test",
        fallback_provider="gemini",
        fallback_api_key="gm-test",
    )

    async def mock_failover(prov, key, model_override, system_prompt, user_content, timeout_sec):
        if prov == "deepseek":
            raise TimeoutError("deepseek slow")
        return {"action": "chitchat", "tone": "genz", "sku": "", "speech": "Dạ cảm ơn chị yêu nhiều lắm ạ, chúc chị ngày vui nha!"}

    monkeypatch.setattr(engine, "_call_provider_json", mock_failover)
    r1 = asyncio.run(engine.answer("Lan", "MC xinh thế"))
    assert r1.layer == "llm:gemini"
    assert r1.tone == "genz"
    assert r1.action == "chitchat"

    async def mock_ignore(prov, key, model_override, system_prompt, user_content, timeout_sec):
        return {"action": "ignore", "tone": "shopee_mc", "sku": "", "speech": ""}

    monkeypatch.setattr(engine, "_call_provider_json", mock_ignore)
    r2 = asyncio.run(engine.answer("Nam", "aaaa"))
    assert r2.action == "ignore"
    assert r2.answer == ""

    async def mock_all_fail(prov, key, model_override, system_prompt, user_content, timeout_sec):
        raise RuntimeError("network down")

    monkeypatch.setattr(engine, "_call_provider_json", mock_all_fail)
    r3 = asyncio.run(engine.answer("Hùng", "Sách Outliers giá bao nhiêu?"))
    assert r3.layer == "rule_catalog"
    assert r3.matched_id == "S01"
    assert "112 nghìn" in r3.answer


def test_catalog_csv_and_xlsx_import(tmp_path: Path):
    import io
    import openpyxl

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")

    csv_text = (
        "Mã SP,Tên sản phẩm,Giá gốc,Giá live,Đơn vị,Tình trạng,Từ khóa,Điểm nổi bật\n"
        "M01,Túi zip bạc 15x22,50.000đ,39k,xấp 100 túi,còn hàng,\"zip bac, ma m01\",Kín mùi chống ẩm\n"
        ",Hộp carton nắp gài,80000,69.000đ,combo 20 hộp,còn hàng,hop carton,Cứng cáp 3 lớp\n"
    ).encode("utf-8-sig")
    res_csv = engine.import_catalog_bytes("products.csv", csv_text, replace=True)
    assert res_csv["imported"] == 2
    assert res_csv["total"] == 2
    assert engine.catalog[0]["promo_price"] == 39000
    assert engine.catalog[1]["code"] == "SP01"
    assert engine.catalog[1]["promo_price"] == 69000

    # XLSX import (append)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["sku", "name", "price", "promo_price", "unit"])
    ws.append(["X99", "Giấy gói hàng kraft", "45.000đ", "35k", "cuộn 50m"])
    buf = io.BytesIO()
    wb.save(buf)
    res_xlsx = engine.import_catalog_bytes("products.xlsx", buf.getvalue(), replace=False)
    assert res_xlsx["imported"] == 1
    assert res_xlsx["total"] == 3
    r = asyncio.run(engine.answer("Chi", "mã X99 giá sao"))
    assert r.layer == "rule_catalog"
    assert "35 nghìn" in r.answer


def test_llm_config_update_mask_and_env_preserve(tmp_path: Path):
    import server as brain_server

    assert brain_server._mask_key("") == ""
    assert brain_server._mask_key("short") == "****"
    assert brain_server._mask_key("sk-deepseek-1234567890") == "sk-d...7890"

    env_file = tmp_path / ".env"
    env_file.write_text("# comment kept\nBRAIN_PORT=8090\nLLM_PROVIDER=none\n", encoding="utf-8")
    brain_server._save_env_updates(
        env_file,
        {"LLM_PROVIDER": "deepseek", "LLM_API_KEY": "sk-test-999999"},
    )
    txt = env_file.read_text(encoding="utf-8")
    assert "# comment kept" in txt
    assert "BRAIN_PORT=8090" in txt
    assert "LLM_PROVIDER=deepseek" in txt
    assert "LLM_API_KEY=sk-test-999999" in txt

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    assert engine.primary_llm_enabled() is False
    engine.update_llm_config(
        llm_provider="deepseek",
        llm_api_key="sk-live-123456",
        fallback_provider="gemini",
        fallback_api_key="AIza-live-654321",
        primary_timeout_sec=4.0,
    )
    assert engine.primary_llm_enabled() is True
    assert engine.fallback_llm_enabled() is True
    assert engine.primary_timeout_sec == 4.0


def test_book_catalog_loaded_and_custom_provider_crud(tmp_path: Path):
    # Real book catalog loaded from Google Sheet (67 books stay inside full_prefix_cache <= 120)
    real_engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    assert 60 <= len(real_engine.catalog) <= real_engine.prefix_cache_threshold
    assert real_engine.retrieval_mode() == "full_prefix_cache"
    s01 = real_engine._find_product_by_sku("S01")
    s04 = real_engine._find_product_by_sku("S04")
    assert s01 is not None and s01["promo_price"] == 112000
    assert s04 is not None and s04["promo_price"] == 162000 and s04["voucher_price"] == 142000

    # Custom provider CRUD + masking + resolution
    data_dir = tmp_path / "cp_data"
    data_dir.mkdir()
    e = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un2.csv", llm_provider="none", llm_api_key="")
    saved = e.upsert_custom_provider({
        "id": "my-relay",
        "name": "Relay Trung Gian",
        "base_url": "https://relay.example.com",
        "protocol": "anthropic_messages",
        "api_key": "sk-ant-test-1234567890",
        "models": ["claude-sonnet-4-5", "claude-haiku-4-5"],
    })
    assert saved["api_key_masked"] == "sk-a...7890"
    assert "sk-ant-test-1234567890" not in str(e.list_custom_providers(masked=True))
    e.update_llm_config(llm_provider="my-relay")
    assert e.primary_llm_enabled() is True
    rt = e._resolve_provider_runtime("my-relay")
    assert rt is not None and rt["protocol"] == "anthropic_messages" and rt["model"] == "claude-sonnet-4-5"
    assert e.delete_custom_provider("my-relay") is True
    assert e.primary_llm_enabled() is False


def test_descriptive_catalog_answer_and_song_gift_endpoints(tmp_path: Path, monkeypatch):
    import io
    import wave
    from fastapi.testclient import TestClient
    import server as brain_server

    # 1. Local catalog reply includes vivid description/subtitle + exact price
    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    r_cat = asyncio.run(engine.answer("Lan", "Cho xem cuốn Outliers"))
    assert r_cat.layer == "rule_catalog"
    assert "112 nghìn" in r_cat.answer
    assert "—" in r_cat.answer and "cuốn này" in r_cat.answer

    # 2. Local sing trigger
    r_sing = asyncio.run(engine.answer("Lan", "Buồn quá hát tặng bài ủ ê đi"))
    assert r_sing.action == "sing"
    assert r_sing.layer == "rule_sing"

    # 3. Song endpoints with isolated temp SONGS_DIR & DRY_RUN
    songs_dir = tmp_path / "songs"
    songs_dir.mkdir()
    monkeypatch.setattr(brain_server, "SONGS_DIR", songs_dir)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    res_empty = client.get("/api/songs")
    assert res_empty.status_code == 200
    assert res_empty.json()["songs"] == []

    # Poem fallback mode when folder is empty
    res_poem = client.post("/api/sing", json={"song_name": "", "interrupt": False})
    assert res_poem.status_code == 200
    assert res_poem.json()["mode"] == "song_poem"

    # Reject unsupported file extension
    res_bad = client.post("/api/songs/upload", files={"file": ("virus.exe", b"nope", "application/octet-stream")})
    assert res_bad.status_code == 400

    # Upload valid tiny WAV file (0.2s silence @ 16kHz) -> song_audio mode
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 3200)
    res_up = client.post("/api/songs/upload", files={"file": ("u_e_demo.wav", buf.getvalue(), "audio/wav")})
    assert res_up.status_code == 200
    assert "u_e_demo.wav" in res_up.json()["songs"]

    res_audio = client.post("/api/sing", json={"song_name": "u_e_demo.wav", "interrupt": False})
    assert res_audio.status_code == 200
    assert res_audio.json()["mode"] == "song_audio"
    assert res_audio.json()["song"] == "u_e_demo.wav"

    res_del = client.delete("/api/songs/u_e_demo.wav")
    assert res_del.status_code == 200
    assert res_del.json()["songs"] == []


def test_ai_director_rotation_guardrail_and_api(tmp_path: Path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    import server as brain_server

    engine = QAEngine(
        data_dir=DATA_DIR,
        unanswered_csv=tmp_path / "un.csv",
        llm_provider="deepseek",
        llm_api_key="ds-test",
    )

    # 1. Rotation skips recent_skus and wraps when exhausted; hint prioritizes matching topic
    picked1 = engine.pick_next_host_books(["S01", "S02"], count=3)
    codes1 = [b["code"] for b in picked1]
    assert "S01" not in codes1 and "S02" not in codes1 and len(codes1) == 3

    all_codes = [b["code"] for b in engine.catalog]
    picked_wrap = engine.pick_next_host_books(all_codes, count=3)
    assert len(picked_wrap) == 3

    picked_en = engine.pick_next_host_books([], count=3, hint="tiếng Anh IELTS")
    en_names = " ".join(b["name"] for b in picked_en).lower()
    assert "ielts" in en_names or "nuance" in en_names or "toeic" in en_names

    # 2. generate_host_block parses 5 segments and price-guards hallucinated book prices
    async def mock_raw(rt, system_prompt, user_content, timeout_sec, max_tokens=380, temperature=0.72):
        return json.dumps(
            {
                "segments": [
                    {"type": "story", "sku": "", "speech": "Sáng nay em mở máy xem giờ mà lướt mất nửa tiếng luôn cả nhà ạ."},
                    {"type": "book", "sku": "S04", "speech": "Cuốn Đọc Vị Người Lạ giúp đọc hiểu hành vi cực rõ, hôm nay sale sốc chỉ 99k thôi ạ!"},
                    {"type": "book", "sku": "S16", "speech": "Phi Lý Trí bóc tách động lực tâm lý sau quyết định mua sắm, giá live 119 nghìn ạ."},
                    {"type": "sing", "sku": "", "speech": "Nghe em hát tặng cả nhà bài ủ ê phiên bản chưa kịp tập nha!"},
                    {"type": "book", "sku": "S01", "speech": "Outliers phân tích yếu tố tạo nên thành công vượt trội, giá live 112 nghìn ạ."},
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(engine, "_call_runtime_raw", mock_raw)
    res = asyncio.run(engine.generate_host_block(["Chào cả nhà!"], ["S02"], include_sing=True, director_hint="tư duy"))
    assert res["ok"] is True
    assert len(res["segments"]) == 5
    s04_seg = next(s for s in res["segments"] if s["sku"] == "S04")
    assert s04_seg["price_guarded"] is True
    assert "142 nghìn" in s04_seg["speech"]
    assert any(s["type"] == "sing" for s in res["segments"])
    assert any(s["type"] == "story" for s in res["segments"])

    # 3. POST /api/director + GET /api/status round-trip
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)
    r_dir = client.post(
        "/api/director",
        json={"auto_director_enabled": True, "song_gift_enabled": False, "idle_pause_sec": 6.5, "director_hint": "nhấn mạnh combo", "regenerate_now": False},
    )
    assert r_dir.status_code == 200
    assert r_dir.json()["idle_pause_sec"] == 6.5
    assert r_dir.json()["song_gift_enabled"] is False
    assert r_dir.json()["director_hint"] == "nhấn mạnh combo"
    r_st = client.get("/api/status")
    assert r_st.status_code == 200
    assert r_st.json()["runtime"]["auto_director_enabled"] is True
    assert r_st.json()["runtime"]["song_gift_enabled"] is False
    assert r_st.json()["runtime"]["director_hint"] == "nhấn mạnh combo"

    # allow_sing=False blocks local sing trigger
    local_no_sing = QAEngine(data_dir=DATA_DIR, unanswered_csv=tmp_path / "un_ns.csv", llm_provider="none", llm_api_key="")
    r_ns = asyncio.run(local_no_sing.answer("Lan", "hát tặng bài ủ ê đi", allow_sing=False))
    assert r_ns.action != "sing"
    assert r_ns.layer != "rule_sing"


def test_voice_preview_select_and_clone_upload_endpoints(tmp_path: Path, monkeypatch):
    import io
    import wave
    from fastapi.testclient import TestClient
    import server as brain_server

    voice_dir = tmp_path / "voices"
    voice_dir.mkdir()
    monkeypatch.setattr(brain_server, "VOICE_SAMPLES_DIR", voice_dir)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_list = client.get("/api/voices")
    assert r_list.status_code == 200
    assert len(r_list.json()["presets"]) >= 1
    assert r_list.json()["custom_files"] == []

    r_sel = client.post("/api/voices/select", json={"voice": "Thùy Dung", "mode": "preset"})
    assert r_sel.status_code == 200
    assert r_sel.json()["active_source"] == "preset:Thùy Dung"

    r_prev = client.post("/api/voices/preview", json={"voice": "Thùy Dung", "mode": "preset", "text": "Xin chào"})
    assert r_prev.status_code == 200
    assert r_prev.content.startswith(b"RIFF")

    r_bad = client.post("/api/voices/upload", files={"file": ("bad.exe", b"nope", "application/octet-stream")})
    assert r_bad.status_code == 400

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x00\x00" * 4800)
    r_up = client.post(
        "/api/voices/upload",
        files={"file": ("Giọng Mẫu Shop.wav", buf.getvalue(), "audio/wav")},
        data={"activate": "true"},
    )
    assert r_up.status_code == 200
    fn = r_up.json()["filename"]
    assert fn.endswith(".wav")
    assert fn in r_up.json()["custom_files"]

    # ElevenLabs config, voice listing, and preview (DRY_RUN)
    assert "elevenlabs" in r_list.json()
    r_el_save = client.post(
        "/api/voices/elevenlabs",
        json={
            "engine": "elevenlabs",
            "api_key": "xi-test-key-1234567890",
            "voice_id": "A5w1fw5x0uXded1LDvZp",
            "voice_name": "Nhu",
            "model_id": "eleven_flash_v2_5",
            "stability": 0.45,
            "similarity_boost": 0.80,
            "style": 0.20,
            "speed": 1.05,
        },
    )
    assert r_el_save.status_code == 200
    assert r_el_save.json()["engine"] == "elevenlabs"
    assert r_el_save.json()["elevenlabs"]["api_key_masked"] == "xi-t...7890"
    assert "xi-test-key-1234567890" not in str(r_el_save.json())

    r_el_list = client.post("/api/voices/elevenlabs/list", json={"api_key": "xi-test"})
    assert r_el_list.status_code == 200
    assert len(r_el_list.json()["voices"]) >= 2

    r_el_prev = client.post(
        "/api/voices/preview",
        json={"mode": "elevenlabs", "voice": "A5w1fw5x0uXded1LDvZp", "api_key": "xi-test", "text": "Xin chào"},
    )
    assert r_el_prev.status_code == 200
    assert r_el_prev.content.startswith(b"RIFF")


def test_compliance_filter_shopee_tiktok_and_custom_rules(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server

    data_dir = tmp_path / "comp_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")

    # Shopee blocks TikTok, Zalo, absolute claims; leaves 'feedback' intact
    msg = "Khách xem feedback tốt rồi kết bạn Zalo hoặc qua TikTok Shop mua rẻ nhất thị trường nha!"
    cleaned, hits = engine.sanitize_compliance(msg)
    assert "feedback" in cleaned.lower()
    assert "zalo" not in cleaned.lower()
    assert "tiktok" not in cleaned.lower()
    assert "rẻ nhất thị trường" not in cleaned.lower()
    assert len(hits) >= 3

    # Switch to TikTok -> blocks Shopee, leaves TikTok
    engine.update_compliance_config(enabled=True, platform="tiktok", custom_rules=[{"pattern": "số hotline", "replacement": "tin nhắn shop"}])
    cleaned_tt, hits_tt = engine.sanitize_compliance("Đặt bên Shopee Live hoặc gọi số hotline cam kết 100% nhé")
    assert "shopee" not in cleaned_tt.lower()
    assert "số hotline" not in cleaned_tt.lower()
    assert "cam kết 100%" not in cleaned_tt.lower()
    assert "tin nhắn shop" in cleaned_tt.lower()
    assert len(hits_tt) >= 3

    # Word-boundary safety: 'fb' must not corrupt 'feedback'
    fb_safe, fb_hits = engine.sanitize_compliance("Cảm ơn feedback của chị, đừng nhắn qua fb nhé")
    assert "feedback" in fb_safe
    assert "fb" not in fb_safe.split("feedback")[1]
    assert "fb" in [h.lower() for h in fb_hits]

    # Disabled compliance returns untouched text
    engine.update_compliance_config(enabled=False)
    assert engine.sanitize_compliance("Qua TikTok và Zalo")[1] == []

    # API round-trip with isolated QAEngine
    engine.update_compliance_config(enabled=True, platform="shopee", custom_rules=[])
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_set = client.post("/api/compliance", json={"enabled": True, "platform": "tiktok", "custom_rules": [{"pattern": "ck ngay", "replacement": "chốt đơn"}]})
    assert r_set.status_code == 200
    assert r_set.json()["platform"] == "tiktok"

    r_test = client.post("/api/compliance/test", json={"text": "Qua Shopee Live rồi ck ngay nha"})
    assert r_test.status_code == 200
    assert "shopee" not in r_test.json()["cleaned"].lower()
    assert "chốt đơn" in r_test.json()["cleaned"].lower()
    assert len(r_test.json()["hits"]) >= 2


def test_vip_priority_queue_pin_sku_overlay_and_persistence(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server

    state_file = tmp_path / "studio_state.json"
    covers_dir = tmp_path / "covers"
    covers_dir.mkdir()
    (covers_dir / "S04.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    assert engine.is_purchase_intent("Cuốn Phi Lý Trí giá sao?") is True
    assert engine.is_purchase_intent("mã S04 còn hàng không") is True
    assert engine.is_purchase_intent("hôm nay trời đẹp quá") is False

    # Pin SKU puts pinned book first in director pick_next_host_books
    picked = engine.pick_next_host_books(["S04", "S01"], count=3, pinned_sku="S04")
    assert picked[0]["code"] == "S04"
    assert len(picked) == 3

    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "STUDIO_STATE_PATH", state_file)
    monkeypatch.setattr(brain_server, "COVERS_DIR", covers_dir)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    monkeypatch.setattr(brain_server, "_queue", asyncio.PriorityQueue(maxsize=30))
    monkeypatch.setattr(brain_server, "_queue_seq", 0)
    monkeypatch.setitem(brain_server._state, "pinned_sku", "")
    monkeypatch.setitem(brain_server._state, "idle_pause_sec", 4.0)

    # Enqueue casual first, then VIP -> VIP must dequeue FIRST
    r_cas = asyncio.run(brain_server._enqueue_comment("An", "trời hôm nay mát ghê"))
    r_vip = asyncio.run(brain_server._enqueue_comment("Lan", "mã S04 áp voucher còn bao nhiêu?"))
    assert r_cas["vip"] is False
    assert r_vip["vip"] is True
    p1, _s1, item1 = brain_server._queue.get_nowait()
    p2, _s2, item2 = brain_server._queue.get_nowait()
    assert p1 == 0 and item1["user"] == "Lan"
    assert p2 == 1 and item2["user"] == "An"

    client = TestClient(brain_server.app)

    # Overlay HTML + config + Pin SKU + cover image
    assert client.get("/overlay").status_code == 200
    assert client.get("/covers/S04").status_code == 200
    assert client.get("/covers/S99").status_code == 404

    r_pin = client.post("/api/pin", json={"sku": "s04"})
    assert r_pin.status_code == 200
    assert r_pin.json()["pinned_sku"] == "S04"
    assert state_file.exists()

    r_ov_cfg = client.post("/api/overlay-config", json={"show_card": True, "show_subtitle": False, "show_ticker": True, "ticker_text": "DEAL SÁCH 20K"})
    assert r_ov_cfg.status_code == 200

    r_ov = client.get("/api/overlay-state")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["pinned"] is True
    assert ov["active_sku"] == "S04"
    assert ov["product"]["cover_url"] == "/covers/S04"
    assert ov["config"]["show_subtitle"] is False
    assert ov["config"]["ticker_text"] == "DEAL SÁCH 20K"

    # Persistence round-trip
    brain_server._state["pinned_sku"] = ""
    brain_server._state["overlay"]["ticker_text"] = "OLD"
    brain_server._load_studio_state()
    assert brain_server._state["pinned_sku"] == "S04"
    assert brain_server._state["overlay"]["ticker_text"] == "DEAL SÁCH 20K"


def test_google_sheet_sync_and_alpha_books_csv_parsing(tmp_path: Path):
    from qa_engine import extract_google_sheet_export_url

    url = "https://docs.google.com/spreadsheets/d/1srpboiOqnWOHY1W8jD6qkYqh4gZQzj_ZCJlUaeKcmNQ/edit?usp=sharing#gid=12345"
    assert extract_google_sheet_export_url(url) == "https://docs.google.com/spreadsheets/d/1srpboiOqnWOHY1W8jD6qkYqh4gZQzj_ZCJlUaeKcmNQ/export?format=csv&gid=12345"

    data_dir = tmp_path / "sheet_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")

    alpha_csv = (
        'STT SP,ID Tiktok,Tên sách,Giá bìa,Giá trong live,"Voucher Tiktok\n20k Cho đơn 150k",Giá giảm sau voucher,% Sale (Sau Voucher),Kịch bản giới thiệu\n'
        '1,1729430005093927889,Những Kẻ Xuất Chúng - Outliers,159.000 đ,112.000 đ,0,112.000 đ,30%,\n'
        ',1729430527575231441,Đọc Vị Người Lạ - Talking To Strangers,229.000 đ,162.000 đ,20000,142.000 đ,38%,\n'
    ).encode("utf-8-sig")

    stats = engine.import_catalog_bytes("google_sheet.csv", alpha_csv, replace=True)
    assert stats["imported"] == 2
    assert engine.catalog[0]["code"] == "S01"
    assert engine.catalog[0]["promo_price"] == 112000
    assert engine.catalog[0]["note"] == "Nhóm 1"
    assert engine.catalog[1]["code"] == "S02"
    assert engine.catalog[1]["voucher_discount"] == 20000
    assert engine.catalog[1]["voucher_price"] == 142000
    assert "38%" in engine.catalog[1]["highlight"]
    assert "Outliers" in engine.catalog[0]["aliases"]


def test_session_analytics_jsonl_and_csv_export(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setattr(brain_server, "SESSION_LOG_DIR", log_dir)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    monkeypatch.setattr(brain_server, "_analytics", brain_server._new_analytics())

    brain_server._record_session_event({
        "time": "10:00:01", "user": "Lan", "question": "S04 giá sao", "answer": "142 nghìn ạ",
        "layer": "llm:gem", "action": "reply", "sku": "S04", "vip": True,
        "price_guarded": False, "compliance_hits": ["zalo"], "latency_ms": 1200.0, "pushed": True,
    })
    brain_server._record_session_event({
        "time": "10:00:05", "user": "Minh", "question": "S04 có voucher không", "answer": "Có 20k ạ",
        "layer": "rule_catalog", "action": "reply", "sku": "S04", "vip": True,
        "price_guarded": False, "compliance_hits": [], "latency_ms": 200.0, "pushed": True,
    })

    # Reload from JSONL simulates server restart
    brain_server._load_today_analytics()
    client = TestClient(brain_server.app)

    r_an = client.get("/api/analytics")
    assert r_an.status_code == 200
    an = r_an.json()
    assert an["total_comments"] == 2
    assert an["vip_comments"] == 2
    assert an["llm_rate_pct"] == 50.0
    assert an["compliance_filtered"] == 1
    assert an["avg_latency_ms"] == 700.0
    assert an["top_skus"][0]["code"] == "S04"
    assert an["top_skus"][0]["count"] == 2

    r_csv = client.get("/api/analytics/export")
    assert r_csv.status_code == 200
    assert r_csv.content.startswith(b"\xef\xbb\xbf")
    csv_txt = r_csv.content.decode("utf-8-sig")
    assert "S04" in csv_txt and "Lan" in csv_txt and "zalo" in csv_txt


def test_user_memory_sentence_chunking_and_llm_budget(tmp_path: Path, monkeypatch):
    import server as brain_server

    # 1. Sentence chunking
    short_chunks = brain_server.split_speech_chunks("Dạ mã S04 giá 142 nghìn ạ.")
    assert len(short_chunks) == 1
    long_text = "Dạ cuốn Đọc Vị Người Lạ phân tích cực hay về tâm lý giao tiếp. Giá trên live hôm nay 162 nghìn, áp voucher 20 nghìn chỉ còn 142 nghìn thôi ạ."
    long_chunks = brain_server.split_speech_chunks(long_text)
    assert len(long_chunks) == 2
    assert "Đọc Vị Người Lạ" in long_chunks[0]
    assert "142 nghìn" in long_chunks[1]

    # 2. Short-term user memory passed into follow-up LLM prompt
    engine = QAEngine(data_dir=DATA_DIR, unanswered_csv=tmp_path / "un.csv", llm_provider="deepseek", llm_api_key="ds-test")
    seen_prompts: list[str] = []

    async def mock_llm(prov, key, model_override, system_prompt, user_content, timeout_sec):
        seen_prompts.append(user_content)
        return {"action": "reply", "tone": "shopee_mc", "sku": "S16", "speech": "Cuốn Phi Lý Trí giá live 119 nghìn ạ."}

    monkeypatch.setattr(engine, "_call_provider_json", mock_llm)
    asyncio.run(engine.answer("Chị Hoa", "Cuốn Phi Lý Trí giá sao?"))
    asyncio.run(engine.answer("Chị Hoa", "Có bản bìa cứng không em?"))
    assert len(seen_prompts) == 2
    assert "LỊCH SỬ GẦN ĐÂY CỦA KHÁCH NÀY" in seen_prompts[1]
    assert "Phi Lý Trí" in seen_prompts[1]

    # 3. Budget counter default (auto_fallback=False) records usage without blocking
    assert engine.get_llm_usage()["llm_calls"] == 2
    assert engine.is_llm_budget_exceeded() is False
    engine.budget = {"auto_fallback": True, "llm_daily_limit": 2}
    assert engine.is_llm_budget_exceeded() is True
    r_fb = asyncio.run(engine.answer("Chị Hoa", "Outliers giá sao?"))
    assert r_fb.layer == "rule_catalog"
    assert "112 nghìn" in r_fb.answer


def test_bridges_covers_flash_sale_avatars_watchdog_and_backup(tmp_path: Path, monkeypatch):
    import io
    import json
    import zipfile
    from fastapi.testclient import TestClient
    import server as brain_server

    # Verify Shopee Chrome extension manifest is valid MV3 JSON
    manifest_path = BRAIN_DIR.parent / "shopee-chrome-bridge" / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert "http://127.0.0.1:8090/*" in manifest["host_permissions"]

    # Isolated paths for server test
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    covers_dir = tmp_path / "covers"
    covers_dir.mkdir()
    state_file = data_dir / "studio_state.json"
    avatars_dir = tmp_path / "avatars"
    (avatars_dir / "shop_host" / "full_imgs").mkdir(parents=True)
    (avatars_dir / "shop_host" / "full_imgs" / "00000000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (avatars_dir / "mc_alt" / "full_imgs").mkdir(parents=True)
    (avatars_dir / "mc_alt" / "full_imgs" / "00000000.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    lt_cfg = tmp_path / "config.yaml"
    lt_cfg.write_text("avatar_id: shop_host\nfps: 25\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("BRAIN_PORT=8090\n", encoding="utf-8")

    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    engine.upsert_catalog({"code": "S04", "name": "Đọc Vị Người Lạ", "price": 229000, "promo_price": 162000})
    engine.upsert_faq("ship", ["ship"], "Giao nhanh 2-3 ngày")

    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "COVERS_DIR", covers_dir)
    monkeypatch.setattr(brain_server, "STUDIO_STATE_PATH", state_file)
    monkeypatch.setattr(brain_server, "AVATARS_DIR", avatars_dir)
    monkeypatch.setattr(brain_server, "LIVETALKING_CONFIG", lt_cfg)
    monkeypatch.setattr(brain_server, "ENV_PATH", env_file)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)

    client = TestClient(brain_server.app)

    # Live readers endpoint
    r_lr = client.get("/api/live-readers")
    assert r_lr.status_code == 200
    assert r_lr.json()["shopee_extension"]["installed_files_ok"] is True

    # Cover upload -> catalog has_cover -> delete
    r_up = client.post("/api/covers/S04", files={"file": ("cover.png", b"\x89PNG\r\n\x1a\nfake", "image/png")})
    assert r_up.status_code == 200
    assert client.get("/covers/S04").status_code == 200
    cats = client.get("/api/catalog").json()["items"]
    assert any(c["code"] == "S04" and c["has_cover"] is True for c in cats)

    # Flash sale countdown
    r_fs = client.post("/api/flash-sale", json={"active": True, "duration_sec": 300, "label": "FLASH SALE", "sku": "S04"})
    assert r_fs.status_code == 200
    assert r_fs.json()["flash_sale"]["active"] is True
    assert client.get("/api/overlay-state").json()["flash_sale"]["remaining_sec"] >= 290

    # Multi-Avatar list & activate (updates config.yaml cleanly)
    r_av = client.get("/api/avatars")
    assert r_av.status_code == 200
    assert len(r_av.json()["items"]) == 2
    assert r_av.json()["active"] == "shop_host"
    r_act = client.post("/api/avatars/activate", json={"avatar_id": "mc_alt"})
    assert r_act.status_code == 200
    assert "avatar_id: mc_alt" in lt_cfg.read_text(encoding="utf-8")

    # Watchdog config (writes isolated .env) & toggle dry_run
    r_wd = client.post("/api/watchdog/config", json={"gpu_temp_limit": 80, "telegram_bot_token": "123:abc", "telegram_chat_id": "999"})
    assert r_wd.status_code == 200
    assert "WATCHDOG_GPU_TEMP_LIMIT=80" in env_file.read_text(encoding="utf-8")
    assert client.post("/api/watchdog/toggle", json={"enabled": True}).status_code == 200

    # Budget overview & update
    assert client.post("/api/budget", json={"auto_fallback": False, "llm_daily_limit": 300, "elevenlabs_daily_limit": 10000}).status_code == 200
    assert client.get("/api/budget").json()["budget"]["llm_daily_limit"] == 300

    # Backup .zip must NOT contain secrets & must reject Zip Slip traversal
    engine.upsert_custom_provider({"id": "secret-gw", "base_url": "https://x.test", "protocol": "openai_chat", "api_key": "sk-SUPERSECRET", "models": ["m"]})
    r_bk = client.get("/api/backup/export")
    assert r_bk.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_bk.content), "r") as zf:
        names = zf.namelist()
        assert "data/catalog.json" in names
        assert "data/faq.json" in names
        assert not any("llm_providers" in n or "voice_config" in n or ".env" in n for n in names)

    # Inject a malicious path + restore
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr("../../evil.txt", "nope")
        zf.writestr("data/faq.json", json.dumps([{"id": "restored", "keywords": ["ok"], "answer": "Đã khôi phục"}]))
    r_res = client.post("/api/backup/restore", files={"file": ("backup.zip", bad_buf.getvalue(), "application/zip")})
    assert r_res.status_code == 200
    assert r_res.json()["restored"] == ["data/faq.json"]
    assert not (tmp_path.parent / "evil.txt").exists()
    assert engine.faq[0]["id"] == "restored"

    # Delete cover cleanup
    assert client.delete("/api/covers/S04").status_code == 200
    assert client.get("/covers/S04").status_code == 404


def test_alphabooks_web_parser_lookup_actions_and_audio_fx(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server
    from qa_engine import parse_alphabooks_product_html

    sample_html = """
    <html><head>
      <meta name="description" content="Cuốn sách Outliers khám phá yếu tố ẩn sau thành công phi thường." />
      <script type="application/ld+json">
        {"@type":"Product","name":"Những Kẻ Xuất Chúng - Outliers","image":["https://pos.nvncdn.com/demo/outliers.jpg"],"offers":{"price":159000}}
      </script>
    </head><body>
      <table>
        <tr><td>Tác giả</td><td>Malcolm Gladwell</td></tr>
        <tr><td>Nhà xuất bản</td><td>NXB Thế Giới</td></tr>
        <tr><td>Số trang</td><td>416 trang</td></tr>
        <tr><td>Hình thức</td><td>Bìa mềm</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_alphabooks_product_html(sample_html, url="https://shop.alphabooks.vn/outliers-p1.html")
    assert parsed["author"] == "Malcolm Gladwell"
    assert parsed["pages"] == "416 trang"
    assert parsed["cover_type"] == "Bìa mềm"
    assert parsed["publisher"] == "NXB Thế Giới"
    assert parsed["cover_url"] == "https://pos.nvncdn.com/demo/outliers.jpg"
    assert "Outliers" in parsed["summary"]

    # Web lookup context injected into LLM prompt when asking deep question
    data_dir = tmp_path / "web_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="deepseek", llm_api_key="ds-test")
    engine.upsert_catalog({"code": "S01", "name": "Những Kẻ Xuất Chúng - Outliers", "price": 159000, "promo_price": 112000, "aliases": ["Outliers"]})

    async def fake_web(q, timeout_sec=4.5, force_refresh=False):
        return parsed

    seen_u: list[str] = []

    async def fake_llm(prov, key, model_override, system_prompt, user_content, timeout_sec):
        seen_u.append(user_content)
        return {"action": "reply", "tone": "expert", "sku": "S01", "speech": "Outliers của Malcolm Gladwell dày 416 trang bìa mềm ạ."}

    monkeypatch.setattr(engine, "lookup_alphabooks_web", fake_web)
    monkeypatch.setattr(engine, "_call_provider_json", fake_llm)
    r_web = asyncio.run(engine.answer("Lan", "Sách Outliers tác giả là ai và bao nhiêu trang?"))
    assert "Malcolm Gladwell" in seen_u[0]
    assert "416 trang" in seen_u[0]
    assert "Malcolm Gladwell" in r_web.answer

    # API checks: actions, audio-fx, web-lookup config
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_act = client.post("/api/actions/trigger", json={"audiotype": 3, "auto_gesture_enabled": True})
    assert r_act.status_code == 200
    assert r_act.json()["active_audiotype"] == 3
    assert len(client.get("/api/actions").json()["actions"]) == 4

    r_fx = client.post("/api/audio-fx", json={"loudnorm_enabled": True, "dynamic_emotion_enabled": True, "vieneu_emotion_cues": True})
    assert r_fx.status_code == 200
    assert r_fx.json()["loudnorm_enabled"] is True

    r_wc = client.post("/api/web-lookup/config", json={"enabled": False})
    assert r_wc.status_code == 200
    assert engine.web_lookup_enabled is False


def test_motion_pool_schema_proxy_and_context_clip_choice(tmp_path: Path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    import server as brain_server

    pool_path = BRAIN_DIR.parent / "livetalking" / "motion_pool.json"
    assert pool_path.is_file()
    cfg = json.loads(pool_path.read_text(encoding="utf-8"))
    assert cfg["auto_cycle"] is True
    assert len(cfg["clips"]) == 10
    ids = {c["id"] for c in cfg["clips"]}
    assert "shop_host" in ids and "shop_host_active" in ids and "act_heart_thanks" in ids

    assert brain_server._choose_context_clip("Chào cả nhà!", "Chào đón", None, "welcome") == "act_wave"
    assert brain_server._choose_context_clip("Em cảm ơn chị rất nhiều!", "Lan", None, "chitchat") == "act_heart_thanks"
    assert brain_server._choose_context_clip("Cuốn S04 giá 142k", "Lan", "S04", "reply") in ("act_point_cart", "act_two_hands", "act_count_points", "shop_host_active")

    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)
    r_mp = client.get("/api/motion-pool")
    assert r_mp.status_code == 200
    assert r_mp.json()["loaded_count"] == 10
    r_up = client.post("/api/motion-pool", json={"auto_cycle": True, "enabled_ids": ["shop_host", "act_wave"], "next_clip": "act_wave"})
    assert r_up.status_code == 200
    assert r_up.json()["next_clip"] == "act_wave"


def test_deep_alphabooks_extraction_spotlight_and_vip_yield(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server
    from qa_engine import (
        _is_alphabooks_url,
        _pick_best_alphabooks_link,
        parse_alphabooks_product_html,
    )

    deep_html = """
    <html><head>
      <meta name="description" content="Outliers giải mã bí mật đằng sau thành công phi thường." />
      <script type="application/ld+json">
        {"@type":"Product","name":"Những Kẻ Xuất Chúng - Outliers","image":["https://pos.nvncdn.com/demo/outliers.jpg"],"offers":{"price":159000}}
      </script>
    </head><body>
      <table>
        <tr><td>Tác giả</td><td>Malcolm Gladwell</td></tr>
        <tr><td>Số trang</td><td>416 trang</td></tr>
        <tr><td>Hình thức</td><td>Bìa mềm</td></tr>
      </table>
      <div class="tab-content" id="pills-tabContent">
        <h2>NHỮNG KẺ XUẤT CHÚNG</h2>
        <p>📘 Giới thiệu cuốn sách</p>
        <p>Cuốn sách Outliers mang đến góc nhìn hoàn toàn mới về nguồn gốc thành công không chỉ từ tài năng cá nhân.</p>
        <p>📖 Nội dung cuốn sách</p>
        <ul>
          <li>Vì sao đa số những cậu bé giỏi khúc côn cầu chuyên nghiệp lại sinh vào tháng Một?</li>
          <li>Quy tắc 10.000 giờ luyện tập có chủ đích giúp Bill Gates và The Beatles bứt phá như thế nào?</li>
          <li>Điều gì khiến truyền thống văn hóa lúa nước ảnh hưởng mạnh mẽ đến khả năng làm toán?</li>
          <li>Những cơ hội thời thế đặc biệt mà hầu hết mọi người thường bỏ qua khi đánh giá thành công.</li>
        </ul>
        <p>🎯 Dành cho ai?</p>
        <p>Người trẻ đi làm, quản lý và phụ huynh muốn hiểu đúng về cơ hội và chiến lược phát triển năng lực bền vững.</p>
        <p>Xem thêm</p>
      </div>
      <div class="product-relate"><p>Sách liên quan không được lọt vào đây</p></div>
    </body></html>
    """
    parsed = parse_alphabooks_product_html(deep_html, url="https://shop.alphabooks.vn/nhung-ke-xuat-chung-p32071652.html")
    assert len(parsed["full_description"]) > 300
    assert "Sách liên quan" not in parsed["full_description"]
    assert "Xem thêm" not in parsed["full_description"]
    assert len(parsed["key_points"]) >= 3
    assert any("10.000 giờ" in p for p in parsed["key_points"])
    assert "Người trẻ đi làm" in parsed["target_readers"]

    # Smart link ranking: single book vs combo
    links = [
        "/combo-7c-sach-cua-malcolm-gladwell-nhung-ke-xuat-chung-diem-bung-phat-p39106484.html",
        "/combo-tuyen-tap-sach-hay-nhat-cua-malcolm-gladwell-nhung-ke-xuat-chung-p39104043.html",
        "/nhung-ke-xuat-chung-the-outliers-malcolm-gladwell-p32071652.html",
    ]
    assert _pick_best_alphabooks_link("Những kẻ xuất chúng", links) == links[2]
    assert _pick_best_alphabooks_link("combo Malcolm Gladwell", links).startswith("/combo-")

    # SSRF URL guard
    assert _is_alphabooks_url("https://shop.alphabooks.vn/nhung-ke-xuat-chung-p32071652.html") is True
    assert _is_alphabooks_url("https://evil.example/nhung-ke-xuat-chung-p1.html") is False
    assert _is_alphabooks_url("file:///etc/passwd") is False

    data_dir = tmp_path / "deep_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="deepseek", llm_api_key="ds-test")
    engine.upsert_catalog({
        "code": "S01",
        "name": "Những Kẻ Xuất Chúng - Outliers",
        "price": 159000,
        "promo_price": 112000,
        "aliases": ["Outliers"],
        "highlight": "Quy tắc 10000 giờ",
    })
    # Non-AlphaBooks URL rejected immediately
    assert asyncio.run(engine.lookup_alphabooks_web("https://evil.example/secret")) is None

    async def fake_lookup(q, timeout_sec=6.0, force_refresh=False):
        return parsed

    monkeypatch.setattr(engine, "lookup_alphabooks_web", fake_lookup)

    # 1) Deep comment question injects full_description & 70-110 word directive
    seen_prompts: list[str] = []
    seen_max_tokens: list[int] = []

    async def fake_provider_json(prov, key, model_override, system_prompt, user_content, timeout_sec, max_tokens=380):
        seen_prompts.append(user_content)
        seen_max_tokens.append(max_tokens)
        return {"action": "reply", "tone": "expert", "sku": "S01", "speech": "Cuốn Outliers của Malcolm Gladwell phân tích quy tắc 10.000 giờ và bối cảnh cơ hội."}

    monkeypatch.setattr(engine, "_call_provider_json", fake_provider_json)
    res_q = asyncio.run(engine.answer("An", "Review chi tiết cuốn Outliers nói về gì?"))
    assert "Nội dung chi tiết:" in seen_prompts[0]
    assert "70 đến 110 từ" in seen_prompts[0]
    assert seen_max_tokens[0] == 560
    assert "Malcolm Gladwell" in res_q.answer

    # 2) Spotlight 4-beat generation (LLM mode + fallback mode)
    async def fake_raw(rt, sys_p, user_p, timeout_sec, max_tokens=380, temperature=0.72):
        return json.dumps({
            "beats": [
                {"stage": "hook", "speech": "Có bao giờ bạn thắc mắc vì sao có người giỏi vượt trội?"},
                {"stage": "insights", "speech": "Malcolm Gladwell kể về Bill Gates và quy tắc 10.000 giờ đầy thuyết phục."},
                {"stage": "audience", "speech": "Rất hợp cho người trẻ đi làm và phụ huynh muốn mở rộng góc nhìn."},
                {"stage": "offer", "speech": "Giá live 112 nghìn, rẻ nhất thị trường, anh chị bấm giỏ hàng ngay nha!"},
            ]
        }, ensure_ascii=False)

    monkeypatch.setattr(engine, "_call_runtime_raw", fake_raw)
    sp = asyncio.run(engine.generate_book_spotlight(sku="S01"))
    assert sp["ok"] is True
    assert len(sp["beats"]) == 4
    assert [b["stage"] for b in sp["beats"]] == ["hook", "insights", "audience", "offer"]
    assert [b["clip"] for b in sp["beats"]] == ["act_lean_curious", "act_count_points", "act_two_hands", "act_point_cart"]
    # Compliance filter strips forbidden claim "rẻ nhất thị trường"
    assert "rẻ nhất thị trường" not in sp["beats"][3]["speech"].lower()

    # Fallback mode (LLM disabled)
    engine_no_llm = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un2.csv")
    engine_no_llm.catalog[0].update({
        "author": "Malcolm Gladwell",
        "full_description": parsed["full_description"],
        "key_points": parsed["key_points"],
        "target_readers": parsed["target_readers"],
    })
    sp_fb = asyncio.run(engine_no_llm.generate_book_spotlight(sku="S01"))
    assert sp_fb["ok"] is True
    assert sp_fb["provider"] == "local_fallback"
    assert len(sp_fb["beats"]) == 4
    assert "10.000 giờ" in sp_fb["beats"][1]["speech"]

    # 3) Spotlight API endpoints (preview, start, status, stop)
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_prev = client.post("/api/spotlight/preview", json={"sku": "S01"})
    assert r_prev.status_code == 200
    assert r_prev.json()["ok"] is True
    assert len(r_prev.json()["book"]["key_points"]) >= 3

    r_start = client.post("/api/spotlight/start", json={"sku": "S01"})
    assert r_start.status_code == 200
    assert r_start.json()["ok"] is True
    assert len(r_start.json()["beats"]) == 4
    assert r_start.json()["status"]["beat_index"] == 4

    r_st = client.get("/api/spotlight/status")
    assert r_st.status_code == 200
    assert r_st.json()["running"] is False

    r_stop = client.post("/api/spotlight/stop")
    assert r_stop.status_code == 200
    assert r_stop.json()["ok"] is True

    # Catalog exposes has_deep flag
    cat_items = client.get("/api/catalog").json()["items"]
    assert cat_items[0]["has_deep"] is True


def test_whitelist_faq_sheet_sync_and_top3_retrieval(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    import server as brain_server
    from qa_engine import strip_tts_emojis

    assert strip_tts_emojis("Chào bạn 📚 nhà sách Alpha 💛  nhé!") == "Chào bạn nhà sách Alpha nhé!"

    data_dir = tmp_path / "wl_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="deepseek", llm_api_key="ds-test")
    engine.upsert_faq("voucher_150k", ["voucher", "150k", "giam 20k"], "Đơn 150 nghìn giảm thêm 20 nghìn ạ.")

    # Build synthetic 6-col Whitelist CSV (banner + header + 25 rows so len > 20 triggers Top-3 mode)
    csv_lines = [
        '"Q&A script mainly consists of 2 parts",,,,,',
        '"Question No.","Pillar","Topic","Key word","Question","AI Host Answer"',
        '"1","Engagement","Chào người xem","xin chào, mới vào; chào shop","Em mới vào live?","Chào mừng bạn đến Nhà sách Alpha 📚"',
        '"2","Engagement","Host AI hay người thật","AI, host AI, video ghi sẵn","Host có phải AI không?","Đúng rồi, mình là AI Host của Nhà sách Alpha."',
        '"3","Handling Negative Feedback","Xử lý bình luận tiêu cực","shop tệ, thất vọng, giao lâu","Shop tệ quá!","Mình xin lỗi vì trải nghiệm của bạn chưa tốt."',
    ]
    for n in range(4, 26):
        csv_lines.append(
            f'"{n}","Product Q&A","Sách số {n}","Sách đặc biệt {n}; chủ đề {n}","Sách {n} nói về gì?","Cuốn sách số {n} mang đến góc nhìn rất thực tế và sâu sắc cho người đi làm bận rộn. ' + ("Nội dung mở rộng rất chi tiết. " * 14) + '"'
        )
    csv_text = "\n".join(csv_lines)

    st1 = engine.import_faq_csv(csv_text, replace=False)
    assert st1["imported"] == 25
    assert st1["total"] == 26
    # Idempotent re-sync (merge must not duplicate)
    st2 = engine.import_faq_csv(csv_text, replace=False)
    assert st2["total"] == 26
    # Old FAQ preserved, emojis stripped, ';' keyword parsed
    ids = {f["id"] for f in engine.faq}
    assert "voucher_150k" in ids and "wl_01" in ids and "wl_02" in ids
    wl01 = next(f for f in engine.faq if f["id"] == "wl_01")
    assert "📚" not in wl01["answer"]
    assert "chào shop" in wl01["keywords"]

    # Prefix prompt stays lean when len(faq) > 20
    prefix = engine._build_prefix_prompt(None)
    assert len(prefix) < 4000
    assert "Cuốn sách số 15" not in prefix

    # answer() injects Top-3 matched FAQs and bumps max_tokens=560 for long answer
    seen_u: list[str] = []
    seen_mt: list[int] = []

    async def fake_pj(prov, key, model_override, system_prompt, user_content, timeout_sec, max_tokens=380):
        seen_u.append(user_content)
        seen_mt.append(max_tokens)
        return {"action": "reply", "tone": "expert", "sku": "", "speech": "Dạ đúng rồi, mình là AI Host của Nhà sách Alpha ạ."}

    monkeypatch.setattr(engine, "_call_provider_json", fake_pj)
    asyncio.run(engine.answer("Lan", "Sách đặc biệt 12 nói về gì?"))
    assert "KỊCH BẢN WHITELIST / FAQ KHỚP NHẤT" in seen_u[0]
    assert "wl_12" in seen_u[0]
    assert seen_mt[0] == 560

    # API endpoint /api/faq/sync-sheet
    async def fake_sync(url, replace=False, timeout_sec=15.0):
        return engine.import_faq_csv(csv_text, replace=replace)

    monkeypatch.setattr(engine, "sync_faq_from_google_sheet", fake_sync)
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)
    r = client.post("/api/faq/sync-sheet", json={"sheet_url": "https://docs.google.com/spreadsheets/d/abc123456789012345678/edit", "replace": False})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["total"] == 26


def test_shopee_shop_sync_bag_variants_and_openapi_signing(tmp_path: Path, monkeypatch):
    import time
    from fastapi.testclient import TestClient
    import server as brain_server
    from shopee_reader import ShopeeShopClient

    # 1) ShopeeShopClient HMAC-SHA256 signing & OAuth URL
    sc = ShopeeShopClient(
        partner_id="2001234",
        partner_key="secret_partner_key_xyz",
        shop_id="889900",
        access_token="tok_abc",
        refresh_token="ref_xyz",
        expires_at=time.time() + 7200,
    )
    auth_url = sc.build_auth_url("http://127.0.0.1:8090/api/shopee/oauth-callback", ts=1700000000)
    assert "partner_id=2001234" in auth_url
    assert "timestamp=1700000000" in auth_url
    assert f"sign={sc.sign_public(sc.AUTH_PARTNER_PATH, 1700000000)}" in auth_url
    assert len(sc.sign_shop(sc.ITEM_BASE_INFO_PATH, 1700000000)) == 64

    # 2) Non-destructive catalog merge: preserves deep web fields, updates sale/models/stock, allows variant price guardrail
    data_dir = tmp_path / "shop_sync_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv")
    engine.upsert_catalog({
        "code": "S01",
        "name": "Những Kẻ Xuất Chúng - Outliers",
        "price": 159000,
        "promo_price": 112000,
        "voucher_discount": 20000,
        "aliases": ["Outliers"],
        "author": "Malcolm Gladwell",
        "full_description": "Nội dung sâu đã cào từ shop.alphabooks.vn.",
        "key_points": ["Quy tắc 10.000 giờ"],
    })

    stats = engine.merge_shopee_items([
        {
            "shopee_item_id": "99887766",
            "name": "Sách Những Kẻ Xuất Chúng - Outliers (Tái bản mới)",
            "price": 159000,
            "promo_price": 105000,
            "promo_label": "Flash Sale",
            "stock_qty": 8,
            "is_pinned": True,
            "models": [
                {"name": "Bìa mềm", "price": 159000, "promo_price": 105000, "stock_qty": 8},
                {"name": "Bìa cứng giới hạn", "price": 249000, "promo_price": 189000, "stock_qty": 0},
            ],
        },
        {
            "shopee_item_id": "11223344",
            "name": "Sách Tư Duy Chiến Lược Thực Chiến",
            "price": 180000,
            "promo_price": 135000,
            "stock_qty": 0,
            "stock": "hết hàng",
        },
    ], source="shopee_chrome")

    assert stats["matched"] == 1
    assert stats["added"] == 1
    assert stats["out_of_stock"] == 1
    assert stats["pinned_code"] == "S01"

    s01 = engine._find_product_by_sku("S01")
    assert s01 is not None
    assert s01["promo_price"] == 105000
    assert s01["voucher_price"] == 85000
    assert s01["author"] == "Malcolm Gladwell"
    assert "shop.alphabooks.vn" in s01["full_description"]
    assert len(s01["models"]) == 2

    sh01 = engine._find_product_by_sku("SH01")
    assert sh01 is not None
    assert sh01["stock"] == "hết hàng"

    lines = engine._format_product_lines(engine.catalog)
    assert "Flash Sale" in lines
    assert "phân loại: Bìa mềm 105k, Bìa cứng giới hạn 189k hết" in lines
    assert "[HẾT HÀNG]" in lines

    # Variant price 189k passes guardrail; hallucinated 55k blocked
    _, g_ok = engine.verify_price_guardrail("Bản bìa cứng mã S01 đang có giá 189 nghìn ạ!", "S01")
    assert g_ok is False
    _, g_bad = engine.verify_price_guardrail("Mã S01 giảm sốc chỉ còn 55 nghìn thôi ạ!", "S01")
    assert g_bad is True

    # 3) FastAPI endpoints: /api/shopee/sync-bag, /api/shopee/config (masked), /api/shopee/auth-url, /api/shopee/sync-api
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_bag = client.post("/api/shopee/sync-bag", json={
        "items": [
            {"name": "Những Kẻ Xuất Chúng Outliers", "price": 159000, "promo_price": 109000, "stock_qty": 5, "is_pinned": True}
        ],
        "auto_pin": True,
    })
    assert r_bag.status_code == 200
    assert r_bag.json()["matched"] == 1
    assert brain_server._state["pinned_sku"] == "S01"

    r_cfg = client.post("/api/shopee/config", json={
        "partner_id": "2001234",
        "partner_key": "super_secret_shopee_key_9999",
        "shop_id": "889900",
        "auto_sync_enabled": True,
        "sync_interval_sec": 120,
    })
    assert r_cfg.status_code == 200
    cfg_j = r_cfg.json()
    assert cfg_j["has_partner_key"] is True
    assert "super_secret" not in cfg_j["partner_key_masked"]

    r_auth = client.post("/api/shopee/auth-url")
    assert r_auth.status_code == 200
    assert "partner.shopeemobile.com/api/v2/shop/auth_partner" in r_auth.json()["auth_url"]

    async def fake_snapshot(self, session_id="", max_items=100):
        return {
            "items": [
                {"shopee_item_id": "99887766", "name": "Những Kẻ Xuất Chúng - Outliers", "price": 159000, "promo_price": 99000, "promo_label": "Flash Sale", "stock_qty": 12, "is_pinned": False}
            ],
            "vouchers": [{"code": "ALPHALIVE20", "discount_amount": 20000}],
            "token_refreshed": False,
            "tokens": {},
        }

    monkeypatch.setattr(ShopeeShopClient, "fetch_live_shop_snapshot", fake_snapshot)
    r_sync = client.post("/api/shopee/sync-api")
    assert r_sync.status_code == 200
    assert r_sync.json()["matched"] == 1
    assert r_sync.json()["vouchers_count"] == 1
    assert engine._find_product_by_sku("S01")["promo_price"] == 99000


def test_hardware_profiler_tiers_and_api(tmp_path: Path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    import server as brain_server
    from hardware_profile import apply_hardware_profile, select_hardware_profile

    p_high = select_hardware_profile({"has_nvidia": True, "gpu_name": "RTX 4060 Ti", "vram_mb": 16384, "ram_gb": 32.0, "driver_version": "572.16", "disk_free_gb": 100.0, "tools": {"ffmpeg": True, "obs": True}})
    assert p_high["tier"] == "high" and p_high["batch_size"] == 16 and p_high["max_clips"] == 10 and p_high["torch_cuda_tag"] == "cu128"

    p_mid = select_hardware_profile({"has_nvidia": True, "gpu_name": "RTX 4060", "vram_mb": 8192, "ram_gb": 16.0, "driver_version": "560.94", "disk_free_gb": 80.0, "tools": {"ffmpeg": True, "obs": True}})
    assert p_mid["tier"] == "mid" and p_mid["batch_size"] == 8 and p_mid["max_clips"] == 6 and p_mid["torch_cuda_tag"] == "cu124"

    p_entry = select_hardware_profile({"has_nvidia": True, "gpu_name": "RTX 3050", "vram_mb": 6144, "ram_gb": 12.0, "driver_version": "555.0", "disk_free_gb": 50.0, "tools": {"ffmpeg": True, "obs": True}})
    assert p_entry["tier"] == "entry" and p_entry["batch_size"] == 4 and p_entry["fps"] == 20 and p_entry["max_clips"] == 3

    p_cpu = select_hardware_profile({"has_nvidia": False, "gpu_name": "Intel UHD", "vram_mb": 0, "ram_gb": 16.0, "disk_free_gb": 50.0, "tools": {"ffmpeg": False, "obs": False}})
    assert p_cpu["tier"] == "cpu_only" and p_cpu["can_run_musetalk"] is False and len(p_cpu["warnings"]) >= 2

    # Apply to isolated fake project root
    (tmp_path / "livetalking").mkdir()
    (tmp_path / "livetalking" / "config.yaml").write_text("fps: 25\nbatch_size: 16\n", encoding="utf-8")
    (tmp_path / "livetalking" / "motion_pool.json").write_text(
        json.dumps({"auto_cycle": True, "clips": [{"id": c, "enabled": True} for c in ("shop_host", "shop_host_active", "act_point_cart", "act_wave", "act_nod_listen", "act_two_hands", "act_count_points")]}),
        encoding="utf-8",
    )
    applied = apply_hardware_profile(tmp_path, specs={"has_nvidia": True, "gpu_name": "RTX 3050", "vram_mb": 6144, "ram_gb": 16.0, "disk_free_gb": 80.0, "tools": {"ffmpeg": True, "obs": True}})
    assert applied["profile"]["tier"] == "entry"
    cfg_txt = (tmp_path / "livetalking" / "config.yaml").read_text(encoding="utf-8")
    assert "batch_size: 4" in cfg_txt and "fps: 20" in cfg_txt
    mp = json.loads((tmp_path / "livetalking" / "motion_pool.json").read_text(encoding="utf-8"))
    assert sum(1 for c in mp["clips"] if c["enabled"]) == 3

    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)
    r_hw = client.get("/api/system/hardware")
    assert r_hw.status_code == 200
    assert r_hw.json()["ok"] is True
    assert "tier" in r_hw.json()["profile"]


def test_claude_builtin_mcp_server_and_multi_tts_providers(tmp_path: Path, monkeypatch):
    import importlib.util
    import io
    import json
    import sys
    import types
    import wave
    from fastapi.testclient import TestClient
    import server as brain_server
    from mcp_server import MCP_TOOLS, handle_mcp_jsonrpc

    # 1) Official Anthropic Claude built-in LLM runtime resolution
    data_dir = tmp_path / "mcp_data"
    data_dir.mkdir()
    engine = QAEngine(
        data_dir=data_dir,
        unanswered_csv=tmp_path / "un.csv",
        llm_provider="claude",
        llm_api_key="sk-ant-test-key",
    )
    engine.upsert_catalog({"code": "S16", "name": "Phi Lý Trí", "price": 169000, "promo_price": 119000})
    assert "claude" in engine.all_valid_provider_ids()
    rt = engine._resolve_provider_runtime("claude", engine.llm_api_key, "")
    assert rt is not None
    assert rt["base_url"] == "https://api.anthropic.com/v1"
    assert rt["protocol"] == "anthropic_messages"
    assert rt["model"] == "claude-haiku-4-5"
    assert rt["api_key"] == "sk-ant-test-key"

    # 2) MCP JSON-RPC 2.0 HTTP endpoint + Bearer Token guard + 10 tools
    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    client = TestClient(brain_server.app)

    r_cfg = client.get("/api/mcp/config")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["tools_count"] == 10
    assert len(MCP_TOOLS) == 10
    assert "alpha-books-ai-live" in r_cfg.json()["stdio_config"]["mcpServers"]

    r_init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_init.status_code == 200
    assert r_init.json()["result"]["serverInfo"]["name"] == "alpha-books-ai-live"

    r_list = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r_list.status_code == 200
    assert len(r_list.json()["result"]["tools"]) == 10

    r_search = client.post("/mcp", json={
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "search_books", "arguments": {"query": "S16"}},
    })
    assert r_search.status_code == 200
    payload_txt = r_search.json()["result"]["content"][0]["text"]
    assert "Phi Lý Trí" in payload_txt

    r_pin = client.post("/mcp", json={
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "pin_flash_sale", "arguments": {"sku": "S16", "duration_sec": 180}},
    })
    assert r_pin.status_code == 200
    assert "S16" in r_pin.json()["result"]["content"][0]["text"]

    r_sw = client.post("/mcp", json={
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "switch_tts_provider", "arguments": {"provider": "edge", "voice_id": "vi-VN-HoaiMyNeural"}},
    })
    assert r_sw.status_code == 200
    assert "edge" in r_sw.json()["result"]["content"][0]["text"]

    # Enable Bearer token -> reject unauthorized, accept matching header
    r_tok = client.post("/api/mcp/config", json={"enabled": True, "token": "mcp-secret-token-888"})
    assert r_tok.status_code == 200 and r_tok.json()["has_token"] is True
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 6, "method": "ping"}).status_code == 401
    r_ok = client.post(
        "/mcp",
        headers={"Authorization": "Bearer mcp-secret-token-888"},
        json={"jsonrpc": "2.0", "id": 6, "method": "ping"},
    )
    assert r_ok.status_code == 200 and r_ok.json()["result"] == {}

    # 3) Brain Multi-TTS proxy endpoints + tts-server syntax check (+ direct adapter tests when numpy is available)
    r_vp = client.get("/api/voices/providers")
    assert r_vp.status_code == 200
    vp_provs = r_vp.json()["providers"]
    for p_name in ("edge", "minimax", "vbee", "openai_tts"):
        assert p_name in vp_provs

    for p_name, vid in (("edge", "vi-VN-HoaiMyNeural"), ("minimax", "Vietnamese_female_1_v1"), ("vbee", "hn_female_ngochuyen_full_48k-fhg"), ("openai_tts", "nova")):
        r_sv = client.post("/api/voices/provider", json={"provider": p_name, "activate": True, "voice_id": vid})
        assert r_sv.status_code == 200 and r_sv.json()["engine"] == p_name
        r_pv = client.post("/api/voices/preview", json={"mode": p_name, "voice": vid, "text": "Xin chào"})
        assert r_pv.status_code == 200 and r_pv.headers["content-type"].startswith("audio/wav")

    tts_path = BRAIN_DIR.parent / "tts-server" / "server.py"
    compile(tts_path.read_text(encoding="utf-8"), str(tts_path), "exec")

    if importlib.util.find_spec("numpy") and importlib.util.find_spec("soundfile") and importlib.util.find_spec("scipy"):
        fake_vieneu_mod = types.ModuleType("vieneu")
        fake_vieneu_mod.Vieneu = object
        monkeypatch.setitem(sys.modules, "vieneu", fake_vieneu_mod)

        spec = importlib.util.spec_from_file_location("tts_multi_test_mod", tts_path)
        tts_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tts_mod)
        monkeypatch.setattr(tts_mod, "VOICE_CONFIG_PATH", tmp_path / "voice_config.json")
        monkeypatch.setattr(tts_mod, "LOG_DIR", tmp_path / "tts_logs")
        tts_mod._audio_fx_cfg["loudnorm_enabled"] = False

        raw_pcm = b"\x10\x01\xf0\xfe" * 80
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(raw_pcm)
        wav_bytes = wav_buf.getvalue()

        class _FakeResp:
            def __init__(self, status_code=200, content=b"", json_data=None, ctype="application/json"):
                self.status_code = status_code
                self.content = content
                self._json = json_data
                self.headers = {"content-type": ctype}
                self.text = json.dumps(json_data) if json_data is not None else ""

            def json(self):
                return self._json

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        class _FakeClient:
            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, **kw):
                if "t2a_v2" in url:
                    return _FakeResp(json_data={"base_resp": {"status_code": 0}, "data": {"audio": raw_pcm.hex()}})
                if "vbee" in url:
                    return _FakeResp(json_data={"result": {"audio_link": "https://cdn.vbee.test/out.wav"}})
                if "audio/speech" in url:
                    return _FakeResp(content=wav_bytes, ctype="audio/wav")
                return _FakeResp(status_code=404)

            def get(self, url, **kw):
                if "cdn.vbee.test" in url:
                    return _FakeResp(content=wav_bytes, ctype="audio/wav")
                return _FakeResp(status_code=404)

        monkeypatch.setattr(tts_mod.httpx, "Client", _FakeClient)
        assert len(tts_mod._minimax_pcm_bytes("Xin chào", {"api_key": "mm-key", "voice_id": "v1", "model": "speech-02-turbo"})) == len(raw_pcm)
        assert len(tts_mod._vbee_pcm_bytes("Xin chào", {"api_key": "vb-key", "app_id": "app1", "voice_id": "hn1"})) == len(raw_pcm)
        assert len(tts_mod._openai_tts_pcm_bytes("Xin chào", {"api_key": "oa-key", "voice_id": "nova", "model": "gpt-4o-mini-tts"})) == len(raw_pcm)

        tts_client = TestClient(tts_mod.app)
        r_save = tts_client.post("/voice/provider", json={
            "provider": "minimax",
            "activate": True,
            "api_key": "mm-super-secret-999",
            "voice_id": "Vietnamese_female_1_v1",
            "model": "speech-02-turbo",
        })
        assert r_save.status_code == 200 and r_save.json()["engine"] == "minimax"
        assert tts_mod._effective_engine() == "minimax"
        r_get = tts_client.get("/voice/providers")
        assert r_get.status_code == 200 and r_get.json()["providers"]["minimax"]["has_key"] is True
        assert "super-secret" not in r_get.json()["providers"]["minimax"]["api_key_masked"]

        r_edge = tts_client.post("/voice/provider", json={"provider": "edge", "activate": True, "voice_id": "vi-VN-HoaiMyNeural"})
        assert r_edge.status_code == 200 and tts_mod._effective_engine() == "edge"


def test_web_ai_director_bridge_queue_guardrails_and_timeout_fallback(tmp_path: Path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    import server as brain_server

    # 1) Extension manifest & scripts present and valid MV3
    ext_dir = BRAIN_DIR.parent / "llm-web-bridge"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    hosts = " ".join(manifest["host_permissions"])
    for domain in ("gemini.google.com", "chatgpt.com", "claude.ai", "chat.deepseek.com"):
        assert domain in hosts
    assert (ext_dir / "adapters.js").is_file() and (ext_dir / "content.js").is_file() and (ext_dir / "background.js").is_file()

    # 2) Isolated engine (no API key!) in web_bridge mode
    data_dir = tmp_path / "wb_data"
    data_dir.mkdir()
    engine = QAEngine(data_dir=data_dir, unanswered_csv=tmp_path / "un.csv", llm_provider="none", llm_api_key="")
    engine.upsert_catalog({"code": "S01", "name": "Những Kẻ Xuất Chúng - Outliers", "price": 159000, "promo_price": 112000})
    engine.upsert_catalog({"code": "S16", "name": "Phi Lý Trí", "price": 169000, "promo_price": 119000})

    monkeypatch.setattr(brain_server, "qa_engine", engine)
    monkeypatch.setattr(brain_server, "DRY_RUN", True)
    monkeypatch.setattr(brain_server, "WEB_DIRECTOR_TIMEOUT_SEC", 2.0)
    brain_server._director_queue.clear()
    brain_server._state["director_prefetching"] = False
    brain_server._state["pinned_sku"] = ""
    brain_server._web_director_state.update({
        "job": None, "event": None, "result": None, "last_poll_at": 0.0,
        "last_provider": "", "last_error": "", "completed_count": 0,
    })

    client = TestClient(brain_server.app)

    # Switch director_source to web_bridge
    r_dir = client.post("/api/director", json={
        "auto_director_enabled": True,
        "director_source": "web_bridge",
        "idle_pause_sec": 4.0,
        "director_hint": "nhấn mạnh sách tâm lý",
    })
    assert r_dir.status_code == 200 and r_dir.json()["director_source"] == "web_bridge"
    assert brain_server._director_can_run() is True

    # Polling with no pending job marks bridge online
    r_poll0 = client.get("/api/director/web-job?provider=claude-web")
    assert r_poll0.status_code == 200 and r_poll0.json()["has_job"] is False
    st_wb = client.get("/api/director/web-status").json()
    assert st_wb["online"] is True and st_wb["last_provider"] == "claude-web" and st_wb["extension_installed_ok"] is True

    # 3) Full async cycle: _prefetch_director_block creates job -> extension polls & posts JSON (with hallucinated price + banned word) -> guardrails clean & enqueue!
    async def _run_bridge_roundtrip():
        task = asyncio.create_task(brain_server._prefetch_director_block(force_clear=True))
        await asyncio.sleep(0.05)
        polled = brain_server.poll_web_director_job(provider="gemini-web")
        assert polled["has_job"] is True
        assert "Alpha Books" in polled["prompt"]
        raw_reply = json.dumps({
            "segments": [
                {"type": "book", "sku": "S16", "speech": "Cuốn Phi Lý Trí kết bạn Zalo chỉ 50 nghìn ạ."},
                {"type": "story", "sku": "", "speech": "Trời hôm nay mát mẻ ngồi đọc sách thì hết ý cả nhà ơi."},
            ]
        }, ensure_ascii=False)
        sub = brain_server.submit_web_director_result(brain_server.WebDirectorResultInput(
            job_id=polled["job_id"],
            raw_text=f"```json\n{raw_reply}\n```",
            provider="gemini-web",
        ))
        assert sub["ok"] is True and sub["segments_count"] == 2
        return await task

    res_ok = asyncio.run(_run_bridge_roundtrip())
    assert res_ok["ok"] is True
    assert len(brain_server._director_queue) == 2
    first_seg = brain_server._director_queue[0]
    assert first_seg["provider"] == "web:gemini-web"
    assert first_seg["price_guarded"] is True  # hallucinated 50k caught!
    assert "zalo" not in first_seg["speech"].lower()  # compliance filter enforced!

    # 4) Timeout fallback test: when no web tab answers within timeout, falls back cleanly without crashing
    monkeypatch.setattr(brain_server, "WEB_DIRECTOR_TIMEOUT_SEC", 0.15)
    brain_server._director_queue.clear()
    res_to = asyncio.run(brain_server._prefetch_director_block(force_clear=True))
    assert res_to["ok"] is False and res_to["error"] == "web_bridge_timeout"
    assert "web_bridge_timeout" in brain_server._state["director_last_error"]
    # Restore default source so other tests remain untouched
    brain_server._state["director_source"] = "api"
