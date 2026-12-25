from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import router
from app.config import settings
from app.db import SessionLocal, ensure_schema
from app.models import AnalysisJob, GitRepo, User
from app.security import hash_password
from app.services.model_runtime import ensure_launch_model
from app.services.pipeline import seed_bands

app = FastAPI(title=settings.app_name)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)


@app.on_event("startup")
def startup() -> None:
    Path(settings.work_dir).mkdir(parents=True, exist_ok=True)
    Path(settings.doc_dir).mkdir(parents=True, exist_ok=True)
    Path(settings.snapshot_dir).mkdir(parents=True, exist_ok=True)
    Path(settings.attachment_dir).mkdir(parents=True, exist_ok=True)
    Path(settings.snapshot_dir).parent.mkdir(parents=True, exist_ok=True)
    ensure_schema()
    db = SessionLocal()
    try:
        if not db.query(User).filter(User.username == "admin").first():
            db.add(User(username="admin", password_hash=hash_password("admin123"), display_name="管理员"))
            db.commit()
        ensure_launch_model(db)
        seed_bands(db)
        for repo in db.query(GitRepo).filter(GitRepo.last_status == "索引失败").all():
            if repo.last_error:
                continue
            job = (
                db.query(AnalysisJob)
                .filter(AnalysisJob.job_type == "index", AnalysisJob.target_id == repo.id, AnalysisJob.status == "失败")
                .order_by(AnalysisJob.id.desc())
                .first()
            )
            if job and job.error:
                repo.last_error = job.error[:800]
        db.commit()
    finally:
        db.close()


@app.get("/api/health")
def health():
    return {"ok": True, "name": settings.app_name}
