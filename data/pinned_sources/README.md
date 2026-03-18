# 置顶知识源目录

该目录用于存放“默认参与检索”的音乐推荐系统知识源。

建议放置内容：
- docs/: 业务规则、推荐策略、曲风标签、歌手风格说明、场景歌单说明
- tabular/: 歌单样本、歌曲标签表、推荐案例表、用户分群规则表

同步方式：
- API: POST /api/v1/knowledge-bases/pinned/sync
- 脚本: python scripts/sync_pinned_kb.py --username <用户名>

维护建议：
- Markdown 文档用于沉淀规则、说明、策略
- CSV 用于沉淀结构化标签、推荐案例
- 不要存放歌词全文，避免无必要的版权风险
