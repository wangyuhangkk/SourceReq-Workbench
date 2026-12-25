from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")

    app_name: str = "源码驱动的项目理解与需求工作台"
    database_url: str = f"sqlite:///{(ROOT / 'data' / 'workbench.db').as_posix()}"
    redis_url: str = ""
    credential_key: str = "dev-only-change-me-32bytes-key!!"
    jwt_secret: str = "dev-jwt-secret-change-me"
    model_base_url: str = ""
    model_api_key: str = ""
    model_name: str = ""
    req_launch_tool: str = ""
    req_launch_model: str = ""
    code_egress_default: bool = True
    work_dir: str = str(ROOT / "work")
    doc_dir: str = str(ROOT / "docs-out")
    snapshot_dir: str = str(ROOT / "data" / "snapshots")
    attachment_dir: str = str(ROOT / "data" / "attachments")
    max_index_files: int = 20000
    max_file_bytes: int = 512_000


settings = Settings()
Path(settings.database_url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True) if settings.database_url.startswith("sqlite:///") else None
Path(settings.work_dir).mkdir(parents=True, exist_ok=True)
Path(settings.doc_dir).mkdir(parents=True, exist_ok=True)
Path(settings.snapshot_dir).mkdir(parents=True, exist_ok=True)
Path(settings.attachment_dir).mkdir(parents=True, exist_ok=True)
