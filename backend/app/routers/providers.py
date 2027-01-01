from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..config import FORBIDDEN_PAYG_URLS
from ..db import db_session, now_ms
from ..providers.base import ModelConfig, ProviderConfig, ProviderError
from ..providers.openai_compat import normalize_base_url
from ..providers.registry import get_adapter
from ..secrets import (
    delete_api_key,
    get_api_key,
    get_secret_backend_name,
    mask_api_key,
    set_api_key,
)

router = APIRouter(prefix="/api/providers", tags=["providers"])


class ProviderCreate(BaseModel):
    name: str
    protocol: str = "openai"
    baseUrl: str
    apiKey: str | None = None
    isStepPlan: bool = False
    enabled: bool = True


class ProviderUpdate(BaseModel):
    name: str | None = None
    protocol: str | None = None
    baseUrl: str | None = None
    apiKey: str | None = None
    clearApiKey: bool = False
    enabled: bool | None = None


class ModelCreate(BaseModel):
    modelId: str
    displayName: str
    contextWindow: int = 128000
    maxOutputTokens: int = 8192
    supportsVision: bool = False
    supportsReasoning: bool = False
    reasoningEfforts: list[str] = []
    supportsStream: bool = True


class ModelUpdate(BaseModel):
    modelId: str | None = None
    displayName: str | None = None
    contextWindow: int | None = None
    maxOutputTokens: int | None = None
    supportsVision: bool | None = None
    supportsReasoning: bool | None = None
    reasoningEfforts: list[str] | None = None
    supportsStream: bool | None = None


class TestConnectionBody(BaseModel):
    baseUrl: str | None = None
    apiKey: str | None = None
    modelId: str | None = None


def _check_not_payg(is_step_plan: bool, base_url: str) -> None:
    if not is_step_plan:
        return
    norm = normalize_base_url(base_url).lower()
    if any(norm == u.rstrip("/").lower() for u in FORBIDDEN_PAYG_URLS):
        raise HTTPException(
            status_code=400,
            detail="Step Plan 供应商不允许配置为普通按量付费地址（/v1），请使用 /step_plan/v1。",
        )


def _serialize_provider(row, model_rows) -> dict[str, Any]:
    key = get_api_key(row["id"])
    return {
        "id": row["id"],
        "name": row["name"],
        "protocol": row["protocol"],
        "baseUrl": row["base_url"],
        "isStepPlan": bool(row["is_step_plan"]),
        "enabled": bool(row["enabled"]),
        "hasApiKey": bool(key),
        "maskedApiKey": mask_api_key(key),
        "secretStorage": get_secret_backend_name(),
        "models": [
            {
                "id": m["id"],
                "providerId": m["provider_id"],
                "modelId": m["model_id"],
                "displayName": m["display_name"],
                "contextWindow": m["context_window"],
                "maxOutputTokens": m["max_output_tokens"],
                "supportsVision": bool(m["supports_vision"]),
                "supportsReasoning": bool(m["supports_reasoning"]),
                "reasoningEfforts": json.loads(m["reasoning_efforts_json"] or "[]"),
                "supportsStream": bool(m["supports_stream"]),
                "isDefault": bool(m["is_default"]),
            }
            for m in model_rows
        ],
    }


@router.get("")
def list_providers() -> dict[str, Any]:
    with db_session() as conn:
        prows = conn.execute("SELECT * FROM providers ORDER BY is_step_plan DESC, created_at ASC").fetchall()
        mrows = conn.execute("SELECT * FROM models ORDER BY is_default DESC, display_name ASC").fetchall()
        by_provider: dict[str, list] = {}
        for m in mrows:
            by_provider.setdefault(m["provider_id"], []).append(m)
        return {
            "providers": [_serialize_provider(p, by_provider.get(p["id"], [])) for p in prows],
            "secretStorage": get_secret_backend_name(),
        }


@router.post("")
def create_provider(body: ProviderCreate) -> dict[str, Any]:
    name = body.name.strip()
    base_url = normalize_base_url(body.baseUrl)
    if not name or not base_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="请填写有效的供应商名称与 http(s) Base URL")
    _check_not_payg(body.isStepPlan, base_url)

    pid = f"prov-{uuid.uuid4().hex[:8]}"
    ts = now_ms()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO providers(id, name, protocol, base_url, is_step_plan, allow_fallback, enabled, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (pid, name, body.protocol.strip() or "openai", base_url, int(body.isStepPlan), int(body.enabled), ts, ts),
        )
        if body.apiKey and body.apiKey.strip():
            set_api_key(pid, body.apiKey.strip())
        prow = conn.execute("SELECT * FROM providers WHERE id = ?", (pid,)).fetchone()
        return _serialize_provider(prow, [])


@router.patch("/{provider_id}")
def update_provider(provider_id: str, body: ProviderUpdate) -> dict[str, Any]:
    with db_session() as conn:
        prow = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not prow:
            raise HTTPException(status_code=404, detail="供应商不存在")

        name = body.name.strip() if body.name is not None else prow["name"]
        protocol = body.protocol.strip() if body.protocol is not None else prow["protocol"]
        base_url = normalize_base_url(body.baseUrl) if body.baseUrl is not None else prow["base_url"]
        enabled = int(body.enabled) if body.enabled is not None else prow["enabled"]

        if not name or not base_url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="无效的名称或 Base URL")
        _check_not_payg(bool(prow["is_step_plan"]), base_url)

        conn.execute(
            """
            UPDATE providers SET name = ?, protocol = ?, base_url = ?, enabled = ?, updated_at = ?
            WHERE id = ?
            """,
            (name, protocol, base_url, enabled, now_ms(), provider_id),
        )
        if body.clearApiKey:
            delete_api_key(provider_id)
        elif body.apiKey is not None and body.apiKey.strip():
            set_api_key(provider_id, body.apiKey.strip())

        updated = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        mrows = conn.execute("SELECT * FROM models WHERE provider_id = ?", (provider_id,)).fetchall()
        return _serialize_provider(updated, mrows)


@router.delete("/{provider_id}")
def delete_provider(provider_id: str) -> dict[str, Any]:
    if provider_id == "stepfun-step-plan":
        raise HTTPException(status_code=400, detail="默认的阶跃星辰 Step Plan 供应商不可删除")
    with db_session() as conn:
        cur = conn.execute("DELETE FROM providers WHERE id = ?", (provider_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="供应商不存在")
    delete_api_key(provider_id)
    return {"ok": True}


@router.post("/{provider_id}/models")
def create_model(provider_id: str, body: ModelCreate) -> dict[str, Any]:
    model_id = body.modelId.strip()
    display_name = body.displayName.strip() or model_id
    if not model_id:
        raise HTTPException(status_code=400, detail="模型 ID 不能为空")
    with db_session() as conn:
        prow = conn.execute("SELECT id FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not prow:
            raise HTTPException(status_code=404, detail="供应商不存在")
        row_id = f"{provider_id}::{model_id}::{uuid.uuid4().hex[:6]}"
        conn.execute(
            """
            INSERT INTO models
            (id, provider_id, model_id, display_name, context_window, max_output_tokens,
             supports_vision, supports_reasoning, reasoning_efforts_json, supports_stream, is_default)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                row_id,
                provider_id,
                model_id,
                display_name,
                max(2048, body.contextWindow),
                max(256, body.maxOutputTokens),
                int(body.supportsVision),
                int(body.supportsReasoning),
                json.dumps(body.reasoningEfforts),
                int(body.supportsStream),
            ),
        )
        return {
            "id": row_id,
            "providerId": provider_id,
            "modelId": model_id,
            "displayName": display_name,
            "contextWindow": max(2048, body.contextWindow),
            "maxOutputTokens": max(256, body.maxOutputTokens),
            "supportsVision": body.supportsVision,
            "supportsReasoning": body.supportsReasoning,
            "reasoningEfforts": body.reasoningEfforts,
            "supportsStream": body.supportsStream,
            "isDefault": False,
        }


@router.patch("/models/{model_row_id}")
def update_model(model_row_id: str, body: ModelUpdate) -> dict[str, Any]:
    with db_session() as conn:
        m = conn.execute("SELECT * FROM models WHERE id = ?", (model_row_id,)).fetchone()
        if not m:
            raise HTTPException(status_code=404, detail="模型不存在")
        model_id = body.modelId.strip() if body.modelId is not None else m["model_id"]
        display_name = body.displayName.strip() if body.displayName is not None else m["display_name"]
        ctx = max(2048, body.contextWindow) if body.contextWindow is not None else m["context_window"]
        max_out = max(256, body.maxOutputTokens) if body.maxOutputTokens is not None else m["max_output_tokens"]
        vision = int(body.supportsVision) if body.supportsVision is not None else m["supports_vision"]
        reasoning = int(body.supportsReasoning) if body.supportsReasoning is not None else m["supports_reasoning"]
        efforts = (
            json.dumps(body.reasoningEfforts)
            if body.reasoningEfforts is not None
            else m["reasoning_efforts_json"]
        )
        stream = int(body.supportsStream) if body.supportsStream is not None else m["supports_stream"]
        conn.execute(
            """
            UPDATE models
            SET model_id = ?, display_name = ?, context_window = ?, max_output_tokens = ?,
                supports_vision = ?, supports_reasoning = ?, reasoning_efforts_json = ?, supports_stream = ?
            WHERE id = ?
            """,
            (model_id, display_name, ctx, max_out, vision, reasoning, efforts, stream, model_row_id),
        )
        return {"ok": True, "id": model_row_id}


@router.delete("/models/{model_row_id}")
def delete_model(model_row_id: str) -> dict[str, Any]:
    if model_row_id == "stepfun-step-plan::step-5":
        raise HTTPException(status_code=400, detail="默认的 Step 5 模型不可删除")
    with db_session() as conn:
        cur = conn.execute("DELETE FROM models WHERE id = ?", (model_row_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="模型不存在")
        return {"ok": True}


@router.post("/{provider_id}/test")
async def test_provider_connection(
    provider_id: str, body: TestConnectionBody | None = None
) -> dict[str, Any]:
    with db_session() as conn:
        prow = conn.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)).fetchone()
        if not prow:
            raise HTTPException(status_code=404, detail="供应商不存在")
        mrows = conn.execute("SELECT * FROM models WHERE provider_id = ? ORDER BY is_default DESC", (provider_id,)).fetchall()

    base_url = normalize_base_url(body.baseUrl) if (body and body.baseUrl) else prow["base_url"]
    api_key = (body.apiKey.strip() if (body and body.apiKey and body.apiKey.strip()) else None) or get_api_key(provider_id) or ""

    prov_cfg = ProviderConfig(
        id=prow["id"],
        name=prow["name"],
        protocol=prow["protocol"],
        base_url=base_url,
        api_key=api_key,
        is_step_plan=bool(prow["is_step_plan"]),
        allow_fallback=bool(prow["allow_fallback"]),
        timeout_sec=25,
    )
    model_cfg = None
    target_mid = (body.modelId if body else None) or (mrows[0]["model_id"] if mrows else "step-5")
    model_cfg = ModelConfig(
        id=target_mid,
        provider_id=prow["id"],
        model_id=target_mid,
        display_name=target_mid,
        context_window=128000,
        max_output_tokens=16,
        supports_vision=False,
        supports_reasoning=False,
        supports_stream=False,
    )

    try:
        adapter = get_adapter(prov_cfg.protocol)
        return await adapter.test_connection(prov_cfg, model_cfg)
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code or 400, detail=exc.to_dict()) from exc
