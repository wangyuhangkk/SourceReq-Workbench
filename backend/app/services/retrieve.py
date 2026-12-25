import json
import math
import re
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.models import FileIndex, Module, ProjectMemory, Snapshot
from app.services.git_index import simple_embed


def snapshot_dir(snapshot: Snapshot) -> Path:
    return Path(settings.snapshot_dir) / f"repo-{snapshot.repo_id}-{snapshot.commit_sha[:10]}"


def read_snapshot_file(snapshot: Snapshot, rel: str) -> str:
    path = snapshot_dir(snapshot) / rel
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")


def path_exists(db: Session, snapshot_id: int, rel: str) -> bool:
    return db.query(FileIndex).filter(FileIndex.snapshot_id == snapshot_id, FileIndex.path == rel).first() is not None


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def retrieve(db: Session, project_id: int, snapshot_ids: list[int], query: str, limit: int = 8) -> list[dict]:
    tokens = [t for t in re.findall(r"[\w\u4e00-\u9fff]{2,}", query) if t]
    qvec = simple_embed(query)
    memories = db.query(ProjectMemory).filter(ProjectMemory.project_id == project_id, ProjectMemory.snapshot_id.in_(snapshot_ids)).all()
    scored = []
    for mem in memories:
        text = f"{mem.title} {mem.content} {mem.evidence_path}"
        keyword = sum(1 for t in tokens if t.lower() in text.lower())
        try:
            vec = json.loads(mem.embedding or "[]")
        except json.JSONDecodeError:
            vec = []
        score = keyword * 2 + (cosine(qvec, vec) if vec else 0)
        if score > 0:
            scored.append((score, mem))
    scored.sort(key=lambda x: x[0], reverse=True)
    hits = []
    for score, mem in scored[:limit]:
        hits.append({
            "title": mem.title,
            "content": mem.content[:500],
            "path": mem.evidence_path,
            "kind": mem.kind,
            "score": round(score, 3),
        })
    if not hits:
        modules = db.query(Module).filter(Module.project_id == project_id, Module.snapshot_id.in_(snapshot_ids), Module.ignored.is_(False)).all()
        for mod in modules[:limit]:
            paths = json.loads(mod.evidence_paths or "[]")
            hits.append({
                "title": mod.name,
                "content": mod.responsibility,
                "path": paths[0] if paths else mod.root_path,
                "kind": "module",
                "score": 0,
            })
    return hits


PAGE_SUFFIX = {".vue", ".html", ".htm", ".jsp", ".jsx", ".tsx"}
FRONT_SUFFIX = PAGE_SUFFIX | {".js", ".ts", ".css"}
BACK_SUFFIX = {".java", ".xml", ".yml", ".yaml", ".properties", ".sql"}
SKIP_PATH = ("/node_modules/", "/public/bc/", "/dist/", ".min.js", ".min.css", "/plugins/")
STOP_TOKENS = {
    "页面", "增加", "需求", "功能", "系统", "模块", "进行", "需要", "一个", "这个",
    "png", "jpg", "jpeg", "gif", "webp", "json", "html", "docx", "txt",
    "visible_text", "page_name", "controls", "fields", "notes", "value", "name",
    "待确认", "确认", "根据", "截图", "给出", "明确",
    "可见文字", "页面名称", "未出现", "进一步", "说明", "标注",
}
WEAK_TOKENS = STOP_TOKENS | {
    "展示", "前端", "数据", "信息", "状态", "类型", "显示", "内容", "颜色", "区分",
    "个人", "说明", "可见", "文字", "字段", "控件", "图片", "局部", "卡片",
}


def file_side(path: str) -> str:
    low = path.lower().replace("\\", "/")
    suffix = Path(low).suffix
    if suffix in FRONT_SUFFIX or "/views/" in low or "/pages/" in low or low.endswith("_ui") or "/ui/" in low:
        return "前端"
    if suffix in BACK_SUFFIX or "/src/main/java/" in low:
        return "后端"
    return "其他"


def query_tokens(query: str) -> list[str]:
    tokens = []
    seen = set()
    for raw in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", query or ""):
        parts = [raw]
        if re.fullmatch(r"[\u4e00-\u9fff]+", raw) and len(raw) > 3:
            parts.extend(raw[i:i + 2] for i in range(len(raw) - 1))
            parts.extend(raw[i:i + 3] for i in range(len(raw) - 2))
        for part in parts:
            if part in STOP_TOKENS or part in seen:
                continue
            if re.fullmatch(r"[A-Za-z0-9_]+", part) and not re.search(r"[A-Za-z]", part):
                continue
            seen.add(part)
            tokens.append(part)
    return tokens


def distinctive_tokens(query: str) -> list[str]:
    tokens = [token for token in query_tokens(query) if token not in WEAK_TOKENS and len(token) >= 2]
    return tokens or query_tokens(query)


def title_short_tokens(query: str) -> set[str]:
    title = (query or "").strip().split()[0] if query else ""
    shorts = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", title):
        index = 0
        while index + 1 < len(run):
            shorts.add(run[index:index + 2])
            index += 2
        if len(run) % 2 == 1:
            shorts.add(run[-2:])
    return {token for token in shorts if token not in WEAK_TOKENS}


def strong_tokens(query: str) -> list[str]:
    keys = distinctive_tokens(query)
    shorts = title_short_tokens(query)
    tokens = [token for token in keys if len(token) >= 3 or re.search(r"[A-Za-z]", token) or token in shorts]
    return tokens or keys


def skip_design_path(path: str) -> bool:
    low = "/" + path.lower().replace("\\", "/")
    return any(mark in low for mark in SKIP_PATH)


def page_excerpt(text: str, query: str = "") -> str:
    keys = distinctive_tokens(query)
    lines = []
    for index, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        token_hit = any(token.lower() in stripped.lower() for token in keys)
        if token_hit or any(mark in stripped for mark in ("<title>", "@click", "methods:", "function", "url =", "url:", "$message", "errorMessage")):
            lines.append(f"{index}: {stripped[:160]}")
        if len(lines) >= 40:
            break
    return "\n".join(lines) or text[:1200]


def retrieve_design_files(db: Session, snapshot_ids: list[int], query: str, limit: int = 18) -> list[dict]:
    tokens = query_tokens(query)
    keys = distinctive_tokens(query)
    strong = strong_tokens(query)
    rows = db.query(FileIndex, Snapshot).join(Snapshot, FileIndex.snapshot_id == Snapshot.id).filter(FileIndex.snapshot_id.in_(snapshot_ids or [-1])).all()
    scored = []
    for row, snap in rows:
        path = row.path.replace("\\", "/")
        if skip_design_path(path) or (row.size or 0) > 400_000:
            continue
        suffix = Path(path).suffix.lower()
        side = file_side(path)
        path_score = sum(8 if token in strong else 3 for token in keys if token.lower() in path.lower())
        excerpt = ""
        text = ""
        content_score = 0
        if suffix in PAGE_SUFFIX or suffix in {".js", ".java", ".xml", ".vue"}:
            text = read_snapshot_file(snap, row.path)
            excerpt = page_excerpt(text, query) if suffix in PAGE_SUFFIX else text[:1200]
            content_score = sum(4 if token in strong else 1 for token in keys if token.lower() in text.lower())
        score = path_score + content_score
        title = ""
        if suffix in PAGE_SUFFIX and text:
            found = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
            title = re.sub(r"\s+", " ", found.group(1)).strip() if found else ""
            if any(token.lower() in f"{path} {title}".lower() for token in strong):
                score += 20
        if suffix in PAGE_SUFFIX:
            strong_hit = any(token.lower() in f"{path} {title} {text}".lower() for token in strong)
            weak_hit = any(token.lower() in f"{path} {title} {text}".lower() for token in keys)
            if not strong_hit and not weak_hit:
                continue
            if not strong_hit:
                score = max(score, 1)
            score += 6
        elif score <= 0:
            weak = sum(1 for token in tokens if token.lower() in path.lower() or (text and token.lower() in text.lower()))
            if weak <= 0:
                continue
            score = weak
        scored.append((score, {
            "path": row.path,
            "side": side,
            "page": suffix in PAGE_SUFFIX,
            "excerpt": excerpt,
            "score": score,
        }))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[:limit]]
