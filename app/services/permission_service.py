from __future__ import annotations

from collections.abc import Iterable
import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql import text

from app.models.knowledge_base import KnowledgeBase
from app.models.rbac import (
    KnowledgeBasePermission,
    Permission,
    Role,
    RolePermission,
    UserRoleAssignment,
)
from app.models.user import User, UserRole


logger = logging.getLogger(__name__)


BUILTIN_ROLE_NAMES = {
    UserRole.admin.value,
    UserRole.kb_admin.value,
    UserRole.user.value,
}

KB_VIEW_ANY = "kb:view:any"
KB_EDIT_ANY = "kb:edit:any"
KB_VIEW_ASSIGNED = "kb:view:assigned"
KB_EDIT_ASSIGNED = "kb:edit:assigned"


def _sync_java_xs_user_role(db: Session, *, username: str, role_value: str) -> None:
    """Best-effort sync to Java backend user table using username as key."""
    try:
        with db.begin_nested():
            db.execute(
                text("UPDATE xs_user SET role = :role WHERE username = :username"),
                {"role": role_value, "username": username},
            )
    except SQLAlchemyError:
        # Do not break primary role assignment when external table is unavailable.
        logger.warning("Failed syncing xs_user role for username=%s", username, exc_info=True)


def _seed_role(db: Session, *, name: str, description: str, is_system: bool) -> Role:
    role = db.scalar(select(Role).where(Role.name == name))
    if role is not None:
        role.description = role.description or description
        if is_system and not role.is_system:
            role.is_system = True
        db.add(role)
        db.flush()
        return role

    role = Role(name=name, description=description, is_system=is_system)
    db.add(role)
    db.flush()
    return role


def _seed_permission(db: Session, *, code: str, name: str, description: str) -> Permission:
    permission = db.scalar(select(Permission).where(Permission.code == code))
    if permission is not None:
        permission.name = permission.name or name
        permission.description = permission.description or description
        db.add(permission)
        db.flush()
        return permission

    permission = Permission(code=code, name=name, description=description)
    db.add(permission)
    db.flush()
    return permission


def _bind_role_permissions(db: Session, *, role: Role, permission_codes: Iterable[str]) -> None:
    permissions = list(db.scalars(select(Permission).where(Permission.code.in_(list(permission_codes)))).all())
    permission_ids = {perm.id for perm in permissions}
    existing = set(
        db.scalars(
            select(RolePermission.permission_id).where(RolePermission.role_id == role.id)
        ).all()
    )

    for permission_id in permission_ids - existing:
        db.add(RolePermission(role_id=role.id, permission_id=permission_id))


def ensure_builtin_rbac(db: Session) -> None:
    admin_role = _seed_role(
        db,
        name=UserRole.admin.value,
        description="System administrator",
        is_system=True,
    )
    kb_admin_role = _seed_role(
        db,
        name=UserRole.kb_admin.value,
        description="Knowledge base administrator",
        is_system=True,
    )
    user_role = _seed_role(
        db,
        name=UserRole.user.value,
        description="Normal user",
        is_system=True,
    )

    _seed_permission(db, code=KB_VIEW_ANY, name="View Any KB", description="Can view all knowledge bases")
    _seed_permission(db, code=KB_EDIT_ANY, name="Edit Any KB", description="Can edit all knowledge bases")
    _seed_permission(
        db,
        code=KB_VIEW_ASSIGNED,
        name="View Assigned KB",
        description="Can view knowledge bases explicitly assigned to user",
    )
    _seed_permission(
        db,
        code=KB_EDIT_ASSIGNED,
        name="Edit Assigned KB",
        description="Can edit knowledge bases explicitly assigned to user",
    )

    _bind_role_permissions(
        db,
        role=admin_role,
        permission_codes={
            KB_VIEW_ANY,
            KB_EDIT_ANY,
        },
    )
    _bind_role_permissions(
        db,
        role=kb_admin_role,
        permission_codes={KB_VIEW_ANY, KB_EDIT_ANY},
    )
    _bind_role_permissions(
        db,
        role=user_role,
        permission_codes={KB_VIEW_ASSIGNED, KB_EDIT_ASSIGNED},
    )
    db.commit()


def assign_role_to_user(db: Session, *, user: User, role: Role) -> UserRoleAssignment:
    # Keep single-role semantics: clear historical assignments for this user first.
    db.execute(delete(UserRoleAssignment).where(UserRoleAssignment.user_id == user.id))

    assignment = UserRoleAssignment(user_id=user.id, role_id=role.id)
    db.add(assignment)

    # Sync the legacy primary role column used by require_roles-based checks.
    if role.name in BUILTIN_ROLE_NAMES:
        user.role = UserRole(role.name)
    else:
        # Custom roles are represented by assignment rows; keep primary enum at base user.
        user.role = UserRole.user
    db.add(user)

    # Keep Java backend user role aligned by username.
    _sync_java_xs_user_role(db, username=user.username, role_value=role.name)

    db.commit()
    db.refresh(assignment)
    return assignment


def resolve_role_by_identifier(db: Session, *, role_identifier: str) -> Role | None:
    normalized = role_identifier.strip().lower()
    if normalized.isdigit():
        return db.get(Role, int(normalized))
    return db.scalar(select(Role).where(Role.name == normalized))


def revoke_role_from_user(
    db: Session,
    *,
    user: User,
    role: Role,
) -> tuple[list[int], UserRole]:
    assignment = db.scalar(
        select(UserRoleAssignment).where(
            UserRoleAssignment.user_id == user.id,
            UserRoleAssignment.role_id == role.id,
        )
    )
    if assignment is None:
        return (list(), user.role)

    db.delete(assignment)
    db.flush()

    remaining_role_ids = list(
        db.scalars(
            select(UserRoleAssignment.role_id).where(UserRoleAssignment.user_id == user.id)
        ).all()
    )

    # Keep a minimum identity: if no extra role remains, fallback to base "user" role.
    if not remaining_role_ids and user.role != UserRole.user:
        user.role = UserRole.user
        db.add(user)

    # Revoke path keeps fallback role in Java table for consistency.
    _sync_java_xs_user_role(db, username=user.username, role_value=user.role.value)

    db.commit()
    db.refresh(user)
    return (remaining_role_ids, user.role)


def delete_custom_role(db: Session, *, role: Role) -> tuple[int, int]:
    removed_assignment_count = db.query(UserRoleAssignment).filter(UserRoleAssignment.role_id == role.id).count()
    removed_permission_binding_count = db.query(RolePermission).filter(RolePermission.role_id == role.id).count()

    db.execute(delete(UserRoleAssignment).where(UserRoleAssignment.role_id == role.id))
    db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
    db.delete(role)
    db.commit()

    return (removed_assignment_count, removed_permission_binding_count)


def grant_kb_permission(
    db: Session,
    *,
    knowledge_base_id: int,
    user_id: int,
    can_view: bool,
    can_edit: bool,
    granted_by_user_id: int | None,
) -> KnowledgeBasePermission:
    row = db.scalar(
        select(KnowledgeBasePermission).where(
            KnowledgeBasePermission.knowledge_base_id == knowledge_base_id,
            KnowledgeBasePermission.user_id == user_id,
        )
    )
    if row is None:
        row = KnowledgeBasePermission(
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            can_view=can_view or can_edit,
            can_edit=can_edit,
            granted_by_user_id=granted_by_user_id,
        )
    else:
        row.can_edit = can_edit
        row.can_view = can_view or can_edit
        row.granted_by_user_id = granted_by_user_id

    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _get_user_permission_codes(db: Session, *, user: User) -> set[str]:
    role_names = {user.role.value}
    extra_roles = db.scalars(
        select(Role.name)
        .join(UserRoleAssignment, UserRoleAssignment.role_id == Role.id)
        .where(UserRoleAssignment.user_id == user.id)
    ).all()
    role_names.update(extra_roles)

    codes = db.scalars(
        select(Permission.code)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(Role, Role.id == RolePermission.role_id)
        .where(Role.name.in_(role_names))
    ).all()
    return set(codes)


def can_view_kb(db: Session, *, current_user: User, kb: KnowledgeBase) -> bool:
    if current_user.role in {UserRole.admin, UserRole.kb_admin}:
        return True

    # Default: user can always view their own knowledge base
    if kb.owner_id == current_user.id:
        return True

    permission_codes = _get_user_permission_codes(db, user=current_user)
    if KB_VIEW_ANY in permission_codes:
        return True

    if KB_VIEW_ASSIGNED in permission_codes:
        explicit = db.scalar(
            select(KnowledgeBasePermission).where(
                KnowledgeBasePermission.knowledge_base_id == kb.id,
                KnowledgeBasePermission.user_id == current_user.id,
                KnowledgeBasePermission.can_view.is_(True),
            )
        )
        if explicit is not None:
            return True

    return False


def can_edit_kb(db: Session, *, current_user: User, kb: KnowledgeBase) -> bool:
    if current_user.role in {UserRole.admin, UserRole.kb_admin}:
        return True

    # Default: user can always edit their own knowledge base
    if kb.owner_id == current_user.id:
        return True

    permission_codes = _get_user_permission_codes(db, user=current_user)
    if KB_EDIT_ANY in permission_codes:
        return True

    if KB_EDIT_ASSIGNED in permission_codes:
        explicit = db.scalar(
            select(KnowledgeBasePermission).where(
                KnowledgeBasePermission.knowledge_base_id == kb.id,
                KnowledgeBasePermission.user_id == current_user.id,
                KnowledgeBasePermission.can_edit.is_(True),
            )
        )
        if explicit is not None:
            return True

    return False


def list_accessible_kb_ids(db: Session, *, current_user: User, edit: bool) -> set[int] | None:
    permission_codes = _get_user_permission_codes(db, user=current_user)

    if edit and (KB_EDIT_ANY in permission_codes or current_user.role in {UserRole.admin, UserRole.kb_admin}):
        return None
    if (not edit) and (KB_VIEW_ANY in permission_codes or current_user.role in {UserRole.admin, UserRole.kb_admin}):
        return None

    kb_ids: set[int] = set()

    # Always include user's own knowledge bases (default right)
    owned_ids = db.scalars(select(KnowledgeBase.id).where(KnowledgeBase.owner_id == current_user.id)).all()
    kb_ids.update(int(kb_id) for kb_id in owned_ids)

    if (edit and KB_EDIT_ASSIGNED in permission_codes) or ((not edit) and KB_VIEW_ASSIGNED in permission_codes):
        statement = select(KnowledgeBasePermission.knowledge_base_id).where(
            KnowledgeBasePermission.user_id == current_user.id,
            KnowledgeBasePermission.can_edit.is_(True) if edit else KnowledgeBasePermission.can_view.is_(True),
        )
        granted_ids = db.scalars(statement).all()
        kb_ids.update(int(kb_id) for kb_id in granted_ids)

    return kb_ids
