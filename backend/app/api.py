import json
import mimetypes
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_user, project_role, require_write
from app.models import (
    AcceptanceDoc,
    AnalysisJob,
    AuditLog,
    ChecklistItem,
    ExternalApi,
    FileIndex,
    FlowChart,
    GitRepo,
    ModelConfig,
    Module,
    Project,
    ProjectMember,
    Requirement,
    RequirementAttachment,
    RequirementItem,
    RuntimeDependency,
    Snapshot,
    TraceLink,
    User,
)
from app.security import create_token, decrypt_secret, encrypt_secret, hash_password, verify_password
from app.services.attachments import attachment_brief, attachment_path, save_upload
from app.services.docs import export_docx
from app.services.jobs import enqueue
from app.services.model_runtime import resolve_model
from app.services.pipeline import has_open_questions
from app.services.probe import test_dependency, test_external_api
from app.services.retrieve import read_snapshot_file, snapshot_dir

router = APIRouter(prefix="/api")


def audit(db: Session, user: User | None, project_id: int | None, action: str, detail: str = "") -> None:
    db.add(AuditLog(user_id=user.id if user else None, project_id=project_id, action=action, detail=detail[:500]))
    db.commit()


class LoginIn(BaseModel):
    username: str
    password: str


class ProjectIn(BaseModel):
    name: str
    description: str = ""
    code_egress_allowed: bool = True


class RepoIn(BaseModel):
    name: str
    url: str
    host_type: str = "git"
    auth_type: str = "token"
    username: str = ""
    secret: str = ""


class ModelIn(BaseModel):
    name: str
    provider: str = "openai-compatible"
    base_url: str = ""
    model_name: str
    api_key: str = ""
    timeout_sec: int = 60
    allow_code_egress: bool = True
    enabled: bool = True
    is_default: bool = False


class ModulePatch(BaseModel):
    name: str | None = None
    root_path: str | None = None
    responsibility: str | None = None
    category: str | None = None
    focus: bool | None = None
    ignored: bool | None = None
    manage_note: str | None = None


class DepTestIn(BaseModel):
    host: str = ""
    port: str = ""
    username: str = ""
    password: str = ""
    database: str = ""


class ApiTestIn(BaseModel):
    confirmed: bool = False
    second_confirm: bool = False
    url: str = ""
    method: str = ""


class RequirementIn(BaseModel):
    title: str
    description: str
    constraints: str = ""


class StepIn(BaseModel):
    content: dict


class DocIn(BaseModel):
    requirement_id: int | None = None
    doc_types: list[str] | None = None
    template: str = ""


class BindModelIn(BaseModel):
    model_config_id: int | None = None
    confirm_egress: bool = False


@router.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == body.username).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "用户名或密码错误")
    return {"token": create_token(user.id, user.username), "username": user.username, "display_name": user.display_name}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "username": user.username, "display_name": user.display_name}


@router.get("/projects")
def list_projects(user: User = Depends(current_user), db: Session = Depends(get_db)):
    member_ids = [m.project_id for m in db.query(ProjectMember).filter(ProjectMember.user_id == user.id).all()]
    rows = db.query(Project).filter(Project.id.in_(member_ids or [-1])).all()
    return [{"id": p.id, "name": p.name, "description": p.description, "code_egress_allowed": p.code_egress_allowed} for p in rows]


@router.post("/projects")
def create_project(body: ProjectIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = Project(name=body.name, description=body.description, code_egress_allowed=body.code_egress_allowed, created_by=user.id)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role="admin"))
    db.commit()
    return {"id": project.id}


@router.get("/projects/{project_id}")
def get_project(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    role = project_role(db, user, project_id)
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "项目不存在")
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "code_egress_allowed": project.code_egress_allowed,
        "egress_confirmed": project.egress_confirmed,
        "model_config_id": project.model_config_id,
        "role": role,
        "model": {k: v for k, v in resolve_model(db, project).items() if k != "api_key"},
    }


@router.post("/projects/{project_id}/model")
def bind_model(project_id: int, body: BindModelIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_write(project_role(db, user, project_id))
    project = db.get(Project, project_id)
    project.model_config_id = body.model_config_id
    if body.confirm_egress:
        project.egress_confirmed = True
        project.egress_confirmed_by = user.username
    db.commit()
    return resolve_model(db, project)


@router.get("/projects/{project_id}/repos")
def list_repos(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    rows = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    return [{
        "id": r.id, "name": r.name, "url": r.url, "host_type": r.host_type, "auth_type": r.auth_type,
        "username": r.username, "secret_configured": bool(r.secret_enc), "last_status": r.last_status,
        "last_error": r.last_error or "", "last_snapshot_id": r.last_snapshot_id,
    } for r in rows]


@router.post("/projects/{project_id}/repos")
def add_repo(project_id: int, body: RepoIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    role = project_role(db, user, project_id)
    if role != "admin":
        raise HTTPException(403, "只有管理员可以登记仓库和凭证")
    repo = GitRepo(
        project_id=project_id, name=body.name, url=body.url, host_type=body.host_type,
        auth_type=body.auth_type, username=body.username, secret_enc=encrypt_secret(body.secret),
    )
    db.add(repo)
    db.commit()
    audit(db, user, project_id, "登记仓库", body.url)
    return {"id": repo.id}


@router.patch("/repos/{repo_id}")
def update_repo(repo_id: int, body: RepoIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    repo = db.get(GitRepo, repo_id)
    if not repo:
        raise HTTPException(404, "仓库不存在")
    role = project_role(db, user, repo.project_id)
    if role != "admin":
        raise HTTPException(403, "只有管理员可以修改仓库和凭证")
    changed_source = repo.url != body.url or repo.auth_type != body.auth_type or repo.username != body.username or bool(body.secret)
    repo.name = body.name
    repo.url = body.url
    repo.host_type = body.host_type
    repo.auth_type = body.auth_type
    repo.username = body.username
    if body.secret:
        repo.secret_enc = encrypt_secret(body.secret)
    if changed_source:
        repo.last_status = "待重新索引"
    db.commit()
    audit(db, user, repo.project_id, "修改仓库", body.url)
    return {"id": repo.id, "secret_configured": bool(repo.secret_enc), "last_status": repo.last_status}


@router.post("/repos/{repo_id}/index")
def index_repo_api(repo_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    repo = db.get(GitRepo, repo_id)
    if not repo:
        raise HTTPException(404, "仓库不存在")
    require_write(project_role(db, user, repo.project_id))
    repo.last_status = "索引中"
    repo.last_error = ""
    db.commit()
    job = enqueue(db, repo.project_id, "index", repo.id)
    return {"job_id": job.id}


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = db.get(AnalysisJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    project_role(db, user, job.project_id)
    return {
        "id": job.id, "job_type": job.job_type, "status": job.status, "step": job.step,
        "failed_step": job.failed_step, "error": job.error, "model_name": job.model_name,
        "model_source": job.model_source, "target_id": job.target_id,
    }


@router.get("/projects/{project_id}/jobs")
def list_jobs(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    rows = db.query(AnalysisJob).filter(AnalysisJob.project_id == project_id).order_by(AnalysisJob.id.desc()).limit(50).all()
    return [{
        "id": j.id, "job_type": j.job_type, "status": j.status, "step": j.step,
        "failed_step": j.failed_step, "error": j.error, "model_name": j.model_name, "model_source": j.model_source,
    } for j in rows]


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = db.get(AnalysisJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    require_write(project_role(db, user, job.project_id))
    job.status = "排队"
    job.error = ""
    db.commit()
    return {"job_id": job.id}


@router.get("/projects/{project_id}/modules")
def list_modules(project_id: int, category: str = "", focus: bool | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    snap_ids = [r.last_snapshot_id for r in repos if r.last_snapshot_id]
    q = db.query(Module).filter(Module.project_id == project_id, Module.snapshot_id.in_(snap_ids or [-1]), Module.ignored.is_(False))
    if category:
        q = q.filter(Module.category == category)
    if focus is True:
        q = q.filter(Module.focus.is_(True))
    rows = q.all()
    result = []
    for m in rows:
        open_reqs = db.query(Requirement).filter(Requirement.project_id == project_id, Requirement.frozen.is_(True), Requirement.closed.is_(False)).count()
        result.append({
            "id": m.id, "name": m.name, "root_path": m.root_path, "responsibility": m.responsibility,
            "evidence_paths": json.loads(m.evidence_paths or "[]"), "category": m.category, "focus": m.focus,
            "heat_90d": m.heat_90d, "entry_count": m.entry_count, "fan_in": m.fan_in,
            "locked_fields": json.loads(m.locked_fields or "[]"), "manage_note": m.manage_note,
            "open_requirements": open_reqs if m.focus or m.category == "核心" else 0,
        })
    return result


@router.patch("/modules/{module_id}")
def patch_module(module_id: int, body: ModulePatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    module = db.get(Module, module_id)
    if not module:
        raise HTTPException(404, "模块不存在")
    require_write(project_role(db, user, module.project_id))
    locked = set(json.loads(module.locked_fields or "[]"))
    data = body.model_dump(exclude_none=True)
    for key, value in data.items():
        setattr(module, key, value)
        if key in {"name", "root_path", "responsibility", "category"}:
            locked.add(key)
    module.locked_fields = json.dumps(sorted(locked), ensure_ascii=False)
    db.commit()
    return {"id": module.id}


@router.get("/projects/{project_id}/files")
def read_file(project_id: int, path: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    for repo in repos:
        if not repo.last_snapshot_id:
            continue
        snap = db.get(Snapshot, repo.last_snapshot_id)
        indexed = db.query(FileIndex).filter(FileIndex.snapshot_id == snap.id, FileIndex.path == path).first()
        if indexed:
            return {"path": path, "snapshot_id": snap.id, "content": read_snapshot_file(snap, path)[:80000]}
    raise HTTPException(404, "文件不在当前快照中")


@router.get("/projects/{project_id}/raw")
def read_raw(project_id: int, path: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    for repo in repos:
        if not repo.last_snapshot_id:
            continue
        snap = db.get(Snapshot, repo.last_snapshot_id)
        root = snapshot_dir(snap).resolve()
        file_path = (root / path).resolve()
        if root not in file_path.parents or not file_path.is_file():
            continue
        media = mimetypes.guess_type(path)[0] or "application/octet-stream"
        return FileResponse(file_path, media_type=media)
    raise HTTPException(404, "文件不在当前快照中")


@router.get("/projects/{project_id}/dependencies")
def list_deps(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    snap_ids = [r.last_snapshot_id for r in repos if r.last_snapshot_id]
    rows = db.query(RuntimeDependency).filter(RuntimeDependency.snapshot_id.in_(snap_ids or [-1])).all()
    result = []
    for d in rows:
        extra = json.loads(d.extra or "{}") if d.extra else {}
        result.append({
            "id": d.id, "kind": d.kind, "purpose": d.purpose, "required": d.required,
            "service": extra.get("service") or "", "profile": extra.get("profile") or "",
            "host": d.host, "port": d.port, "database": d.database, "username": d.username,
            "password_masked": "******" if d.password_enc else "",
            "missing": json.loads(d.missing or "[]"), "evidence_path": d.evidence_path,
            "last_test": d.last_test, "last_test_detail": d.last_test_detail,
        })
    result.sort(key=lambda item: (item["service"], item["kind"], item["profile"], item["id"]))
    return result


@router.post("/dependencies/{dep_id}/test")
def test_dep(dep_id: int, body: DepTestIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    dep = db.get(RuntimeDependency, dep_id)
    if not dep:
        raise HTTPException(404, "依赖不存在")
    require_write(project_role(db, user, dep.project_id))
    password = body.password or decrypt_secret(dep.password_enc)
    status, detail = test_dependency(dep.kind, body.host or dep.host, body.port or dep.port, body.username or dep.username, password, body.database or dep.database)
    dep.last_test = status
    dep.last_test_detail = detail
    db.commit()
    audit(db, user, dep.project_id, "测试连接", f"{dep.kind}:{status}")
    return {"status": status, "detail": detail}


@router.get("/projects/{project_id}/external-apis")
def list_apis(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    snap_ids = [r.last_snapshot_id for r in repos if r.last_snapshot_id]
    rows = db.query(ExternalApi).filter(ExternalApi.snapshot_id.in_(snap_ids or [-1])).all()
    return [{
        "id": a.id, "name": a.name, "method": a.method, "url": a.url,
        "request_example": a.request_example, "response_example": a.response_example,
        "precondition": a.precondition, "core_feature": a.core_feature,
        "evidence_path": a.evidence_path, "example_complete": a.example_complete, "last_test": a.last_test,
    } for a in rows]


@router.post("/external-apis/{api_id}/test")
def test_api(api_id: int, body: ApiTestIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    api = db.get(ExternalApi, api_id)
    if not api:
        raise HTTPException(404, "接口不存在")
    require_write(project_role(db, user, api.project_id))
    result = test_external_api(body.method or api.method, body.url or api.url, body.confirmed, body.second_confirm)
    api.last_test = json.dumps(result, ensure_ascii=False)
    db.commit()
    audit(db, user, api.project_id, "接口测试", result.get("status", ""))
    return result


@router.get("/model-configs")
def list_models(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.query(ModelConfig).order_by(ModelConfig.id.desc()).all()
    return [{
        "id": m.id, "name": m.name, "provider": m.provider, "base_url": m.base_url,
        "model_name": m.model_name, "api_key_configured": bool(m.api_key_enc),
        "timeout_sec": m.timeout_sec, "allow_code_egress": m.allow_code_egress,
        "enabled": m.enabled, "is_default": m.is_default,
        "callable": bool(m.enabled and m.base_url and m.api_key_enc and m.model_name),
    } for m in rows]


@router.put("/model-configs")
def save_model(body: ModelIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if body.is_default:
        for row in db.query(ModelConfig).all():
            row.is_default = False
    cfg = db.query(ModelConfig).filter(ModelConfig.model_name == body.model_name, ModelConfig.name == body.name).first()
    if not cfg:
        cfg = ModelConfig(name=body.name, model_name=body.model_name)
        db.add(cfg)
    cfg.provider = body.provider
    cfg.base_url = body.base_url
    cfg.model_name = body.model_name
    if body.api_key:
        cfg.api_key_enc = encrypt_secret(body.api_key)
    cfg.timeout_sec = body.timeout_sec
    cfg.allow_code_egress = body.allow_code_egress
    cfg.enabled = body.enabled
    cfg.is_default = body.is_default
    db.commit()
    return {"id": cfg.id}


@router.get("/runtime/model")
def runtime_model(project_id: int | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = db.get(Project, project_id) if project_id else None
    if project:
        project_role(db, user, project.id)
    data = resolve_model(db, project)
    data.pop("api_key", None)
    return data


@router.get("/projects/{project_id}/requirements")
def list_requirements(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    rows = db.query(Requirement).filter(Requirement.project_id == project_id).order_by(Requirement.id.desc()).all()
    counts = {}
    for item in db.query(RequirementAttachment).filter(RequirementAttachment.project_id == project_id).all():
        counts[item.requirement_id] = counts.get(item.requirement_id, 0) + 1
    return [{
        "id": r.id, "title": r.title, "status": r.status, "frozen": r.frozen, "closed": r.closed,
        "model_name": r.model_name, "model_source": r.model_source, "version": r.version,
        "attachment_count": counts.get(r.id, 0),
    } for r in rows]


@router.post("/projects/{project_id}/requirements")
def create_requirement(project_id: int, body: RequirementIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_write(project_role(db, user, project_id))
    req = Requirement(
        project_id=project_id,
        title=body.title,
        description=body.description,
        constraints=body.constraints,
        status="待分析",
    )
    db.add(req)
    db.commit()
    return {"id": req.id}


@router.post("/requirements/{req_id}/attachments")
async def upload_attachment(req_id: int, file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    require_write(project_role(db, user, req.project_id))
    if req.frozen:
        raise HTTPException(409, "需求已冻结，不能再上传附件")
    data = await file.read()
    try:
        row = save_upload(db, req, file.filename or "attachment", file.content_type or "", data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit(db, user, req.project_id, "上传需求附件", row.filename)
    return attachment_brief(row)


@router.get("/requirements/{req_id}/attachments/{attachment_id}")
def download_attachment(req_id: int, attachment_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    project_role(db, user, req.project_id)
    row = db.get(RequirementAttachment, attachment_id)
    if not row or row.requirement_id != req.id:
        raise HTTPException(404, "附件不存在")
    path = attachment_path(row)
    if not path.exists():
        raise HTTPException(404, "附件文件缺失")
    return FileResponse(path, filename=row.filename, media_type=row.content_type or "application/octet-stream")


@router.post("/requirements/{req_id}/analyze")
def analyze_requirement(req_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    require_write(project_role(db, user, req.project_id))
    if req.frozen:
        raise HTTPException(409, "需求已冻结，不能重新分析")
    req.status = "分析中"
    db.commit()
    job = enqueue(db, req.project_id, "requirement", req.id)
    return {"id": req.id, "job_id": job.id}


@router.get("/requirements/{req_id}")
def get_requirement(req_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    project_role(db, user, req.project_id)
    items = db.query(RequirementItem).filter(RequirementItem.requirement_id == req.id).all()
    attachments = db.query(RequirementAttachment).filter(RequirementAttachment.requirement_id == req.id).all()
    return {
        "id": req.id, "title": req.title, "description": req.description, "constraints": req.constraints,
        "status": req.status, "frozen": req.frozen, "version": req.version,
        "model_name": req.model_name, "model_source": req.model_source,
        "stale_steps": json.loads(req.stale_steps or "[]"),
        "analysis": json.loads(req.analysis_json or "{}"),
        "split": json.loads(req.split_json or "{}"),
        "solution": json.loads(req.solution_json or "{}"),
        "estimate": json.loads(req.estimate_json or "{}"),
        "items": [{"id": i.id, "code": i.code, "type": i.item_type, "title": i.title, "acceptance": i.acceptance, "role": i.role} for i in items],
        "attachments": [attachment_brief(row) for row in attachments],
        "open": has_open_questions(req),
    }


@router.put("/requirements/{req_id}/steps/{step}")
def save_step(req_id: int, step: str, body: StepIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    require_write(project_role(db, user, req.project_id))
    if req.frozen:
        req.frozen = False
        req.version += 1
        req.status = "分析中"
    mapping = {"analysis": "analysis_json", "split": "split_json", "solution": "solution_json", "estimate": "estimate_json"}
    if step not in mapping:
        raise HTTPException(400, "未知步骤")
    setattr(req, mapping[step], json.dumps(body.content, ensure_ascii=False))
    stale = {"analysis": ["split", "solution", "estimate", "docs"], "split": ["solution", "estimate", "docs"], "solution": ["estimate", "docs"], "estimate": ["docs"]}
    req.stale_steps = json.dumps(stale[step], ensure_ascii=False)
    db.commit()
    return {"ok": True, "stale_steps": stale[step]}


@router.post("/requirements/{req_id}/freeze")
def freeze_requirement(req_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    require_write(project_role(db, user, req.project_id))
    if has_open_questions(req):
        raise HTTPException(409, "仍有待确认项，不能冻结")
    req.frozen = True
    req.status = "已冻结"
    db.commit()
    audit(db, user, req.project_id, "冻结需求", str(req.id))
    return {"ok": True}


@router.post("/projects/{project_id}/flowcharts")
def create_flowcharts(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_write(project_role(db, user, project_id))
    job = enqueue(db, project_id, "flowchart", project_id)
    return {"job_id": job.id}


@router.get("/projects/{project_id}/flowcharts")
def list_flowcharts(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    rows = db.query(FlowChart).filter(FlowChart.project_id == project_id).order_by(FlowChart.id.desc()).all()
    return [{
        "id": c.id, "chart_type": c.chart_type, "title": c.title,
        "graph": json.loads(c.graph_json or "{}"), "walkthrough": json.loads(c.walkthrough_json or "{}"),
        "model_name": c.model_name, "model_source": c.model_source,
    } for c in rows]


@router.post("/projects/{project_id}/docs")
def create_docs(project_id: int, body: DocIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_write(project_role(db, user, project_id))
    job = enqueue(db, project_id, "docs", body.requirement_id, body.model_dump())
    return {"job_id": job.id}


@router.post("/requirements/{req_id}/docs")
def create_req_docs(req_id: int, body: DocIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    req = db.get(Requirement, req_id)
    if not req:
        raise HTTPException(404, "需求不存在")
    require_write(project_role(db, user, req.project_id))
    payload = body.model_dump()
    payload["requirement_id"] = req_id
    job = enqueue(db, req.project_id, "docs", req_id, payload)
    return {"job_id": job.id}


@router.get("/projects/{project_id}/docs")
def list_docs(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project_role(db, user, project_id)
    rows = db.query(AcceptanceDoc).filter(AcceptanceDoc.project_id == project_id).order_by(AcceptanceDoc.id.desc()).all()
    return [{
        "id": d.id, "doc_type": d.doc_type, "title": d.title, "version": d.version,
        "status": d.status, "requirement_id": d.requirement_id, "model_name": d.model_name,
    } for d in rows]


@router.get("/docs/{doc_id}")
def get_doc(doc_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = db.get(AcceptanceDoc, doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    project_role(db, user, doc.project_id)
    traces = db.query(TraceLink).filter(TraceLink.doc_id == doc.id).all()
    checks = db.query(ChecklistItem).filter(ChecklistItem.doc_id == doc.id).all()
    return {
        "id": doc.id, "title": doc.title, "status": doc.status, "version": doc.version,
        "markdown": doc.markdown, "doc_type": doc.doc_type,
        "traces": [{"section": t.section_code, "item_id": t.requirement_item_id, "module_id": t.module_id, "path": t.file_path} for t in traces],
        "checklist": [{"id": c.id, "text": c.text, "checked": c.checked, "item_id": c.requirement_item_id, "module_id": c.module_id} for c in checks],
    }


@router.post("/checklist/{item_id}")
def toggle_check(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = db.get(ChecklistItem, item_id)
    if not item:
        raise HTTPException(404, "条目不存在")
    doc = db.get(AcceptanceDoc, item.doc_id)
    require_write(project_role(db, user, doc.project_id))
    item.checked = not item.checked
    db.commit()
    return {"checked": item.checked}


@router.get("/docs/{doc_id}/export")
def export_doc(doc_id: int, fmt: str = "md", user: User = Depends(current_user), db: Session = Depends(get_db)):
    doc = db.get(AcceptanceDoc, doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    project_role(db, user, doc.project_id)
    audit(db, user, doc.project_id, "导出文档", f"{doc.id}:{fmt}")
    if fmt == "docx":
        path = export_docx(doc)
        return FileResponse(path, filename=path.name)
    text = doc.markdown
    if doc.status == "草稿":
        text = "【草稿】\n\n" + text
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")
