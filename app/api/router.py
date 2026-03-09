from fastapi import APIRouter

from app.api.routes import auth, chat, knowledge_bases, users

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(knowledge_bases.router)
api_router.include_router(chat.router)
