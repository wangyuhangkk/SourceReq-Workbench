import json
import os
import sqlite3
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import ModelCallLog, ModelConfig, Project
from app.security import decrypt_secret


def _cursor_model_from_state() -> str:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return ""
    db_path = Path(appdata) / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    if not db_path.exists():
        return ""
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        rows = conn.execute("SELECT key, value FROM ItemTable").fetchall()
        conn.close()
    except sqlite3.Error:
        return ""
    for key, value in rows:
        text = value.decode("utf-8", errors="ignore") if isinstance(value, bytes) else str(value)
        if "model" in str(key).lower() and "grok" in text.lower():
            if "4.7" in text or "Grok" in text:
                return "Grok 4.7"
    return ""


def launch_model_name() -> tuple[str, str]:
    tool = (settings.req_launch_tool or os.environ.get("REQ_LAUNCH_TOOL") or "").strip()
    model = (settings.req_launch_model or os.environ.get("REQ_LAUNCH_MODEL") or "").strip()
    if not model and tool.lower() == "cursor":
        model = _cursor_model_from_state()
    if not tool and model:
        tool = "ai-tool"
    return tool, model


def ensure_launch_model(db: Session) -> None:
    tool, model = launch_model_name()
    if not model:
        return
    exists = db.query(ModelConfig).filter(ModelConfig.model_name == model).first()
    if exists:
        return
    db.add(ModelConfig(
        name=model,
        provider="openai-compatible",
        base_url="",
        model_name=model,
        api_key_enc="",
        allow_code_egress=True,
        enabled=True,
        is_default=False,
    ))
    db.commit()


def callable_config(cfg: ModelConfig | None) -> bool:
    if not cfg or not cfg.enabled:
        return False
    return bool(cfg.base_url and cfg.model_name and cfg.api_key_enc)


def resolve_model(db: Session, project: Project | None) -> dict:
    tool, launch_name = launch_model_name()
    source = "未配置"
    cfg = None
    if project and project.model_config_id:
        cfg = db.get(ModelConfig, project.model_config_id)
        if cfg:
            source = "项目指定"
    if cfg is None and launch_name:
        cfg = (
            db.query(ModelConfig)
            .filter(ModelConfig.model_name == launch_name, ModelConfig.enabled.is_(True))
            .order_by(ModelConfig.id.desc())
            .first()
        )
        if cfg and not callable_config(cfg):
            cfg = None
        elif cfg:
            source = tool or "ai-tool"
    if cfg is None:
        cfg = db.query(ModelConfig).filter(ModelConfig.is_default.is_(True), ModelConfig.enabled.is_(True)).first()
        if cfg:
            source = "系统默认"
    if cfg is None and settings.model_base_url and settings.model_name:
        return {
            "config_id": None,
            "name": settings.model_name,
            "model_name": settings.model_name,
            "base_url": settings.model_base_url,
            "api_key": settings.model_api_key,
            "timeout_sec": 60,
            "allow_code_egress": True,
            "source": "环境变量",
            "callable": bool(settings.model_api_key),
            "launch_tool": tool,
            "launch_model": launch_name,
            "needs_egress_confirm": False,
        }
    needs_confirm = False
    if project and cfg and (not project.code_egress_allowed) and cfg.allow_code_egress and not project.egress_confirmed:
        needs_confirm = True
    return {
        "config_id": cfg.id if cfg else None,
        "name": cfg.name if cfg else (launch_name or ""),
        "model_name": cfg.model_name if cfg else (launch_name or ""),
        "base_url": cfg.base_url if cfg else "",
        "api_key": decrypt_secret(cfg.api_key_enc) if cfg and cfg.api_key_enc else "",
        "timeout_sec": cfg.timeout_sec if cfg else 60,
        "allow_code_egress": cfg.allow_code_egress if cfg else True,
        "source": source if cfg else ("待补齐" if launch_name else "未配置"),
        "callable": callable_config(cfg) and not needs_confirm,
        "launch_tool": tool,
        "launch_model": launch_name,
        "needs_egress_confirm": needs_confirm,
        "prefill_name": launch_name if launch_name and not callable_config(cfg) else "",
    }


def chat_json(db: Session, project: Project | None, purpose: str, system: str, user: str, job_id: int | None = None, images: list[tuple[str, bytes]] | None = None) -> dict | None:
    content = _chat(db, project, purpose, system, user, job_id, images=images, json_mode=True)
    if not content:
        return None
    try:
        return json.loads(_json_text(content))
    except json.JSONDecodeError:
        return None


def _json_text(content: str) -> str:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
        if text.endswith("```"):
            text = text[:-3].strip()
    return text


def chat_text(db: Session, project: Project | None, purpose: str, system: str, user: str, job_id: int | None = None, images: list[tuple[str, bytes]] | None = None) -> str | None:
    return _chat(db, project, purpose, system, user, job_id, images=images, json_mode=False)


def _chat(db: Session, project: Project | None, purpose: str, system: str, user: str, job_id: int | None, images: list[tuple[str, bytes]] | None, json_mode: bool) -> str | None:
    import base64

    resolved = resolve_model(db, project)
    if not resolved["callable"]:
        return None
    if project and not project.code_egress_allowed and resolved["allow_code_egress"] and not project.egress_confirmed:
        return None
    url = resolved["base_url"].rstrip("/") + "/chat/completions"
    user_content: str | list = user
    if images:
        user_content = [{"type": "text", "text": user}]
        for mime, raw in images:
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"},
            })
    payload = {
        "model": resolved["model_name"],
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {resolved['api_key']}", "Content-Type": "application/json"}
    ok = False
    detail = ""
    content = None
    try:
        with httpx.Client(timeout=resolved["timeout_sec"]) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            if json_mode:
                json.loads(_json_text(content))
                content = _json_text(content)
            ok = True
    except Exception as exc:  # noqa: BLE001
        detail = str(exc)[:500]
        content = None
    db.add(ModelCallLog(
        project_id=project.id if project else None,
        job_id=job_id,
        model_name=resolved["model_name"],
        source=resolved["source"],
        egress=bool(resolved["allow_code_egress"]),
        purpose=purpose,
        ok=ok,
        detail=detail,
    ))
    db.commit()
    return content if ok else None
