from fastapi import APIRouter

from app.api.routes import auth, chat, knowledge_bases, permissions, system_settings, users

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(permissions.router)
api_router.include_router(knowledge_bases.router)
api_router.include_router(chat.router)
api_router.include_router(system_settings.router)
