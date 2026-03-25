from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class RoleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    permission_codes: list[str] = Field(default_factory=list)


class RoleRead(BaseModel):
    id: int
    name: str
    description: str | None
    is_system: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RoleListItemRead(BaseModel):
    id: int
    name: str
    description: str | None
    is_system: bool
    created_at: datetime
    permission_codes: list[str]
    assigned_user_count: int


class UserRoleRevokeResultRead(BaseModel):
    user_id: int
    revoked_role_id: int
    revoked_role_name: str
    primary_role: str
    remaining_role_ids: list[int]


class RoleDeleteResultRead(BaseModel):
    deleted_role_id: int
    deleted_role_name: str
    removed_assignment_count: int
    removed_permission_binding_count: int


class PermissionOptionRead(BaseModel):
    id: int
    code: str
    name: str
    description: str | None

    model_config = ConfigDict(from_attributes=True)


class UserRoleAssignRequest(BaseModel):
    role_id: int


class UserRoleAssignmentRead(BaseModel):
    id: int
    user_id: int
    role_id: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class KBPermissionGrantRequest(BaseModel):
    user_id: int
    can_view: bool = True
    can_edit: bool = False


class KBPermissionRead(BaseModel):
    id: int
    knowledge_base_id: int
    user_id: int
    can_view: bool
    can_edit: bool
    granted_by_user_id: int | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class KBPermissionMatrixItemRead(BaseModel):
    user_id: int
    username: str
    email: str
    is_owner: bool
    grant_id: int | None
    granted_can_view: bool
    granted_can_edit: bool
    effective_can_view: bool
    effective_can_edit: bool


class UserKBPermissionItemRead(BaseModel):
    knowledge_base_id: int
    knowledge_base_name: str
    grant_id: int | None
    can_view: bool
    can_edit: bool
