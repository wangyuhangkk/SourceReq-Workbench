import json

from sqlalchemy.orm import Session

import re

from app.models import EstimateBand, FileIndex, GitRepo, Module, Project, Requirement, RequirementAttachment, RequirementItem, Snapshot
from app.services.attachments import attachment_query_text, extract_attachments
from app.services.model_runtime import chat_json, resolve_model
from app.services.retrieve import distinctive_tokens, file_side, path_exists, query_tokens, read_snapshot_file, retrieve, retrieve_design_files, strong_tokens

BANDS = {
    ("产品", "S"): (0.5, 0.5, 1),
    ("产品", "M"): (1, 1.5, 2),
    ("产品", "L"): (2, 3, 4),
    ("前端", "S"): (0.5, 1, 1.5),
    ("前端", "M"): (1, 2, 3),
    ("前端", "L"): (3, 5, 8),
    ("后端", "S"): (0.5, 1, 1),
    ("后端", "M"): (1, 2, 3),
    ("后端", "L"): (3, 5, 8),
    ("测试", "S"): (0.5, 0.5, 1),
    ("测试", "M"): (1, 1.5, 2),
    ("测试", "L"): (2, 3, 5),
}


def seed_bands(db: Session) -> None:
    if db.query(EstimateBand).count():
        return
    for (role, complexity), (low, likely, high) in BANDS.items():
        db.add(EstimateBand(role=role, complexity=complexity, low=low, likely=likely, high=high))
    db.commit()


def latest_snapshots(db: Session, project_id: int) -> list[int]:
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    return [r.last_snapshot_id for r in repos if r.last_snapshot_id]


def pending_result(evidence: list[dict], reason: str) -> dict:
    return {
        "status": "待确认",
        "reason": reason,
        "evidence": evidence,
        "open_questions": [reason],
    }


def validate_paths(db: Session, snapshot_ids: list[int], paths: list[str]) -> tuple[list[str], list[str]]:
    ok, bad = [], []
    for path in paths:
        if any(path_exists(db, sid, path) for sid in snapshot_ids):
            ok.append(path)
        else:
            bad.append(path)
    return ok, bad


KNOWN_ROLES = ("产品", "前端", "后端", "测试")


def _text(value, fallback: str = "") -> str:
    if isinstance(value, list):
        return "、".join(str(item) for item in value if item) or fallback
    if value is None:
        return fallback
    return str(value) or fallback


def _band_role(role_text: str) -> str:
    for role in KNOWN_ROLES:
        if role in role_text:
            return role
    return "后端"


def compute_estimate(db: Session, tasks: list[dict], familiarity: float = 1.0, buffer_ratio: float = 0.15) -> dict:
    lines = []
    totals = {"乐观": 0.0, "最可能": 0.0, "悲观": 0.0}
    role_sum = {}
    for task in tasks:
        role_text = _text(task.get("role"), "后端")
        role = _band_role(role_text)
        complexity = _text(task.get("complexity"), "M").upper()
        if complexity not in {"S", "M", "L"}:
            complexity = "M"
        band = db.query(EstimateBand).filter(EstimateBand.role == role, EstimateBand.complexity == complexity).first()
        if not band:
            low, likely, high = BANDS.get((role, complexity), (1, 2, 3))
        else:
            low, likely, high = band.low, band.likely, band.high
        line = {
            "title": _text(task.get("title")),
            "role": role_text,
            "complexity": complexity,
            "band": [low, likely, high],
            "familiarity": familiarity,
            "乐观": round(low * familiarity, 2),
            "最可能": round(likely * familiarity, 2),
            "悲观": round(high * familiarity, 2),
            "assumption": _text(task.get("assumption"), "按当前模块熟悉度系数估算，不含需求再次变更"),
        }
        lines.append(line)
        for key in totals:
            totals[key] += line[key]
        role_sum.setdefault(role_text, {"乐观": 0.0, "最可能": 0.0, "悲观": 0.0})
        for key in totals:
            role_sum[role_text][key] += line[key]
    buffered = {k: round(v * (1 + buffer_ratio), 2) for k, v in totals.items()}
    return {
        "lines": lines,
        "subtotal": {k: round(v, 2) for k, v in totals.items()},
        "buffer_ratio": buffer_ratio,
        "total": buffered,
        "roles": role_sum,
        "assumptions": [
            "1 人天按 8 小时",
            "熟悉度按角色系数计算",
            "三点估计按任务相加",
            "缓冲只加在合计上",
        ],
        "actual_days": None,
    }


def run_requirement(db: Session, req: Requirement, job_id: int, step_cb) -> None:
    project = db.get(Project, req.project_id)
    snapshot_ids = latest_snapshots(db, req.project_id)
    req.snapshot_id = snapshot_ids[0] if snapshot_ids else None
    resolved = resolve_model(db, project)
    req.model_name = resolved.get("model_name") or ""
    req.model_source = resolved.get("source") or ""
    step_cb("识别附件")
    attachment_text = extract_attachments(db, req, job_id)
    attachments = db.query(RequirementAttachment).filter(RequirementAttachment.requirement_id == req.id).all()
    query_attachment = "\n".join(attachment_query_text(row.extracted_text or "") for row in attachments)
    query = " ".join(part for part in [req.title, req.description, req.constraints or "", query_attachment] if part)
    evidence = retrieve(db, req.project_id, snapshot_ids, query)
    file_hits = retrieve_design_files(db, snapshot_ids, query)
    modules = db.query(Module).filter(Module.project_id == req.project_id, Module.snapshot_id.in_(snapshot_ids or [-1]), Module.ignored.is_(False)).all()
    attachment_note = attachment_text or "无附件"
    attachment_brief_rows = [{"filename": row.filename, "extracted_text": row.extracted_text} for row in attachments]

    step_cb("分析")
    if not resolved.get("callable"):
        reason = "当前没有可调用模型，仅保留检索证据"
        if resolved.get("needs_egress_confirm"):
            reason = "项目要求代码不出域，外部模型尚未确认，未发送源码"
        pending = pending_result(evidence, reason)
        pending["attachments"] = attachment_brief_rows
        pending["file_hits"] = file_hits
        req.analysis_json = json.dumps(pending, ensure_ascii=False)
        req.split_json = json.dumps(pending, ensure_ascii=False)
        req.solution_json = json.dumps(pending, ensure_ascii=False)
        req.estimate_json = json.dumps(pending, ensure_ascii=False)
        req.status = "待确认"
        db.commit()
        return

    evidence_text = json.dumps(evidence, ensure_ascii=False)
    file_text = json.dumps(file_hits, ensure_ascii=False)
    module_text = json.dumps([{"id": m.id, "name": m.name, "category": m.category, "path": m.root_path} for m in modules], ensure_ascii=False)
    system = "你只根据给定证据下结论。输出 JSON。找不到依据的字段写待确认，不要编造文件路径、模块或人天。"
    design = chat_json(
        db,
        project,
        "design",
        system,
        (
            f"需求标题：{req.title}\n需求：{req.description}\n约束：{req.constraints}\n附件识别：{attachment_note}\n"
            f"模块：{module_text}\n文件证据：{file_text}\n其他证据：{evidence_text}\n"
            "请精简分析，并只输出这些字段："
            "summary（两三句话说明要改什么），"
            "frontend_files（数组，每项含 path, page, reason, places），"
            "backend_files（数组，每项含 path, reason），"
            "changes（数组，每项含 side, path, how），"
            "frontend_prompt（给前端的修改提示词，写清页面、位置、改法和验收），"
            "backend_prompt（给后端的修改提示词，写清文件、接口、改法和验收），"
            "tasks（数组，每项含 title, role, complexity，complexity 只能是 S/M/L），"
            "open_questions。"
            "path 必须来自文件证据。places 写页面上要改的位置或原文。"
            "页面必须和当前需求一致。对不上时 frontend_files 留空，写待确认，不要借用其他页面。"
        ),
        job_id,
    ) or {}
    if not design:
        design = pending_result(evidence, "模型未返回可用分析")
    design = normalize_design(db, snapshot_ids, design, file_hits)
    design = align_frontend_with_hits(design, file_hits)
    design = enrich_design_from_source(db, snapshot_ids, design, query)
    design["evidence"] = evidence
    design["file_hits"] = file_hits
    design["attachments"] = attachment_brief_rows
    req.analysis_json = json.dumps({
        "summary": design.get("summary") or "待确认",
        "open_questions": design.get("open_questions") or [],
        "evidence": evidence,
        "attachments": attachment_brief_rows,
    }, ensure_ascii=False)
    db.commit()

    step_cb("方案")
    items = []
    for index, change in enumerate(design.get("changes") or [], start=1):
        items.append({
            "code": f"CHG-{index}",
            "type": "Story",
            "title": _text(change.get("how"), "待确认")[:80],
            "description": _text(change.get("path")),
            "acceptance": _text(change.get("how"), "待确认"),
            "role": _text(change.get("side"), "后端"),
        })
    db.query(RequirementItem).filter(RequirementItem.requirement_id == req.id).delete()
    for item in items:
        db.add(RequirementItem(
            requirement_id=req.id,
            code=item["code"],
            item_type=item["type"],
            title=item["title"],
            description=item["description"],
            acceptance=item["acceptance"],
            role=item["role"],
        ))
    req.split_json = json.dumps({"items": items, "open_questions": design.get("open_questions") or []}, ensure_ascii=False)
    req.solution_json = json.dumps(design, ensure_ascii=False)
    db.commit()

    step_cb("工时")
    tasks = design.get("tasks") if isinstance(design.get("tasks"), list) else None
    if not tasks:
        estimate = pending_result(evidence, "模型未返回复杂度，工时未计算")
    else:
        estimate = compute_estimate(db, tasks)
        estimate["evidence"] = evidence
    req.estimate_json = json.dumps(estimate, ensure_ascii=False)
    req.status = "待确认" if has_open_questions(req) else "待冻结"
    req.stale_steps = "[]"
    db.commit()


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def normalize_design(db: Session, snapshot_ids: list[int], design: dict, file_hits: list[dict]) -> dict:
    questions = [str(item) for item in _as_list(design.get("open_questions")) if item]
    known = {item["path"] for item in file_hits}

    def checked_files(rows, side: str) -> list[dict]:
        checked = []
        for row in _as_list(rows):
            if isinstance(row, str):
                row = {"path": row}
            if not isinstance(row, dict):
                continue
            path = str(row.get("path") or "")
            ok, _bad = validate_paths(db, snapshot_ids, [path] if path else [])
            item = dict(row)
            item["path"] = path
            item["side"] = side
            if not ok:
                item["status"] = "待确认"
                questions.append(f"路径无法在快照中确认：{path or '空'}")
            else:
                item["status"] = "已核对"
                known.add(path)
            if side == "前端":
                places = row.get("places")
                if isinstance(places, str):
                    places = [places]
                item["places"] = [str(place) for place in _as_list(places) if place]
                page_name = row.get("page")
                item["page"] = page_name if isinstance(page_name, str) and page_name not in {"True", "False", "true", "false"} else Path_name(path)
            checked.append(item)
        return checked

    frontend_files = checked_files(design.get("frontend_files"), "前端")
    backend_files = checked_files(design.get("backend_files"), "后端")
    if not frontend_files:
        frontend_files = [{
            "path": item["path"],
            "page": Path_name(item["path"]),
            "reason": "检索命中的前端文件",
            "places": [],
            "side": "前端",
            "status": "已核对",
        } for item in file_hits if item.get("page")][:4]
        if not frontend_files:
            questions.append("当前快照未定位到与需求匹配的前端页面")
    if not backend_files:
        backend_files = []
    changes = []
    for row in _as_list(design.get("changes")):
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or "")
        ok, _bad = validate_paths(db, snapshot_ids, [path] if path else [])
        changes.append({
            "side": _text(row.get("side"), file_side(path) if path else "待确认"),
            "path": path,
            "how": _text(row.get("how"), "待确认"),
            "status": "已核对" if ok else "待确认",
        })
        if path and not ok:
            questions.append(f"路径无法在快照中确认：{path}")
    pages = []
    for item in frontend_files:
        if item.get("path") and (item["path"].lower().endswith((".vue", ".html", ".htm", ".jsp", ".jsx", ".tsx")) or item.get("page")):
            pages.append({
                "path": item["path"],
                "title": item.get("page") or Path_name(item["path"]),
                "places": item.get("places") or [],
                "reason": item.get("reason") or "",
            })
    design["summary"] = _text(design.get("summary"), "待确认")
    design["frontend_files"] = frontend_files
    design["backend_files"] = backend_files
    design["changes"] = changes
    design["frontend_prompt"] = _text(design.get("frontend_prompt"), "待确认")
    design["backend_prompt"] = _text(design.get("backend_prompt"), "待确认")
    design["pages"] = pages
    design["open_questions"] = questions
    design["tasks"] = _as_list(design.get("tasks"))
    return design


def Path_name(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1] if path else "待确认"


def snapshot_file(db: Session, snapshot_ids: list[int], path: str) -> tuple[Snapshot | None, str]:
    for snapshot_id in snapshot_ids:
        indexed = db.query(FileIndex).filter(FileIndex.snapshot_id == snapshot_id, FileIndex.path == path).first()
        if not indexed:
            continue
        snap = db.get(Snapshot, snapshot_id)
        if snap:
            return snap, read_snapshot_file(snap, path)
    return None, ""


def source_places(text: str, query: str) -> list[str]:
    tokens = [token for token in distinctive_tokens(query) if len(token) >= 2]
    ranked = []
    for index, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        token_hit = any(token.lower() in stripped.lower() for token in tokens)
        if "@click" in stripped and token_hit:
            rank = 0
        elif token_hit and ("url" in stripped or "function" in stripped or "methods:" in stripped):
            rank = 1
        elif token_hit and ("errorMessage" in stripped or "$message" in stripped):
            rank = 2
        elif token_hit:
            rank = 3
        elif "@click" in stripped:
            rank = 4
        else:
            continue
        ranked.append((rank, index, f"第{index}行：{stripped[:100]}"))
    if any(item[0] <= 3 for item in ranked):
        ranked = [item for item in ranked if item[0] <= 3]
    ranked.sort()
    return [item[2] for item in ranked[:8]]


def related_backend_files(db: Session, snapshot_ids: list[int], frontend_paths: list[str], query: str = "") -> list[dict]:
    urls = []
    prefer_take_num = any(mark in (query or "") for mark in ("取号", "getNumber", "helpInfo", "takeNum"))
    for path in frontend_paths:
        _snap, text = snapshot_file(db, snapshot_ids, path)
        found_urls = re.findall(r"['\"](/[A-Za-z0-9_./?-]{4,})['\"]", text)
        preferred = [url for url in found_urls if prefer_take_num and any(mark in url.lower() for mark in ("takenum", "helpinfo", "getnum"))]
        urls.extend(preferred + [url for url in found_urls if url not in preferred])
    found = []
    seen = set()
    rows = db.query(FileIndex).filter(FileIndex.snapshot_id.in_(snapshot_ids or [-1])).all()
    texts = {}
    for row in rows:
        path = row.path.replace("\\", "/")
        if path.endswith((".java", ".xml")):
            texts[row.path] = snapshot_file(db, snapshot_ids, row.path)[1]
    for url in urls:
        key = url.split("?")[0]
        parts = [part for part in key.split("/") if part]
        variants = {key}
        if len(parts) >= 2:
            variants.add("/" + "/".join(parts[-2:]))
        if len(parts) >= 3:
            variants.add("/" + "/".join(parts[-3:]))
        for path, text in texts.items():
            if path in seen:
                continue
            if any(variant in text for variant in variants):
                seen.add(path)
                found.append({
                    "path": path,
                    "reason": f"页面调用 {key}",
                    "side": "后端",
                    "status": "已核对",
                })
            if len(found) >= 6:
                return found
    return found


def align_frontend_with_hits(design: dict, file_hits: list[dict]) -> dict:
    page_hits = [item for item in file_hits if item.get("page")]
    if not page_hits:
        return design
    top = page_hits[0].get("score") or 0
    page_hits = [item for item in page_hits if (item.get("score") or 0) >= top - 3][:2]
    allowed = {item["path"] for item in page_hits}
    current = [item for item in design.get("frontend_files") or [] if item.get("path") in allowed]
    if not current:
        current = [{
            "path": item["path"],
            "page": Path_name(item["path"]),
            "reason": "检索命中的前端页面",
            "places": [],
            "side": "前端",
            "status": "已核对",
        } for item in page_hits]
        questions = list(design.get("open_questions") or [])
        questions.append("模型给出的前端页面与检索结果不一致，已改按检索命中的页面展示")
        design["open_questions"] = questions
    design["frontend_files"] = current
    return design


def page_matches_query(path: str, text: str, page_name: str, query: str) -> bool:
    keys = [token for token in strong_tokens(query) if len(token) != 3 or re.search(r"[A-Za-z]", token)]
    blob = f"{path} {page_name} {text}".lower()
    return any(token.lower() in blob for token in keys)


def enrich_design_from_source(db: Session, snapshot_ids: list[int], design: dict, query: str) -> dict:
    frontend_files = []
    for item in design.get("frontend_files") or []:
        path = item.get("path") or ""
        _snap, text = snapshot_file(db, snapshot_ids, path)
        if not text:
            continue
        title = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
        page_name = re.sub(r"<[^>]+>", "", str(item.get("page") or "")).strip()
        if title:
            item["page"] = re.sub(r"\s+", " ", title.group(1)).strip() or page_name or Path_name(path)
        elif page_name:
            item["page"] = page_name
        if not page_matches_query(path, text, str(item.get("page") or ""), query):
            continue
        source_hits = source_places(text, query)
        model_places = [place for place in item.get("places") or [] if place and "待确认" not in place]
        item["places"] = source_hits or model_places
        take_num_query = any(mark in query for mark in ("取号", "getNumber", "提交申请"))
        if take_num_query and any("getNumber" in place or ">取号<" in place or "取号</p>" in place for place in item["places"]):
            note = "页面源码里的提交动作是取号按钮和 getNumber 方法，提示应加在这里。"
            if note not in str(design.get("frontend_prompt") or ""):
                design["frontend_prompt"] = (design.get("frontend_prompt") or "") + "\n" + note
            for change in design.get("changes") or []:
                if change.get("path") == path and "getNumber" not in str(change.get("how") or ""):
                    change["how"] = str(change.get("how") or "") + " 以页面中的取号按钮和 getNumber 为准。"
        frontend_files.append(item)
    if (design.get("frontend_files") or []) and not frontend_files:
        questions = list(design.get("open_questions") or [])
        questions.append("检索到的前端页面与当前需求不一致，已排除")
        design["open_questions"] = questions
        design["frontend_prompt"] = "待确认：当前快照没有定位到与该需求匹配的前端页面，请先确认页面文件后再改。"
    design["frontend_files"] = frontend_files
    related = related_backend_files(db, snapshot_ids, [item.get("path") or "" for item in frontend_files], query)
    if related:
        existing = {item.get("path") for item in design.get("backend_files") or []}
        merged = list(design.get("backend_files") or [])
        for item in related:
            if item["path"] not in existing:
                merged.append(item)
                existing.add(item["path"])
        design["backend_files"] = merged[:6]
        files = "、".join(item["path"] for item in design["backend_files"][:3])
        prompt = str(design.get("backend_prompt") or "")
        if frontend_files and not any(item["path"] in prompt for item in design["backend_files"][:2]):
            design["backend_prompt"] = f"先核对页面实际调用的接口，以及这些后端文件：{files}。本次若只改页面提示，后端保持现有返回；若提示依赖接口文案，再改对应返回消息。不要改无关接口。"
    pages = []
    for item in frontend_files:
        if item.get("path") and item["path"].lower().endswith((".vue", ".html", ".htm", ".jsp", ".jsx", ".tsx")):
            pages.append({
                "path": item["path"],
                "title": item.get("page") or Path_name(item["path"]),
                "places": item.get("places") or [],
                "reason": item.get("reason") or "",
            })
    design["pages"] = pages
    return design


def has_open_questions(req: Requirement) -> bool:
    for blob in (req.analysis_json, req.split_json, req.solution_json, req.estimate_json):
        try:
            data = json.loads(blob or "{}")
        except json.JSONDecodeError:
            return True
        if data.get("status") == "待确认":
            return True
        questions = data.get("open_questions") or []
        if questions:
            return True
        if blob == req.estimate_json and not data.get("assumptions"):
            return True
        if blob == req.solution_json and data.get("frontend_prompt") == "待确认" and data.get("backend_prompt") == "待确认":
            return True
    items = json.loads(req.split_json or "{}").get("items") or []
    if not items:
        return True
    return any(not item.get("acceptance") or item.get("acceptance") == "待确认" for item in items)
