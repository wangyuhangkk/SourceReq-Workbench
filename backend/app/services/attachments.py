import json
import re
import uuid
from pathlib import Path

from docx import Document
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Project, Requirement, RequirementAttachment
from app.services.model_runtime import chat_json, resolve_model

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
TEXT_TYPES = {".txt", ".md", ".json", ".csv"}
DOC_TYPES = {".docx"}
ALLOWED = set(IMAGE_TYPES) | TEXT_TYPES | DOC_TYPES
MAX_FILES = 8
MAX_BYTES = 8 * 1024 * 1024


def attachment_path(row: RequirementAttachment) -> Path:
    return Path(settings.attachment_dir) / str(row.requirement_id) / row.stored_name


def safe_filename(name: str) -> str:
    cleaned = Path(name or "attachment").name
    cleaned = re.sub(r"[^\w.\u4e00-\u9fff-]+", "_", cleaned).strip("._")
    return cleaned or "attachment"


def kind_of(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGE_TYPES:
        return "image"
    if suffix in TEXT_TYPES or suffix in DOC_TYPES:
        return "text"
    return ""


def save_upload(db: Session, req: Requirement, filename: str, content_type: str, data: bytes) -> RequirementAttachment:
    original = safe_filename(filename)
    suffix = Path(original).suffix.lower()
    if suffix not in ALLOWED:
        raise ValueError("只支持图片、文本和 Word 附件")
    if not data:
        raise ValueError("附件内容为空")
    if len(data) > MAX_BYTES:
        raise ValueError("单个附件不能超过 8MB")
    count = db.query(RequirementAttachment).filter(RequirementAttachment.requirement_id == req.id).count()
    if count >= MAX_FILES:
        raise ValueError("每个需求最多 8 个附件")
    stored = f"{uuid.uuid4().hex}{suffix}"
    folder = Path(settings.attachment_dir) / str(req.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / stored).write_bytes(data)
    row = RequirementAttachment(
        requirement_id=req.id,
        project_id=req.project_id,
        filename=original,
        content_type=content_type or IMAGE_TYPES.get(suffix, "application/octet-stream"),
        size=len(data),
        stored_name=stored,
        kind=kind_of(original),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _read_text_file(path: Path, suffix: str) -> str:
    if suffix in TEXT_TYPES:
        return path.read_text(encoding="utf-8", errors="ignore")[:8000]
    if suffix == ".docx":
        doc = Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs if p.text).strip()[:8000]
    return ""


def extract_attachments(db: Session, req: Requirement, job_id: int | None = None) -> str:
    project = db.get(Project, req.project_id)
    resolved = resolve_model(db, project)
    rows = db.query(RequirementAttachment).filter(RequirementAttachment.requirement_id == req.id).all()
    chunks = []
    for row in rows:
        path = attachment_path(row)
        if not path.exists():
            row.extracted_text = "附件文件缺失"
            chunks.append(f"{row.filename}：附件文件缺失")
            continue
        suffix = Path(row.filename).suffix.lower()
        if row.kind == "text":
            text = _read_text_file(path, suffix) or "文本附件没有可读内容"
            row.extracted_text = text
            chunks.append(f"{row.filename}：{text}")
            continue
        if not resolved.get("callable"):
            row.extracted_text = "当前没有可调用模型，图片内容待确认"
            chunks.append(f"{row.filename}：图片内容待确认")
            continue
        if project and not project.code_egress_allowed and resolved.get("allow_code_egress") and not project.egress_confirmed:
            row.extracted_text = "项目要求资料不出域，图片未发送给外部模型"
            chunks.append(f"{row.filename}：图片未识别")
            continue
        mime = IMAGE_TYPES.get(suffix, row.content_type or "image/png")
        parsed = chat_json(
            db,
            project,
            "attachment",
            "你只根据图片里看得见的内容提取信息。输出 JSON。看不清的字段写待确认，不要猜测文件路径或模块名。",
            "请识别这张需求截图或说明图。输出 visible_text, page_name, controls, fields, notes。",
            job_id,
            images=[(mime, path.read_bytes())],
        )
        if not parsed:
            row.extracted_text = "图片未能识别"
            chunks.append(f"{row.filename}：图片未能识别")
            continue
        row.extracted_text = readable_extracted_text(json.dumps(parsed, ensure_ascii=False))
        chunks.append(f"{row.filename}：{row.extracted_text}")
    db.commit()
    return "\n".join(chunks)


def readable_extracted_text(raw: str) -> str:
    text = (raw or "").strip()
    if not text.startswith("{"):
        return text
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(data, dict):
        return text
    lines = []
    visible = data.get("visible_text")
    if isinstance(visible, list):
        visible = "；".join(str(item) for item in visible if item)
    if visible:
        lines.append(f"可见文字：{visible}")
    if data.get("page_name"):
        lines.append(f"页面：{data.get('page_name')}")
    controls = data.get("controls") or []
    if controls:
        control_bits = []
        for item in controls:
            if isinstance(item, dict):
                text = item.get("text") or item.get("name") or ""
                kind = item.get("type") or ""
                control_bits.append(" ".join(part for part in (str(text), str(kind)) if part and part != "待确认") or "待确认")
            elif item:
                control_bits.append(str(item))
        lines.append("控件：" + "；".join(control_bits))
    fields = data.get("fields") or []
    field_bits = []
    for field in fields:
        if isinstance(field, dict):
            name = field.get("name") or field.get("text") or ""
            value = field.get("value") or ""
            field_bits.append("：".join(str(part) for part in (name, value) if part))
        elif field:
            field_bits.append(str(field))
    if field_bits:
        lines.append("字段：" + "；".join(item for item in field_bits if item))
    notes = data.get("notes")
    if isinstance(notes, list):
        notes = "；".join(str(item) for item in notes if item)
    if notes:
        lines.append(f"说明：{notes}")
    return "\n".join(lines) or text


def attachment_query_text(raw: str) -> str:
    lines = []
    for line in readable_extracted_text(raw).splitlines():
        if line.startswith("说明："):
            continue
        lines.append(line)
    return "\n".join(lines)


def attachment_brief(row: RequirementAttachment) -> dict:
    return {
        "id": row.id,
        "filename": row.filename,
        "content_type": row.content_type,
        "size": row.size,
        "kind": row.kind,
        "extracted_text": readable_extracted_text(row.extracted_text or ""),
    }
