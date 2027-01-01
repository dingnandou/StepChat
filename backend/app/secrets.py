from __future__ import annotations

import json
import os
from pathlib import Path

from .config import CONFIG_DIR, PROJECT_ROOT

SERVICE_NAME = "StepChat"
FALLBACK_FILE = CONFIG_DIR / ".secrets.json"

try:
    import keyring  # type: ignore
    from keyring.errors import KeyringError  # type: ignore
except Exception:  # pragma: no cover
    keyring = None
    KeyringError = Exception


def mask_api_key(key: str | None) -> str:
    if not key:
        return ""
    stripped = key.strip()
    if len(stripped) <= 8:
        return "*" * len(stripped)
    return f"{stripped[:4]}{'*' * 8}{stripped[-4:]}"


def _read_dotenv_key(provider_id: str) -> str | None:
    # 仅支持从环境变量或本地 .env 读取回退 Key（优先环境变量）
    env_candidates = []
    if provider_id == "stepfun-step-plan":
        env_candidates.extend(["STEPCHAT_STEP_PLAN_API_KEY", "STEP_API_KEY"])
    env_candidates.append(f"STEPCHAT_KEY_{provider_id.upper().replace('-', '_')}")

    for var in env_candidates:
        val = os.environ.get(var, "").strip()
        if val:
            return val

    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k in env_candidates and v:
                    return v
        except Exception:
            pass
    return None


def _read_fallback() -> dict[str, str]:
    if not FALLBACK_FILE.exists():
        return {}
    try:
        data = json.loads(FALLBACK_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_fallback(data: dict[str, str]) -> None:
    FALLBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FALLBACK_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(FALLBACK_FILE)
    try:
        os.chmod(FALLBACK_FILE, 0o600)
    except Exception:
        pass


def get_secret_backend_name() -> str:
    if os.environ.get("STEPCHAT_DISABLE_KEYRING") == "1":
        return "local_file"
    if keyring is None:
        return "local_file"
    try:
        backend = keyring.get_keyring()
        name = backend.__class__.__name__.lower()
        if "fail" in name or "null" in name:
            return "local_file"
        return "windows_credential_manager"
    except Exception:
        return "local_file"


def get_api_key(provider_id: str) -> str | None:
    if os.environ.get("STEPCHAT_DISABLE_KEYRING") != "1" and keyring is not None:
        try:
            val = keyring.get_password(SERVICE_NAME, provider_id)
            if val:
                return val.strip()
        except Exception:
            pass

    fallback = _read_fallback()
    if provider_id in fallback and fallback[provider_id]:
        return str(fallback[provider_id]).strip()

    return _read_dotenv_key(provider_id)


def set_api_key(provider_id: str, api_key: str) -> str:
    cleaned = api_key.strip()
    if not cleaned:
        delete_api_key(provider_id)
        return "deleted"

    if os.environ.get("STEPCHAT_DISABLE_KEYRING") != "1" and keyring is not None:
        try:
            backend = keyring.get_keyring()
            if "fail" not in backend.__class__.__name__.lower():
                keyring.set_password(SERVICE_NAME, provider_id, cleaned)
                # 同步清理 fallback，避免明文双份留存
                fallback = _read_fallback()
                if provider_id in fallback:
                    fallback.pop(provider_id, None)
                    _write_fallback(fallback)
                return "windows_credential_manager"
        except Exception:
            pass

    fallback = _read_fallback()
    fallback[provider_id] = cleaned
    _write_fallback(fallback)
    return "local_file"


def delete_api_key(provider_id: str) -> None:
    if os.environ.get("STEPCHAT_DISABLE_KEYRING") != "1" and keyring is not None:
        try:
            keyring.delete_password(SERVICE_NAME, provider_id)
        except Exception:
            pass

    fallback = _read_fallback()
    if provider_id in fallback:
        fallback.pop(provider_id, None)
        _write_fallback(fallback)
