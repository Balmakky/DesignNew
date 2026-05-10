from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_auth
from app.db.session import get_db
from app.models import ProcessingTask
from app.schemas import TaskRead
from app.services.auth import AuthContext

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("", response_model=list[TaskRead])
def list_tasks(auth: AuthContext = Depends(current_auth), db: Session = Depends(get_db)):
    return db.scalars(
        select(ProcessingTask)
        .where(ProcessingTask.organization_id == auth.organization.id)
        .order_by(ProcessingTask.created_at.desc())
        .limit(100)
    ).all()

