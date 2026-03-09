from fastapi import APIRouter, Depends

from app.api.deps import get_current_user, require_roles
from app.models.user import User, UserRole
from app.schemas.user import UserRead

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRead)
def get_profile(current_user: User = Depends(get_current_user)) -> UserRead:
    return UserRead.model_validate(current_user)


@router.get("/admin/ping")
def admin_ping(
    current_user: User = Depends(require_roles([UserRole.admin])),
) -> dict[str, str]:
    return {
        "message": "Admin access granted.",
        "operator": current_user.username,
    }
