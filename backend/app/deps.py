from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ProjectMember, User
from app.security import decode_token

bearer = HTTPBearer(auto_error=False)


def current_user(
    cred: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if cred is None:
        raise HTTPException(401, "未登录")
    try:
        payload = decode_token(cred.credentials)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(401, "登录已失效") from exc
    user = db.get(User, int(payload["sub"]))
    if not user:
        raise HTTPException(401, "用户不存在")
    return user


def project_role(db: Session, user: User, project_id: int) -> str:
    member = db.query(ProjectMember).filter(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id).first()
    if not member:
        raise HTTPException(403, "无权访问该项目")
    return member.role


def require_write(role: str) -> None:
    if role == "readonly":
        raise HTTPException(403, "只读人员不能修改")
