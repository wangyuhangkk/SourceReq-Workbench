import time

from app.db import SessionLocal, ensure_schema
from app.models import AnalysisJob
from app.services.jobs import claim_next, run_job
from app.services.model_runtime import ensure_launch_model
from app.services.pipeline import seed_bands


def main() -> None:
    ensure_schema()
    db = SessionLocal()
    try:
        ensure_launch_model(db)
        seed_bands(db)
    finally:
        db.close()
    while True:
        db = SessionLocal()
        try:
            job = claim_next(db)
            if job:
                run_job(db, job)
            else:
                time.sleep(1)
        finally:
            db.close()


if __name__ == "__main__":
    main()
