from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.api.routes.qwen_proxy import router as qwen_proxy_router
from app.api.routes.unified_chat import router as unified_chat_router
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.models import Base
from app.services.auth_service import ensure_admin_user
from app.services.permission_service import ensure_builtin_rbac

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
        ensure_builtin_rbac(db)
        ensure_admin_user(db)
    
    # 检查 Embedding 模型和 Chroma 维度一致性
    try:
        from app.services.embedding_diagnostic import check_and_fix_dimension_mismatch, log_embedding_model_info
        from app.services.document_service import _get_embedding_model
        
        # 初始化并记录 Embedding 模型信息
        model, model_type, _ = _get_embedding_model()
        _embedding_model_backend = getattr(model, '_backend', None)
        if _embedding_model_backend is None:
            # 尝试从全局状态获取
            from app.services.document_service import _embedding_model_backend as backend_global
            _embedding_model_backend = backend_global
        
        log_embedding_model_info(model_type, _embedding_model_backend or "local")
        
        # 检查 Chroma 集合维度一致性
        with SessionLocal() as db:
            check_result = check_and_fix_dimension_mismatch(db)
            if check_result["status"] in {"warning", "error"}:
                import warnings
                msg = f"⚠️  Embedding 维度检查警告: {check_result}"
                warnings.warn(msg, RuntimeWarning)
    except Exception as e:
        import warnings
        warnings.warn(f"启动检查失败: {str(e)}", RuntimeWarning)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(api_router, prefix="/api/v1")
app.include_router(qwen_proxy_router)
app.include_router(unified_chat_router)


def _normalize_prefix(prefix: str) -> str:
    value = (prefix or "").strip()
    if not value:
        return ""
    if not value.startswith("/"):
        value = f"/{value}"
    return value.rstrip("/")


for raw_prefix in settings.app.external_prefix_aliases:
    alias = _normalize_prefix(raw_prefix)
    if not alias:
        continue

    # Compatibility aliases for upstream gateways that preserve external prefixes
    # (for example: /ai-api/api/v1/chat/completions).
    app.include_router(api_router, prefix=f"{alias}/api/v1", include_in_schema=False)
    app.include_router(qwen_proxy_router, prefix=alias, include_in_schema=False)
    app.include_router(unified_chat_router, prefix=alias, include_in_schema=False)
