import json
from datetime import datetime

from sqlalchemy.orm import Session

from app.models import AnalysisJob, GitRepo, Project, Requirement
from app.security import decrypt_secret
from app.services.docs import build_flow, build_markdown, save_doc
from app.services.git_index import index_repo
from app.services.model_runtime import resolve_model
from app.services.pipeline import run_requirement


def enqueue(db: Session, project_id: int, job_type: str, target_id: int | None, payload: dict | None = None) -> AnalysisJob:
    job = AnalysisJob(
        project_id=project_id,
        job_type=job_type,
        target_id=target_id,
        status="排队",
        payload=json.dumps(payload or {}, ensure_ascii=False),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def _step(db: Session, job: AnalysisJob, name: str) -> None:
    job.step = name
    job.status = "进行中"
    job.updated_at = datetime.utcnow()
    db.commit()


def run_job(db: Session, job: AnalysisJob) -> None:
    job.status = "进行中"
    job.error = ""
    db.commit()
    try:
        if job.job_type == "index":
            repo = db.get(GitRepo, job.target_id)
            if not repo:
                raise RuntimeError("仓库不存在")
            index_repo(db, repo, lambda name: _step(db, job, name))
        elif job.job_type == "requirement":
            req = db.get(Requirement, job.target_id)
            if not req:
                raise RuntimeError("需求不存在")
            project = db.get(Project, req.project_id)
            resolved = resolve_model(db, project)
            job.model_name = resolved.get("model_name") or ""
            job.model_source = resolved.get("source") or ""
            db.commit()
            run_requirement(db, req, job.id, lambda name: _step(db, job, name))
            job.status = "待确认" if req.status == "待确认" else "完成"
            job.step = "完成"
            job.updated_at = datetime.utcnow()
            db.commit()
            return
        elif job.job_type == "flowchart":
            project = db.get(Project, job.project_id)
            _step(db, job, "生成流程图")
            build_flow(db, project)
        elif job.job_type == "docs":
            project = db.get(Project, job.project_id)
            payload = json.loads(job.payload or "{}")
            req = db.get(Requirement, payload.get("requirement_id")) if payload.get("requirement_id") else None
            resolved = resolve_model(db, project)
            _step(db, job, "生成文档")
            for doc_type in payload.get("doc_types") or ["部署手册", "操作手册", "功能介绍", "验收材料"]:
                if doc_type == "验收材料" and not req:
                    continue
                markdown, traces = build_markdown(db, project, doc_type, req)
                template = payload.get("template") or ""
                if template:
                    markdown = template.replace("{{content}}", markdown)
                    if "{{" in markdown:
                        markdown = markdown.replace("{{", "待补充 ").replace("}}", "")
                save_doc(db, project, doc_type, req, markdown, traces, resolved.get("model_name") or "")
        else:
            raise RuntimeError("未知任务类型")
        job.status = "完成"
        job.step = "完成"
        job.failed_step = ""
        job.updated_at = datetime.utcnow()
        db.commit()
    except Exception as exc:  # noqa: BLE001
        job.status = "失败"
        job.failed_step = job.step
        message = str(exc)
        if job.job_type == "index" and job.target_id:
            repo = db.get(GitRepo, job.target_id)
            if repo and repo.secret_enc:
                secret = decrypt_secret(repo.secret_enc)
                if secret:
                    message = message.replace(secret, "***")
            if repo:
                repo.last_status = "索引失败"
                repo.last_error = message[:800]
        if job.job_type == "requirement" and job.target_id:
            req = db.get(Requirement, job.target_id)
            if req:
                req.status = "失败"
                req.estimate_json = json.dumps({
                    "status": "待确认",
                    "reason": f"工时未算出：{message[:300]}",
                    "open_questions": ["工时计算失败，所需工时不能按 0 理解"],
                }, ensure_ascii=False)
        job.error = message[:800]
        job.updated_at = datetime.utcnow()
        db.commit()


def claim_next(db: Session) -> AnalysisJob | None:
    job = db.query(AnalysisJob).filter(AnalysisJob.status == "排队").order_by(AnalysisJob.id.asc()).first()
    if not job:
        return None
    job.status = "进行中"
    job.updated_at = datetime.utcnow()
    db.commit()
    return job
