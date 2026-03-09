from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.api.routes.chat import router as chat_router
from app.api.routes.qwen_proxy import router as qwen_proxy_router
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.models import Base
from app.services.auth_service import ensure_admin_user

app = FastAPI(title=settings.app.name, version=settings.app.version)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors.allow_origins,
    allow_credentials=True,
    allow_methods=settings.cors.allow_methods,
    allow_headers=settings.cors.allow_headers,
)


@app.on_event("startup")
def on_startup() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        ensure_admin_user(db)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(api_router, prefix="/api/v1")
app.include_router(chat_router)
app.include_router(qwen_proxy_router)
