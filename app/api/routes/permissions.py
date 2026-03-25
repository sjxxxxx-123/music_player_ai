from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import require_roles
from app.core.database import get_db
from app.models.knowledge_base import KnowledgeBase
from app.models.rbac import KnowledgeBasePermission, Permission, Role, RolePermission, UserRoleAssignment
from app.models.user import User, UserRole
from app.schemas.rbac import (
    KBPermissionGrantRequest,
    KBPermissionMatrixItemRead,
    KBPermissionRead,
    PermissionOptionRead,
    RoleDeleteResultRead,
    RoleCreate,
    RoleListItemRead,
    RoleRead,
    UserRoleRevokeResultRead,
    UserKBPermissionItemRead,
    UserRoleAssignmentRead,
)
from app.services.permission_service import (
    assign_role_to_user,
    delete_custom_role,
    ensure_builtin_rbac,
    grant_kb_permission,
    resolve_role_by_identifier,
    revoke_role_from_user,
)

router = APIRouter(prefix="/permissions", tags=["permissions"])


@router.get("/codes", response_model=list[PermissionOptionRead])
def list_permission_codes(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin, UserRole.kb_admin])),
) -> list[PermissionOptionRead]:
    # Ensure built-in permissions exist so frontend dropdown always has options.
    ensure_builtin_rbac(db)
    rows = list(db.scalars(select(Permission).order_by(Permission.code.asc())).all())
    return [PermissionOptionRead.model_validate(row) for row in rows]


@router.post("/roles", response_model=RoleRead, status_code=status.HTTP_201_CREATED)
def create_role(
    payload: RoleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin])),
) -> RoleRead:
    existing = db.scalar(select(Role).where(Role.name == payload.name.strip().lower()))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="角色名称已存在")

    role = Role(
        name=payload.name.strip().lower(),
        description=payload.description,
        is_system=False,
    )
    db.add(role)
    db.flush()

    if payload.permission_codes:
        permissions = list(
            db.scalars(select(Permission).where(Permission.code.in_(payload.permission_codes))).all()
        )
        found_codes = {p.code for p in permissions}
        missing = [code for code in payload.permission_codes if code not in found_codes]
        if missing:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"未知权限编码: {', '.join(missing)}",
            )

        for permission in permissions:
            db.add(RolePermission(role_id=role.id, permission_id=permission.id))

    db.commit()
    db.refresh(role)
    return RoleRead.model_validate(role)


@router.post("/users/{user_id}/roles/{role_identifier}", response_model=UserRoleAssignmentRead)
def assign_role(
    user_id: int,
    role_identifier: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin])),
) -> UserRoleAssignmentRead:
    ensure_builtin_rbac(db)

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    # Accept both numeric role id and role name (e.g. "admin", "kb_admin").
    role = resolve_role_by_identifier(db, role_identifier=role_identifier)

    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="角色不存在")

    assignment = assign_role_to_user(db, user_id=user_id, role_id=role.id)
    return UserRoleAssignmentRead.model_validate(assignment)


@router.delete("/users/{user_id}/roles/{role_identifier}", response_model=UserRoleRevokeResultRead)
def revoke_user_role(
    user_id: int,
    role_identifier: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin])),
) -> UserRoleRevokeResultRead:
    ensure_builtin_rbac(db)

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    role = resolve_role_by_identifier(db, role_identifier=role_identifier)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="角色不存在")

    assignment_exists = db.scalar(
        select(UserRoleAssignment.id).where(
            UserRoleAssignment.user_id == user_id,
            UserRoleAssignment.role_id == role.id,
        )
    )
    if assignment_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该用户未分配此角色")

    remaining_role_ids, primary_role = revoke_role_from_user(db, user=user, role=role)
    return UserRoleRevokeResultRead(
        user_id=user.id,
        revoked_role_id=role.id,
        revoked_role_name=role.name,
        primary_role=primary_role.value,
        remaining_role_ids=remaining_role_ids,
    )


@router.get("/roles", response_model=list[RoleListItemRead])
def list_roles(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin, UserRole.kb_admin])),
) -> list[RoleListItemRead]:
    ensure_builtin_rbac(db)

    roles = list(db.scalars(select(Role).order_by(Role.id.asc())).all())
    if not roles:
        return []

    role_ids = [role.id for role in roles]

    role_permission_rows = list(
        db.execute(
            select(RolePermission.role_id, Permission.code)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id.in_(role_ids))
        ).all()
    )
    permission_map: dict[int, list[str]] = {}
    for role_id, code in role_permission_rows:
        permission_map.setdefault(int(role_id), []).append(str(code))

    assignment_counts = dict(
        db.execute(
            select(UserRoleAssignment.role_id, func.count(UserRoleAssignment.id))
            .where(UserRoleAssignment.role_id.in_(role_ids))
            .group_by(UserRoleAssignment.role_id)
        ).all()
    )

    return [
        RoleListItemRead(
            id=role.id,
            name=role.name,
            description=role.description,
            is_system=bool(role.is_system),
            created_at=role.created_at,
            permission_codes=sorted(permission_map.get(role.id, [])),
            assigned_user_count=int(assignment_counts.get(role.id, 0)),
        )
        for role in roles
    ]


@router.delete("/roles/{role_identifier}", response_model=RoleDeleteResultRead)
def delete_role(
    role_identifier: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin])),
) -> RoleDeleteResultRead:
    ensure_builtin_rbac(db)

    role = resolve_role_by_identifier(db, role_identifier=role_identifier)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="角色不存在")
    if role.is_system:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="系统内置角色不允许删除")

    removed_assignment_count, removed_permission_binding_count = delete_custom_role(db, role=role)
    return RoleDeleteResultRead(
        deleted_role_id=role.id,
        deleted_role_name=role.name,
        removed_assignment_count=removed_assignment_count,
        removed_permission_binding_count=removed_permission_binding_count,
    )


@router.post(
    "/knowledge-bases/{knowledge_base_id}/grant",
    response_model=KBPermissionRead,
    status_code=status.HTTP_201_CREATED,
)
def grant_knowledge_base_permission(
    knowledge_base_id: int,
    payload: KBPermissionGrantRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin, UserRole.kb_admin])),
) -> KBPermissionRead:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")

    target_user = db.get(User, payload.user_id)
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标用户不存在")

    permission = grant_kb_permission(
        db,
        knowledge_base_id=knowledge_base_id,
        user_id=payload.user_id,
        can_view=payload.can_view,
        can_edit=payload.can_edit,
        granted_by_user_id=current_user.id,
    )
    return KBPermissionRead.model_validate(permission)


@router.get("/knowledge-bases/{knowledge_base_id}/grants", response_model=list[KBPermissionMatrixItemRead])
def list_knowledge_base_grants(
    knowledge_base_id: int,
    keyword: str | None = Query(default=None, description="按用户名/邮箱模糊搜索"),
    only_granted: bool = Query(default=False, description="仅返回存在授权记录的用户"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin, UserRole.kb_admin])),
) -> list[KBPermissionMatrixItemRead]:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")

    users_stmt = select(User).where(User.is_active.is_(True))
    if keyword:
        pattern = f"%{keyword.strip()}%"
        users_stmt = users_stmt.where(or_(User.username.ilike(pattern), User.email.ilike(pattern)))
    users_stmt = users_stmt.order_by(User.id.asc())

    users = list(db.scalars(users_stmt).all())
    grants = list(
        db.scalars(
            select(KnowledgeBasePermission).where(
                KnowledgeBasePermission.knowledge_base_id == knowledge_base_id
            )
        ).all()
    )
    grant_by_user_id = {g.user_id: g for g in grants}

    rows: list[KBPermissionMatrixItemRead] = []
    for user in users:
        grant = grant_by_user_id.get(user.id)
        granted_can_view = bool(grant.can_view) if grant is not None else False
        granted_can_edit = bool(grant.can_edit) if grant is not None else False
        is_owner = user.id == kb.owner_id

        item = KBPermissionMatrixItemRead(
            user_id=user.id,
            username=user.username,
            email=user.email,
            is_owner=is_owner,
            grant_id=grant.id if grant is not None else None,
            granted_can_view=granted_can_view,
            granted_can_edit=granted_can_edit,
            effective_can_view=is_owner or granted_can_view,
            effective_can_edit=is_owner or granted_can_edit,
        )
        if only_granted and item.grant_id is None:
            continue
        rows.append(item)

    return rows


@router.get("/users/{user_id}/knowledge-bases/permissions", response_model=list[UserKBPermissionItemRead])
def list_user_kb_permissions(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([UserRole.admin, UserRole.kb_admin])),
) -> list[UserKBPermissionItemRead]:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    grants = list(
        db.scalars(
            select(KnowledgeBasePermission).where(KnowledgeBasePermission.user_id == user_id)
        ).all()
    )
    if not grants:
        return []

    kb_ids = [grant.knowledge_base_id for grant in grants]
    kb_rows = list(db.scalars(select(KnowledgeBase).where(KnowledgeBase.id.in_(kb_ids))).all())
    kb_name_map = {kb.id: kb.name for kb in kb_rows}

    return [
        UserKBPermissionItemRead(
            knowledge_base_id=grant.knowledge_base_id,
            knowledge_base_name=kb_name_map.get(grant.knowledge_base_id, ""),
            grant_id=grant.id,
            can_view=bool(grant.can_view),
            can_edit=bool(grant.can_edit),
        )
        for grant in grants
    ]
