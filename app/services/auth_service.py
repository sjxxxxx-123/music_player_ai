import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import get_password_hash, verify_password
from app.models.user import User, UserRole
from app.schemas.user import UserCreate


def get_user_by_username(db: Session, username: str) -> User | None:
    statement = select(User).where(User.username == username)
    return db.scalar(statement)


def get_user_by_email(db: Session, email: str) -> User | None:
    statement = select(User).where(User.email == email)
    return db.scalar(statement)


def authenticate_user(db: Session, username: str, password: str) -> User | None:
    user = get_user_by_username(db, username)
    if user is None:
        return None

    # Normal path: password_hash stores a supported hash format.
    if verify_password(password, user.password_hash):
        return user

    # Legacy compatibility: some manually inserted records may store plaintext
    # in password_hash. If matched, upgrade it to a secure hash immediately.
    if user.password_hash == password:
        user.password_hash = get_password_hash(password)
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    return None


def create_user(db: Session, payload: UserCreate, role: UserRole = UserRole.user) -> User:
    user = User(
        username=payload.username,
        email=payload.email,
        password_hash=get_password_hash(payload.password),
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def ensure_admin_user(db: Session) -> None:
    username = os.getenv("BOOTSTRAP_ADMIN_USERNAME")
    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD")
    email = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "admin@example.com")

    if not username or not password:
        return

    if get_user_by_username(db, username):
        return
    
    if get_user_by_email(db, email):
        return

    admin = User(
        username=username,
        email=email,
        password_hash=get_password_hash(password),
        role=UserRole.admin,
    )
    db.add(admin)
    db.commit()
