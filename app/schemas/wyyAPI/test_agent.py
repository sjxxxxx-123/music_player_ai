import os
from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_core.tools import Tool, StructuredTool
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
try:
    from .APItools import (
        search_song,
        search_suggest,
        get_song_lyric,
        get_album_detail,
        get_style_detail,
        get_similar_songs,
        get_singer_complete_info,
        get_song_artists,
        create_knowledge_base_local,
        list_knowledge_bases_local,
        update_knowledge_base_local,
        delete_knowledge_base_local,
        clone_knowledge_base_local,
        denglu,get_song_comments_by_id,get_song_comments_by_name
    )
except ImportError:
    from APItools import (
        search_song,
        search_suggest,
        get_song_lyric,
        get_album_detail,
        get_style_detail,
        get_similar_songs,
        get_singer_complete_info,
        get_song_artists,
        create_knowledge_base_local,
        list_knowledge_bases_local,
        update_knowledge_base_local,
        delete_knowledge_base_local,
        clone_knowledge_base_local,
        denglu,get_song_comments_by_id,get_song_comments_by_name
    )

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(CURRENT_DIR, "..", "..", ".."))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

API_KEY = (
    os.getenv("OPENAI_API_KEY")
    or os.getenv("QWEN_API_KEY")
    or os.getenv("API_KEY")
)
BASE_URL = (
    os.getenv("OPENAI_BASE_URL")
    or os.getenv("QWEN_BASE_URL")
    or "https://dashscope.aliyuncs.com/compatible-mode/v1"
)
MODEL_NAME = (
    os.getenv("OPENAI_MODEL")
    or os.getenv("QWEN_MODEL")
    or "qwen3.5-plus"
)

if not API_KEY:
    raise RuntimeError("缺少 API Key，请在 .env 中配置 OPENAI_API_KEY 或 QWEN_API_KEY")

chatLLM = ChatOpenAI(
    api_key=API_KEY,
    base_url=BASE_URL,
    model=MODEL_NAME,
    temperature=0
)
def create_agents(chatLLM):
    """
    创建LangChain agent，使用APItool.py中的所有功能函数作为工具
    :param chatLLM: 聊天语言模型
    :return: 创建好的agent
    """
    tools = [
        # 音乐搜索相关工具
        Tool(
            name="search_song",
            func=search_song,
            description="搜索歌曲，参数keyword为搜索关键词，返回搜索结果列表，并将相关数据存入数据库"
        ),
        Tool(
            name="search_suggest",
            func=search_suggest,
            description="获取搜索建议，参数keywords为搜索关键词，返回包含单曲、歌手、歌单信息的搜索建议"
        ),
        # 音乐详情相关工具
        Tool(
            name="get_song_lyric",
            func=get_song_lyric,
            description="获取歌曲歌词，参数song_id为歌曲ID，返回歌曲的歌词信息"
        ),
        Tool(
            name="get_album_detail",
            func=get_album_detail,
            description="获取专辑详情，参数album_id为专辑ID，返回专辑的详细信息"
        ),
        Tool(
            name="get_singer_complete_info",
            func=get_singer_complete_info,
            description="获取歌手完整信息，参数singer_id为歌手ID，返回歌手的详细信息、热门单曲、专辑等"
        ),
        # 相似内容相关工具
        Tool(
            name="get_similar_songs",
            func=get_similar_songs,
            description="获取相似歌曲，参数song_id为歌曲ID，返回与该歌曲相似的歌曲列表"
        ),
        # 曲风相关工具
        Tool(
            name="get_style_detail",
            func=get_style_detail,
            description="获取曲风详情，参数style_name为曲风名称，返回该曲风的描述、歌曲和专辑信息"
        ),
        Tool(
            name="get_song_artists",
            func=get_song_artists,
            description="根据歌曲 ID 查询对应的歌手 ID 和名称，参数 song_ids 为歌曲 ID（支持多个，用逗号分隔）"
        ),
        # 本地知识库管理工具
        Tool(
            name="create_knowledge_base_local",
            func=create_knowledge_base_local,
            description="在本地数据库与 Chroma 创建知识库。参数示例：name、description、department、owner_name、owner_id、embedding_model_name"
        ),
        Tool(
            name="list_knowledge_bases_local",
            func=list_knowledge_bases_local,
            description="查询本地知识库列表。支持 name/department/status/created_after/created_before/include_deleted 筛选"
        ),
        Tool(
            name="update_knowledge_base_local",
            func=update_knowledge_base_local,
            description="更新本地知识库信息。参数示例：kb_id、name、description、department、owner_name、embedding_model_name、status"
        ),
        Tool(
            name="delete_knowledge_base_local",
            func=delete_knowledge_base_local,
            description="删除本地知识库。参数：kb_id，mode=logical|physical"
        ),
        Tool(
            name="clone_knowledge_base_local",
            func=clone_knowledge_base_local,
            description="克隆本地知识库。参数示例：source_kb_id、new_name、description、department、owner_name、owner_id、embedding_model_name、include_documents、include_vectors"
        ),
        Tool(
            name="get_song_comments_by_id",
            func=get_song_comments_by_id,
            description="根据歌曲 ID 查询歌曲的评论，参数 song_id 为歌曲 ID"
        ),
        StructuredTool.from_function(
            func=get_song_comments_by_name,
            name="get_song_comments_by_name",
            description="通过歌曲名（可附带歌手名）搜索歌曲的评论。参数 song_name 为字符串（必选），artist 为歌手名（可选）。"
        ),

    ]
    agent = create_agent(chatLLM, tools)
    return agent
if __name__ == '__main__':
    PHONE_NUMBER = "18291009742"  # 替换为你的手机号

    logged_in = denglu(PHONE_NUMBER)
    if not logged_in:
        print("⚠️ 未完成网易云登录，后续需要登录态的工具可能不可用。")

    agent = create_agents(chatLLM)
    res = agent.invoke({"messages": [HumanMessage("搜索歌曲稻香")]})