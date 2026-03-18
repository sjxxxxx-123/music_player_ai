"""Chroma 向量库维度检查与修复工具。"""
import logging
from pathlib import Path

from app.core.chroma import get_chroma_client
from app.core.config import settings
from app.models.knowledge_base import KnowledgeBase
from sqlalchemy.orm import Session
from sqlalchemy import select

logger = logging.getLogger(__name__)


def check_and_fix_dimension_mismatch(db: Session | None = None) -> dict[str, any]:
    """
    检查 Chroma 集合的维度是否匹配当前 Embedding 模型。
    
    返回:
        {
            "status": "ok" | "warning" | "error",
            "collections_checked": int,
            "dimension_mismatches": list,
            "recommendations": list,
        }
    """
    result = {
        "status": "ok",
        "collections_checked": 0,
        "dimension_mismatches": [],
        "recommendations": [],
    }

    try:
        client = get_chroma_client()
        all_collections = client.list_collections()
        
        logger.info(f"开始检查 Chroma 集合维度: 共 {len(all_collections)} 个集合")
        result["collections_checked"] = len(all_collections)
        
        # 获取所有知识库的 collection names（如果有 DB）
        kb_collection_names = set()
        if db is not None:
            try:
                kbs = db.scalars(select(KnowledgeBase)).all()
                kb_collection_names = {kb.chroma_collection_name for kb in kbs}
                logger.info(f"知识库集合数: {len(kb_collection_names)}")
            except Exception as e:
                logger.warning(f"获取知识库信息失败: {str(e)}")
        
        # 检查每个集合的维度
        for collection in all_collections:
            col_name = collection.name
            try:
                # 尝试获取集合的元数据（通过查询一个向量来推断维度）
                metadata = collection.metadata or {}
                logger.info(f"检查集合 {col_name}: metadata={metadata}")
                
                # 如果集合为空，跳过
                if collection.count() == 0:
                    logger.info(f"  集合为空，跳过")
                    continue
                
                # 尝试获取一个向量来检查维度
                items = collection.get(limit=1, include=["embeddings"])
                if items.get("embeddings"):
                    actual_dim = len(items["embeddings"][0]) if items["embeddings"] else None
                    logger.info(f"  实际向量维度: {actual_dim}")
                    
                    # 检查是否为 BGE（768 维）
                    if actual_dim == 768:
                        logger.info(f"  ✅ 集合使用 BGE 模型（768 维）")
                    elif actual_dim == 1536:
                        logger.warning(f"  ⚠️  集合使用高维模型（1536 维，可能是 DashScope）")
                        result["dimension_mismatches"].append({
                            "collection": col_name,
                            "dimension": actual_dim,
                            "model_hint": "DashScope/qwen-text-embedding-v2"
                        })
                        result["status"] = "warning"
                    else:
                        logger.warning(f"  ⚠️  未知维度: {actual_dim}")
                        result["dimension_mismatches"].append({
                            "collection": col_name,
                            "dimension": actual_dim,
                            "model_hint": "unknown"
                        })
                        result["status"] = "warning"
                else:
                    logger.info(f"  无法获取向量维度")
            
            except Exception as e:
                logger.error(f"检查集合 {col_name} 时出错: {str(e)}")
        
        if result["dimension_mismatches"]:
            result["recommendations"].append(
                "维度不匹配：请确保 Embedding 模型与集合初始化时使用的模型一致。"
            )
            result["recommendations"].append(
                "本地 BGE 模型维度: 768，DashScope 模型维度: 1536"
            )
            result["recommendations"].append(
                "如需切换模型，建议删除旧集合重新建立，或联系技术支持进行迁移。"
            )
        
        logger.info(f"✅ 维度检查完成: {result}")
        return result
    
    except Exception as e:
        logger.error(f"维度检查失败: {str(e)}")
        result["status"] = "error"
        result["recommendations"].append(f"检查过程中出错: {str(e)}")
        return result


def log_embedding_model_info(model_type: str, model_backend: str) -> None:
    """记录使用的 Embedding 模型信息。"""
    models_info = {
        ("bge-base-zh-v1.5", "local"): {
            "dimension": 768,
            "provider": "BAAI",
            "cpu_friendly": True,
        },
        ("qwen-text-embedding-v2", "dashscope"): {
            "dimension": 1536,
            "provider": "Alibaba DashScope",
            "cpu_friendly": False,
        },
    }
    
    key = (model_type, model_backend)
    info = models_info.get(key, {"dimension": "unknown", "provider": "unknown"})
    
    logger.info("=" * 80)
    logger.info(f"当前 Embedding 模型: {model_type}")
    logger.info(f"  - Backend: {model_backend}")
    logger.info(f"  - 向量维度: {info.get('dimension')}")
    logger.info(f"  - 提供商: {info.get('provider')}")
    logger.info(f"  - CPU 友好: {info.get('cpu_friendly')}")
    logger.info("=" * 80)
