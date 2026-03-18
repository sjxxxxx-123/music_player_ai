#!/usr/bin/env python3
"""快速诊断本地模型加载问题。"""
import sys
from pathlib import Path
import logging

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)

# 添加项目到路径
repo_root = Path(__file__).parent
sys.path.insert(0, str(repo_root))

from app.core.config import BASE_DIR, settings
import torch

print("=" * 80)
print("本地模型诊断")
print("=" * 80)

# 1. 检查配置
print("\n【配置检查】")
print(f"MODEL_ROOT_PATH: {settings.models.model_root_path}")
print(f"BASE_DIR: {BASE_DIR}")

model_config = [m for m in settings.models.embedding_models if m.name == "bge-base-zh-v1.5"][0]
print(f"\n配置的 BGE 模型:")
print(f"  - 名称: {model_config.name}")
print(f"  - 路径: {model_config.path}")
print(f"  - 维度: {model_config.dimension}")
print(f"  - Backend: {model_config.backend}")
print(f"  - 启用: {model_config.enabled}")

# 2. 检查路径存在性
print(f"\n【路径检查】")
configured_root = Path(settings.models.model_root_path)
if not configured_root.is_absolute():
    configured_root = (BASE_DIR / configured_root).resolve()
print(f"Model root（绝对路径）: {configured_root}")
print(f"  - 存在: {configured_root.exists()}")

# 检查配置的具体路径
model_path = Path(model_config.path)
if not model_path.is_absolute():
    model_path = (BASE_DIR / model_path).resolve()
print(f"配置的模型路径（绝对路径）: {model_path}")
print(f"  - 存在: {model_path.exists()}")

if model_path.exists():
    print(f"  - 是目录: {model_path.is_dir()}")
    if model_path.is_dir():
        files = list(model_path.iterdir())
        print(f"  - 文件数: {len(files)}")
        print(f"  - 包含 config.json: {'config.json' in [f.name for f in files]}")
        print(f"  - 包含 pytorch_model.bin: {'pytorch_model.bin' in [f.name for f in files]}")

# 3. 尝试加载模型
print(f"\n【模型加载测试】")
try:
    from sentence_transformers import SentenceTransformer
    
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"使用设备: {device}")
    print(f"开始加载模型: {model_path}")
    
    model = SentenceTransformer(
        model_name_or_path=str(model_path),
        device=device,
    )
    
    dim = model.get_sentence_embedding_dimension()
    print(f"✅ 模型加载成功!")
    print(f"  - 维度: {dim}")
    
    # 测试编码
    test_text = "这是一个测试句子"
    embedding = model.encode(test_text)
    print(f"  - 测试编码长度: {len(embedding)}")
    
except Exception as e:
    print(f"❌ 模型加载失败: {str(e)}")
    import traceback
    traceback.print_exc()

print("\n" + "=" * 80)
