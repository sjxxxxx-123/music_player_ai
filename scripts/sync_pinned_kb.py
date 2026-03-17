from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select

from app.core.database import SessionLocal
from app.models.user import User
from app.services.pinned_kb_ingestion_service import sync_pinned_kb_from_sources


def main() -> None:
    parser = argparse.ArgumentParser(description="同步置顶知识库（多源抽取+清洗+双索引）")
    parser.add_argument("--username", required=True, help="用户名")
    parser.add_argument("--config", default=None, help="sources.yaml 路径，默认 config/sources.yaml")
    parser.add_argument("--index-mode", choices=["all", "vector", "keyword"], default="all")
    args = parser.parse_args()

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == args.username))
        if user is None:
            raise SystemExit(f"用户不存在: {args.username}")

        result = sync_pinned_kb_from_sources(
            db,
            owner=user,
            config_path=args.config,
            index_mode=args.index_mode,
        )

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
