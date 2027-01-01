from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz  # PyMuPDF
import httpx
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config as app_config
from app import secrets as app_secrets
from app.db import db_session, init_db
from app.files import link_local_file, relink_local_file
from app.logging_setup import get_logger, setup_logging
from app.main import app
from app.providers.base import ProviderConfig, ProviderError
from app.providers.openai_compat import OpenAICompatAdapter, validate_step_plan_endpoint


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("STEPCHAT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("STEPCHAT_DISABLE_KEYRING", "1")
    monkeypatch.setattr(app_config, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(app_config, "LOCAL_CONFIG_FILE", cfg_dir / "local.json")
    monkeypatch.setattr(app_secrets, "FALLBACK_FILE", cfg_dir / ".secrets.json")

    paths = app_config.get_data_paths(data_dir)
    setup_logging(paths.logs_dir)
    init_db(paths.db_file)

    with TestClient(app) as client:
        yield client, paths, tmp_path


def _create_two_column_paper_pdf(path: Path) -> bytes:
    """生成一份真实双栏布局的光学论文测试 PDF。"""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # 顶部通栏标题
    page.insert_text((72, 60), "Metasurface Polarimetric Imaging Forward Model", fontsize=15)
    # 左栏（严格位于左半页 x: 45..275）
    page.insert_textbox(fitz.Rect(45, 120, 275, 150), "1. Introduction", fontsize=12)
    page.insert_textbox(fitz.Rect(45, 155, 275, 210), "LEFT_COL_FIRST_PARAGRAPH metasurface Jones matrix analysis.", fontsize=10)
    page.insert_textbox(fitz.Rect(45, 215, 275, 270), "LEFT_COL_SECOND_PARAGRAPH Stokes vector reconstruction.", fontsize=10)
    # 右栏（严格位于右半页 x: 320..550）
    page.insert_textbox(fitz.Rect(320, 120, 550, 150), "2. Method", fontsize=12)
    page.insert_textbox(fitz.Rect(320, 155, 550, 210), "RIGHT_COL_FIRST_PARAGRAPH compressed sensing solver.", fontsize=10)
    page.insert_textbox(fitz.Rect(320, 215, 550, 270), "RIGHT_COL_SECOND_PARAGRAPH Fourier optics diffraction.", fontsize=10)

    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((60, 80), "3. Experimental Results", fontsize=12)
    page2.insert_text((60, 120), "Page two measured PSNR is 34.8 dB at 532 nm.", fontsize=10)

    raw = doc.tobytes()
    doc.close()
    path.write_bytes(raw)
    return raw


class _FakeStreamResponse:
    def __init__(self, status_code: int, lines: list[str] | None = None, body: str = ""):
        self.status_code = status_code
        self.headers = {"content-type": "text/event-stream"} if status_code == 200 else {"content-type": "application/json"}
        self._lines = lines or []
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def aread(self) -> bytes:
        return self._body.encode("utf-8")

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


def test_step_plan_blocks_payg_fallback(isolated_env):
    client, _, _ = isolated_env
    # 1) 路由层拦截将 Step Plan 改成普通按量付费地址
    res = client.patch(
        "/api/providers/stepfun-step-plan",
        json={"baseUrl": "https://api.stepfun.com/v1"},
    )
    assert res.status_code == 400
    assert "普通按量付费" in res.text

    # 2) 适配层双重保险拦截
    with pytest.raises(ProviderError) as exc_info:
        validate_step_plan_endpoint(
            ProviderConfig(
                id="stepfun-step-plan",
                name="Step Plan",
                protocol="openai",
                base_url="https://api.stepfun.com/v1",
                api_key="sk-secret-test-1234567890",
                is_step_plan=True,
            )
        )
    assert exc_info.value.kind == "payg_blocked"


def test_api_key_security_and_log_redaction(isolated_env):
    client, paths, _ = isolated_env
    secret_key = "sk-stepplan-super-secret-token-987654321"
    r = client.patch("/api/providers/stepfun-step-plan", json={"apiKey": secret_key})
    assert r.status_code == 200
    body = r.json()
    assert body["hasApiKey"] is True
    assert secret_key not in json.dumps(body)
    assert "****" in body["maskedApiKey"]

    # 写入日志验证敏感信息被脱敏
    get_logger().warning("Testing header Authorization: Bearer %s and key %s", secret_key, secret_key)
    log_text = (paths.logs_dir / "stepchat.log").read_text(encoding="utf-8")
    assert secret_key not in log_text
    assert "***REDACTED***" in log_text


def test_mock_step5_stream_thinking_multi_turn_branch_and_errors(isolated_env):
    client, _, _ = isolated_env
    client.patch("/api/providers/stepfun-step-plan", json={"apiKey": "sk-mock-valid-key-0001"})

    captured_payloads: list[dict] = []

    def fake_stream(self, method, url, headers=None, json=None, **kwargs):
        captured_payloads.append(json)
        chunks = [
            'data: {"choices":[{"delta":{"reasoning_content":"先分析偏振琼斯矩阵的推导步骤。"}}]}',
            'data: {"choices":[{"delta":{"content":"根据偏振光学，$E_{out} = J E_{in}$。"}}]}',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":120,"completion_tokens":45,"prompt_tokens_details":{"cached_tokens":30}}}',
            "data: [DONE]",
        ]
        return _FakeStreamResponse(200, lines=chunks)

    with patch.object(httpx.AsyncClient, "stream", fake_stream):
        # 第 1 轮：新建对话 + 流式输出 + 深度思考 + 用量统计
        r1 = client.post(
            "/api/chat/send",
            json={
                "content": "请推导超表面琼斯矩阵",
                "thinking": True,
                "reasoningEffort": "high",
            },
        )
        assert r1.status_code == 200
        assert "event: thinking_delta" in r1.text
        assert "event: text_delta" in r1.text
        assert "event: usage" in r1.text
        assert captured_payloads[-1]["model"] == "step-5"
        assert captured_payloads[-1]["reasoning_effort"] == "high"

        sessions = client.get("/api/sessions").json()
        assert len(sessions) == 1
        sid = sessions[0]["id"]

        # 第 2 轮：验证多轮上下文携带第 1 轮历史
        r2 = client.post(
            "/api/chat/send",
            json={"sessionId": sid, "content": "请进一步给出圆偏振基下的表达"},
        )
        assert r2.status_code == 200
        msgs_sent = captured_payloads[-1]["messages"]
        assert any("超表面琼斯矩阵" in str(m.get("content", "")) for m in msgs_sent)
        assert any("E_{out} = J E_{in}" in str(m.get("content", "")) for m in msgs_sent)

        # 验证思考过程与正文分离、真实 Token 记录在 SQLite
        detail = client.get(f"/api/sessions/{sid}").json()
        assistants = [m for m in detail["messages"] if m["role"] == "assistant"]
        assert len(assistants) == 2
        assert assistants[0]["blocks"][0]["type"] == "thinking"
        assert assistants[0]["blocks"][1]["type"] == "text"
        assert assistants[0]["usage"]["cachedTokens"] == 30
        assert assistants[0]["usage"]["estimated"] is False

        # 重新生成产生兄弟分支 & 切换分支
        r3 = client.post(
            "/api/chat/regenerate",
            json={"sessionId": sid, "messageId": assistants[1]["id"]},
        )
        assert r3.status_code == 200
        detail2 = client.get(f"/api/sessions/{sid}").json()
        assert len([m for m in detail2["messages"] if m["role"] == "assistant"]) == 3
        sw = client.post(
            f"/api/sessions/{sid}/select-version",
            json={"messageId": assistants[1]["id"]},
        )
        assert sw.status_code == 200

        # 验证用量统计 API
        usage = client.get("/api/usage").json()
        assert usage["today"]["requests"] == 3
        assert usage["today"]["cachedTokens"] == 90
        assert usage["stepPlanQuota"]["officialApiAvailable"] is False

    # 模拟 401 / 429 / 超时错误分类
    def fake_401(self, method, url, **kwargs):
        return _FakeStreamResponse(401, body='{"error":{"message":"Invalid API key"}}')

    with patch.object(httpx.AsyncClient, "stream", fake_401):
        r401 = client.post("/api/chat/send", json={"sessionId": sid, "content": "测试 401"})
        assert '"kind": "auth"' in r401.text

    def fake_429(self, method, url, **kwargs):
        return _FakeStreamResponse(429, body='{"error":{"message":"Rate limit reached"}}')

    with patch.object(httpx.AsyncClient, "stream", fake_429):
        r429 = client.post("/api/chat/send", json={"sessionId": sid, "content": "测试 429"})
        assert '"kind": "rate_limit"' in r429.text

    def fake_timeout(self, method, url, **kwargs):
        raise httpx.ReadTimeout("timed out")

    with patch.object(httpx.AsyncClient, "stream", fake_timeout):
        rt = client.post("/api/chat/send", json={"sessionId": sid, "content": "测试超时"})
        assert '"kind": "timeout"' in rt.text


def test_two_column_pdf_dedup_zotero_link_cache_and_safe_delete(isolated_env):
    client, paths, tmp_path = isolated_env
    pdf_file = tmp_path / "optics_paper.pdf"
    pdf_bytes = _create_two_column_paper_pdf(pdf_file)

    # 1) 上传 PDF 并校验双栏阅读顺序 + 页码
    up1 = client.post(
        "/api/files/upload",
        files={"files": ("optics_paper.pdf", pdf_bytes, "application/pdf")},
    )
    assert up1.status_code == 200
    att1 = up1.json()["files"][0]
    assert att1["pageCount"] == 2
    assert att1["parseStatus"] == "ready"
    assert att1["deduplicated"] is False

    pages = client.get(f"/api/files/{att1['id']}/pages").json()["pages"]
    p1_text = pages[0]["text"]
    assert p1_text.index("LEFT_COL_SECOND_PARAGRAPH") < p1_text.index("RIGHT_COL_FIRST_PARAGRAPH")
    assert "34.8 dB" in pages[1]["text"]

    # 2) 重复上传相同 PDF：触发 SHA-256 去重，磁盘仅 1 份物理文件
    up2 = client.post(
        "/api/files/upload",
        files={"files": ("copy_name.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 200
    att2 = up2.json()["files"][0]
    assert att2["deduplicated"] is True
    assert att2["id"] == att1["id"]
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 1

    # 3) 按需渲染第 1 页 PNG + 清理临时缓存不影响原 PDF 和数据库
    img_res = client.get(f"/api/files/{att1['id']}/page/1/image?dpi=100")
    assert img_res.status_code == 200
    assert img_res.headers["content-type"] == "image/png"
    assert len(list((paths.cache_dir / "pdf_pages").glob("*.png"))) == 1

    clear_res = client.post("/api/storage/clear-cache").json()
    assert clear_res["removedFiles"] >= 1
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 1

    # 4) 两个对话共享同一附件；删除对话 A 不得误删物理 PDF，并校验论文 FTS5 搜索
    client.patch("/api/providers/stepfun-step-plan", json={"apiKey": "sk-mock-valid-key-0002"})

    def fake_ok(self, method, url, **kwargs):
        return _FakeStreamResponse(
            200,
            lines=[
                'data: {"choices":[{"delta":{"content":"见 [optics_paper.pdf p.2]，实测 PSNR 为 34.8 dB。"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ],
        )

    with patch.object(httpx.AsyncClient, "stream", fake_ok):
        client.post(
            "/api/chat/send",
            json={"content": "总结这篇论文 PSNR", "attachments": [{"id": att1["id"], "selectedPages": [2]}]},
        )
        client.post(
            "/api/chat/send",
            json={"content": "第二轮会话再次讨论", "attachments": [{"id": att1["id"], "selectedPages": []}]},
        )

    # 通过论文解析文本中的关键词搜索到对话
    found = client.get("/api/sessions?q=Stokes").json()
    assert len(found) == 2

    s_list = client.get("/api/sessions").json()
    client.delete(f"/api/sessions/{s_list[0]['id']}")
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 1  # 仍被另一个会话引用，绝不误删！

    client.delete(f"/api/sessions/{s_list[1]['id']}")
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 0  # 全部无引用后安全回收！

    # 5) Zotero 本地只读引用模式（模式 B）：不复制原文件、不删除原文件、支持移动后重新关联
    zotero_pdf = tmp_path / "zotero_lib" / "nature_optics.pdf"
    zotero_pdf.parent.mkdir(parents=True, exist_ok=True)
    _create_two_column_paper_pdf(zotero_pdf)

    with db_session() as conn:
        linked = link_local_file(conn, zotero_pdf)
    assert linked["mode"] == "linked"
    assert linked["missing"] is False
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 0  # 不复制至 StepChat 目录

    # 模拟 Zotero 文件被移动
    moved_pdf = tmp_path / "zotero_lib" / "moved_optics.pdf"
    zotero_pdf.rename(moved_pdf)
    meta_missing = client.get(f"/api/files/{linked['id']}").json()
    assert meta_missing["missing"] is True

    with db_session() as conn:
        relinked = relink_local_file(conn, linked["id"], moved_pdf)
    assert relinked["missing"] is False
    assert moved_pdf.exists()


def test_backup_restore_and_data_dir_migration(isolated_env):
    client, paths, tmp_path = isolated_env
    secret_key = "sk-never-in-backup-999999999"
    client.patch("/api/providers/stepfun-step-plan", json={"apiKey": secret_key})

    # 创建一个持久对话
    s_created = client.post("/api/sessions", json={"title": "超表面相控阵推导"}).json()
    sid = s_created["id"]

    # 1) 生成 ZIP 备份并校验不含 API Key
    bk = client.post("/api/backup/create").json()
    assert bk["ok"] is True
    zip_path = paths.backups_dir / bk["filename"]
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert "chat.db" in zf.namelist()
        for name in zf.namelist():
            assert secret_key.encode() not in zf.read(name)

    # 2) 删除对话后从备份安全恢复
    client.delete(f"/api/sessions/{sid}")
    assert client.get("/api/sessions").json() == []

    restored = client.post(
        "/api/backup/restore",
        files={"file": (bk["filename"], zip_path.read_bytes(), "application/zip")},
    )
    assert restored.status_code == 200
    after_restore = client.get("/api/sessions").json()
    assert len(after_restore) == 1
    assert after_restore[0]["title"] == "超表面相控阵推导"

    # 3) 数据目录安全迁移测试（先写入 local.json 指向当前数据目录，再清除环境变量以验证真实迁移）
    app_config.set_data_dir(paths.root)
    os.environ.pop("STEPCHAT_DATA_DIR", None)
    new_dir = tmp_path / "migrated_data"
    mig = client.post("/api/storage/migrate-data-dir", json={"targetDir": str(new_dir)})
    assert mig.status_code == 200
    assert (new_dir / "chat.db").exists()
    conn = sqlite3.connect(str(new_dir / "chat.db"))
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        assert cnt == 1
    finally:
        conn.close()


def test_zotero_snapshot_search_and_readonly_link(isolated_env):
    client, paths, tmp_path = isolated_env
    # 在临时目录构造标准 Zotero 7 数据库与 storage 附件，验证零拷贝只读引用与题录注入
    zdir = tmp_path / "mock_zotero"
    (zdir / "storage" / "ABC12345").mkdir(parents=True, exist_ok=True)
    pdf_path = zdir / "storage" / "ABC12345" / "sci_2021.pdf"
    _create_two_column_paper_pdf(pdf_path)

    zdb = sqlite3.connect(str(zdir / "zotero.sqlite"))
    zdb.executescript(
        """
        CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT, parentCollectionID INTEGER, key TEXT);
        CREATE TABLE deletedCollections (collectionID INTEGER PRIMARY KEY);
        CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
        CREATE TABLE items (itemID INTEGER PRIMARY KEY, key TEXT, dateAdded TEXT, dateModified TEXT);
        CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
        CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INTEGER, contentType TEXT, path TEXT);
        CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
        CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT);
        CREATE TABLE itemCreators (itemID INTEGER, creatorID INTEGER, orderIndex INTEGER);

        INSERT INTO collections VALUES (1, '计算光学', NULL, 'COL1');
        INSERT INTO items VALUES (10, 'PAR10', '2026-01-10 10:00:00', '2026-01-10 10:00:00');
        INSERT INTO items VALUES (11, 'ABC12345', '2026-01-10 10:00:01', '2026-01-10 10:00:01');
        INSERT INTO collectionItems VALUES (1, 10);
        INSERT INTO itemAttachments VALUES (11, 10, 'application/pdf', 'storage:sci_2021.pdf');
        INSERT INTO fields VALUES (1, 'title'), (2, 'date'), (3, 'publicationTitle'), (4, 'DOI');
        INSERT INTO itemDataValues VALUES (1, 'Snapshot Compressive Imaging Review'), (2, '2021-05-01'), (3, 'IEEE SPM'), (4, '10.1109/MSP.2021.123');
        INSERT INTO itemData VALUES (10, 1, 1), (10, 2, 2), (10, 3, 3), (10, 4, 4);
        INSERT INTO creators VALUES (1, 'Xin', 'Yuan');
        INSERT INTO itemCreators VALUES (10, 1, 0);
        """
    )
    zdb.commit()
    zdb.close()

    client.patch("/api/settings", json={"updates": {"zoteroDataDir": str(zdir)}})

    st = client.get("/api/zotero/status").json()
    assert st["valid"] is True
    assert st["pdfCount"] == 1
    assert st["collectionCount"] == 1

    cols = client.get("/api/zotero/collections").json()["collections"]
    assert cols[0]["name"] == "计算光学"

    items = client.get("/api/zotero/items?q=Yuan+2021&collectionId=1").json()["items"]
    assert len(items) == 1
    assert items[0]["title"] == "Snapshot Compressive Imaging Review"
    assert items[0]["authors"] == "Yuan"
    assert items[0]["exists"] is True

    # 一键只读引用：不复制 PDF 到 StepChat attachments/papers，且写入 Zotero 题录元数据
    linked = client.post("/api/zotero/link", json={"attachmentItemIds": [11]})
    assert linked.status_code == 200
    f0 = linked.json()["files"][0]
    assert f0["mode"] == "linked"
    assert f0["zoteroMeta"]["doi"] == "10.1109/MSP.2021.123"
    assert len(list(paths.papers_dir.glob("*.pdf"))) == 0
    assert pdf_path.exists()


def test_web_search_default_on_tool_calling_and_ssrf_guard(isolated_env):
    import asyncio
    from app.providers.base import ProviderConfig, ProviderError
    from app.web_search import resolve_step_search_url, run_fetch_webpage

    client, _, _ = isolated_env

    # 1) 默认开启按需自动联网
    settings = client.get("/api/settings").json()["settings"]
    assert settings["webSearch"] is True

    # 2) Step Plan MCP 端点解析与按量付费拦截
    cn_plan = ProviderConfig(
        id="stepfun-step-plan",
        name="Step Plan",
        protocol="openai",
        base_url="https://api.stepfun.com/step_plan/v1",
        api_key="sk-test",
        is_step_plan=True,
    )
    assert resolve_step_search_url(cn_plan) == "https://api.stepfun.com/step_plan/v1/mcp/web_search/mcp"

    bad_payg = ProviderConfig(
        id="stepfun-step-plan",
        name="Step Plan",
        protocol="openai",
        base_url="https://api.stepfun.com/v1",
        api_key="sk-test",
        is_step_plan=True,
    )
    with pytest.raises(ProviderError) as exc_info:
        resolve_step_search_url(bad_payg)
    assert exc_info.value.kind == "payg_blocked"

    # 3) 网页抓取 SSRF 内网保护
    for bad_url in ("http://127.0.0.1:8765/api/health", "http://localhost/", "http://192.168.1.1/"):
        res = asyncio.run(run_fetch_webpage(bad_url))
        assert res["ok"] is False
        assert "安全限制" in (res["error"] or "")

    # 4) 多轮流式 tool_calls 端到端测试（含 search_start / search_result SSE 与 SQLite 持久化）
    client.patch("/api/providers/stepfun-step-plan", json={"apiKey": "sk-mock-web-search-key"})
    captured_payloads = []
    call_round = {"n": 0}

    def fake_stream(self, method, url, **kwargs):
        captured_payloads.append(kwargs.get("json", {}))
        call_round["n"] += 1
        if call_round["n"] == 1:
            return _FakeStreamResponse(
                200,
                lines=[
                    'data: {"choices":[{"delta":{"reasoning_content":"需要查最新论文进展"},"finish_reason":null}]}',
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_ws_1","type":"function","function":{"name":"web_search","arguments":"{\\"query\\":"}}]},"finish_reason":null}]}',
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"metasurface 2026\\"}"}}]},"finish_reason":null}]}',
                    'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":100,"completion_tokens":20}}',
                    "data: [DONE]",
                ],
            )
        return _FakeStreamResponse(
            200,
            lines=[
                # 模拟上游同轮多次下发累计 usage 快照：必须覆盖取值，不能把 250 重复累加两遍
                'data: {"choices":[{"delta":{"content":"根据最新检索结果 "},"finish_reason":null}],"usage":{"prompt_tokens":250,"completion_tokens":10}}',
                'data: {"choices":[{"delta":{"content":"[Nature Photonics 2026](https://example.org/paper) 显示突破。"},"finish_reason":"stop"}],"usage":{"prompt_tokens":250,"completion_tokens":45}}',
                "data: [DONE]",
            ],
        )

    async def fake_step_search(provider, query, n=8, timeout_sec=25.0):
        assert query == "metasurface 2026"
        return {
            "ok": True,
            "query": query,
            "results": [
                {
                    "title": "Nature Photonics 2026 Metasurface",
                    "url": "https://example.org/paper",
                    "siteName": "example.org",
                    "snippet": "Achromatic metasurface breakthrough.",
                    "publishedAt": "2026-10-01",
                    "position": 1,
                }
            ],
            "text_for_model": "1. [Nature Photonics 2026 Metasurface](https://example.org/paper)",
            "error": None,
        }

    with (
        patch.object(httpx.AsyncClient, "stream", fake_stream),
        patch("app.routers.chat.run_step_web_search", fake_step_search),
    ):
        resp = client.post("/api/chat/send", json={"content": "2026年超表面有什么最新进展"})
        assert resp.status_code == 200
        assert "event: search_start" in resp.text
        assert "event: search_result" in resp.text
        assert "Nature Photonics 2026" in resp.text

    # 第 1 轮传了 tools，第 2 轮把 tool 结果送回模型，且累加了真实用量
    assert len(captured_payloads) == 2
    assert any(t["function"]["name"] == "web_search" for t in captured_payloads[0].get("tools", []))
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "call_ws_1" for m in captured_payloads[1]["messages"])

    sessions = client.get("/api/sessions").json()
    detail = client.get(f"/api/sessions/{sessions[0]['id']}").json()
    asst = [m for m in detail["messages"] if m["role"] == "assistant"][0]
    block_types = [b["type"] for b in asst["blocks"]]
    assert block_types == ["thinking", "search", "text"]
    assert asst["blocks"][1]["query"] == "metasurface 2026"
    assert asst["blocks"][1]["results"][0]["url"] == "https://example.org/paper"
    assert asst["usage"]["promptTokens"] == 350
    assert asst["usage"]["completionTokens"] == 65

    # 5) 手动关闭联网开关（webSearch=False）时不传 tools
    captured_off = []

    def fake_stream_off(self, method, url, **kwargs):
        captured_off.append(kwargs.get("json", {}))
        return _FakeStreamResponse(
            200,
            lines=[
                'data: {"choices":[{"delta":{"content":"纯离线回答"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ],
        )

    with patch.object(httpx.AsyncClient, "stream", fake_stream_off):
        r_off = client.post("/api/chat/send", json={"content": "推导麦克斯韦方程", "webSearch": False})
        assert r_off.status_code == 200
    assert "tools" not in captured_off[0]


def test_storage_optimization_english_pdf_cleaning_and_cross_mode_dedup(isolated_env):
    import pymupdf as fitz
    from app.pdf_parser import cleanup_stale_cache

    client, paths, tmp_path = isolated_env

    # 1) 默认缓存上限为 128 MB，且启用了 SQLite auto_vacuum = INCREMENTAL (2)
    settings = client.get("/api/settings").json()["settings"]
    assert settings["cacheLimitMb"] == 128
    conn = sqlite3.connect(str(paths.db_file))
    try:
        assert int(conn.execute("PRAGMA auto_vacuum;").fetchone()[0]) == 2
    finally:
        conn.close()

    # 2) 构造 4 页含英文断词连字符、重复页眉页脚与 Wiley 下载水印的模拟英文论文（置于 Zotero storage 目录）
    z_pdf = tmp_path / "zotero_root" / "storage" / "ABCD1234" / "lpr_paper.pdf"
    z_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    bodies = [
        "Introduction discusses hyper-\nspectral imaging with meta-\nsurface arrays and full-\nStokes polarimetry.\nVarious techniques from blurring to binarization\nare deployed to generate these structures.",
        "Theory section formulates the Mueller matrix forward model for snapshot compressive sensing.",
        "Experimental setup evaluates spatial resolution and spectral fidelity across visible bands.",
        "Conclusion summarizes broadband polarimetric reconstruc-\ntion performance.",
    ]
    for pno, body_txt in enumerate(bodies, start=1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 40), "Laser & Photonics Reviews, 2026", fontsize=9)
        page.insert_text((50, 120), body_txt, fontsize=11)
        page.insert_text(
            (50, 760),
            "18638899, 0, Downloaded from https://onlinelibrary.wiley.com/doi/10.1002/lpor.2026",
            fontsize=8,
        )
        page.insert_text((50, 800), f"{pno} of 4", fontsize=9)
    doc.save(str(z_pdf))
    doc.close()

    with db_session() as db:
        linked = link_local_file(db, z_pdf)
    assert linked["mode"] == "linked"
    assert linked["zoteroMeta"]["attachmentKey"] == "ABCD1234"
    # 不再生成多余的 data/parsed/*.json 第三份磁盘副本
    assert list(paths.parsed_dir.glob("*.json")) == []

    # 验证英文断词连字符还原 + 跨页重复页眉/页脚/下载水印剔除
    pages = client.get(f"/api/files/{linked['id']}/pages").json()["pages"]
    assert len(pages) == 4
    p1 = pages[0]["text"]
    assert "hyperspectral" in p1
    assert "metasurface" in p1
    assert "binarization are deployed" in p1
    assert "Laser & Photonics Reviews, 2026" not in p1
    assert "Downloaded from https://onlinelibrary.wiley.com" not in p1
    assert "1 of 4" not in p1

    # 3) 跨模式 SHA-256 去重：再拖拽上传相同 PDF 时，直接复用已存在的 Zotero 只读引用，不复制物理文件
    up = client.post(
        "/api/files/upload",
        files={"files": ("lpr_paper.pdf", z_pdf.read_bytes(), "application/pdf")},
    )
    assert up.status_code == 200
    u0 = up.json()["files"][0]
    assert u0["deduplicated"] is True
    assert u0["id"] == linked["id"]
    assert u0["mode"] == "linked"
    assert list(paths.papers_dir.glob("*.pdf")) == []

    # 4) 过期缓存清理：只删超过 7 天的临时渲染图，保留 zotero_snapshot
    old_png = paths.cache_dir / "pdf_pages" / "old_page.png"
    old_png.parent.mkdir(parents=True, exist_ok=True)
    old_png.write_bytes(b"x" * 2048)
    old_ts = os.path.getmtime(old_png) - 10 * 86400
    os.utime(old_png, (old_ts, old_ts))

    snap_file = paths.cache_dir / "zotero_snapshot" / "zotero.sqlite"
    snap_file.parent.mkdir(parents=True, exist_ok=True)
    snap_file.write_bytes(b"sqlite")
    os.utime(snap_file, (old_ts, old_ts))

    freed = cleanup_stale_cache(paths.cache_dir, max_age_days=7, max_bytes=128 * 1024 * 1024)
    assert freed >= 2048
    assert not old_png.exists()
    assert snap_file.exists()


def test_quick_translate_streams_without_mutating_sessions(isolated_env):
    client, _paths, _tmp_path = isolated_env
    client.patch("/api/providers/stepfun-step-plan", json={"apiKey": "sk-mock-valid-key-quick"})
    assert client.get("/api/sessions").json() == []

    captured_payloads = []

    def fake_stream(self, method, url, **kwargs):
        captured_payloads.append(kwargs.get("json") or {})
        return _FakeStreamResponse(
            200,
            lines=[
                'data: {"choices":[{"delta":{"content":"**高光谱的**（adj.）\\n**句中语境**：指多波段连续光谱成像能力。"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ],
        )

    with patch.object(httpx.AsyncClient, "stream", fake_stream):
        res = client.post(
            "/api/chat/quick-translate",
            json={
                "text": "hyperspectral",
                "context": "Spectral modulation-based hyperspectral imaging achieves 4.8 nm resolution.",
                "docName": "Metasurface review.pdf",
                "pageNum": 5,
            },
        )
        assert res.status_code == 200
        assert "event: delta" in res.text
        assert "event: done" in res.text
        assert "高光谱" in res.text

    # 确认没有写入任何会话，且划词速译强制走 low 档推理避免隐式深度思考拖慢
    assert client.get("/api/sessions").json() == []
    assert len(captured_payloads) == 1
    assert captured_payloads[0].get("reasoning_effort") == "low"
    assert captured_payloads[0].get("max_tokens", 999) <= 480


def test_client_watch_sse_keepalive_and_disconnect(isolated_env):
    import app.main as main_mod

    client, _paths, _tmp_path = isolated_env
    main_mod._reset_client_tracker()

    # 1) 建立 SSE 长连接后，活跃客户端为 1，且不再依赖定时心跳
    with client.stream("GET", "/api/client/watch?clientId=tab-edge-1") as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        first_chunk = next(resp.iter_lines())
        assert "retry:" in first_chunk
        assert main_mod._active_client_count() == 1
        assert main_mod._had_client is True
        assert main_mod._empty_since is None

        # 触发关闭信号以便测试内流式生成器立即退出（模拟标签页断开）
        main_mod._shutdown_event.set()

    # 2) 长连接断开后，活跃客户端归 0 并立即开启宽限退出倒计时
    assert main_mod._active_client_count() == 0
    assert main_mod._empty_since is not None

    # 3) 模拟 F5 刷新在宽限期内重新接入，倒计时应立刻取消
    hb = client.post("/api/client/heartbeat", json={"clientId": "tab-edge-2"})
    assert hb.status_code == 200
    assert hb.json()["activeClients"] == 1
    assert main_mod._empty_since is None

    # 4) 模拟点 × 关闭发送 disconnect 信标，倒计时重新启动
    dc = client.post("/api/client/disconnect", json={"clientId": "tab-edge-2"})
    assert dc.status_code == 200
    assert dc.json()["activeClients"] == 0
    assert main_mod._empty_since is not None


def test_pdf_structured_markdown_endpoint(isolated_env):
    """验证 /api/files/{id}/markdown 对宽松行距单栏论文正确合段、识别标题、上标与链接。"""
    import pymupdf as fitz

    client, _paths, tmp_path = isolated_env
    pdf_path = tmp_path / "single_col_wide_spacing.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # 论文主标题（大字号）
    page.insert_text((60, 80), "Light field detection in the age of AI", fontsize=20)
    # 二级标题 Abstract
    page.insert_text((60, 125), "Abstract", fontsize=14)
    # 模拟 2 倍宽松行距的单栏自然段（传统 blocks 容易把每行拆成独立块导致每行空一行）
    lines = [
        "Conventional optical sensing systems face inherent limitations in acquiring high-",
        "dimensional light field information due to system complexity and large data",
        "volumes. Recent advances enable unified encoding and decoding frameworks.",
    ]
    y = 152
    for ln in lines:
        page.insert_text((60, y), ln, fontsize=10)
        y += 22  # 宽松 2.2x 行距
    # 在末行末尾紧贴放置一个小字号偏上的上标引用数字 "15"
    last_w = fitz.get_text_length(lines[-1], fontname="helv", fontsize=10)
    page.insert_text((60 + last_w + 1, 192), "15", fontsize=6.5)
    # 邮箱链接
    page.insert_text((60, 250), "Correspondence: optic@example.edu", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    up = client.post(
        "/api/files/upload",
        files={"files": ("single_col_wide_spacing.pdf", pdf_path.read_bytes(), "application/pdf")},
    )
    assert up.status_code == 200
    att_id = up.json()["files"][0]["id"]

    res = client.get(f"/api/files/{att_id}/markdown")
    assert res.status_code == 200
    body = res.json()
    assert body["structured"] is True
    assert len(body["pages"]) == 1
    blocks = body["pages"][0]["blocks"]

    headings = [b for b in blocks if b["type"] == "heading"]
    assert any("Light field detection" in "".join(r["text"] for r in h["runs"]) and h["level"] == 1 for h in headings)
    assert any("Abstract" in "".join(r["text"] for r in h["runs"]) and h["level"] == 2 for h in headings)

    paras = [b for b in blocks if b["type"] == "paragraph"]
    # 三行宽行距文本应当成功合并为同一个完整自然段，且断词 "high-dimensional" 无缝还原
    joined_para = next(
        (b for b in paras if "Conventional optical sensing" in "".join(r["text"] for r in b["runs"])),
        None,
    )
    assert joined_para is not None
    full_para_text = "".join(r["text"] for r in joined_para["runs"])
    assert "highdimensional" in full_para_text or "high-dimensional" in full_para_text
    assert "unified encoding and decoding frameworks." in full_para_text
    assert any(r.get("sup") and "15" in r["text"] for r in joined_para["runs"])
    assert any(
        r.get("link") == "mailto:optic@example.edu"
        for b in paras
        for r in b["runs"]
    )


def test_zotero_auto_detect_from_profile_prefs_and_default(tmp_path):
    """验证自动探测能精准解析 Zotero profiles.ini + prefs.js 自定义数据目录与默认 ~/Zotero 兜底。"""
    from app.zotero import detect_zotero_dirs

    # 1) 优先读取 profiles.ini -> prefs.js 中的自定义 dataDir 与 baseAttachmentPath
    profile_root = tmp_path / "AppData" / "Zotero" / "Zotero"
    prof_dir = profile_root / "Profiles" / "abc12345.default"
    prof_dir.mkdir(parents=True)
    custom_data = tmp_path / "CustomZoteroLib"
    custom_data.mkdir(parents=True)
    (custom_data / "zotero.sqlite").write_bytes(b"SQLite format 3\x00")
    att_base = tmp_path / "LinkedPdfs"
    att_base.mkdir(parents=True)

    (profile_root / "profiles.ini").write_text(
        "[Profile0]\nName=default\nIsRelative=1\nPath=Profiles/abc12345.default\nDefault=1\n",
        encoding="utf-8",
    )
    escaped_data = str(custom_data).replace("\\", "\\\\")
    escaped_base = str(att_base).replace("\\", "\\\\")
    (prof_dir / "prefs.js").write_text(
        f'user_pref("extensions.zotero.useDataDir", true);\n'
        f'user_pref("extensions.zotero.dataDir", "{escaped_data}");\n'
        f'user_pref("extensions.zotero.baseAttachmentPath", "{escaped_base}");\n',
        encoding="utf-8",
    )

    found_dir, found_base = detect_zotero_dirs(profile_roots=[profile_root], home_dir=tmp_path / "EmptyHome")
    assert Path(found_dir) == custom_data
    assert Path(found_base) == att_base

    # 2) 无 profiles.ini 时自动兜底检测 ~/Zotero/zotero.sqlite
    fake_home = tmp_path / "FakeHome"
    default_z = fake_home / "Zotero"
    default_z.mkdir(parents=True)
    (default_z / "zotero.sqlite").write_bytes(b"SQLite format 3\x00")

    found_dir2, found_base2 = detect_zotero_dirs(profile_roots=[tmp_path / "NonExist"], home_dir=fake_home)
    assert Path(found_dir2) == default_z
    assert found_base2 == ""
