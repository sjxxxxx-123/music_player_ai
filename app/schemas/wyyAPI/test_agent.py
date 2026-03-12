import os

from langchain.agents import create_agent
from langchain_core.tools import Tool, StructuredTool
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from APItools import (
    search_song,
    search_suggest,
    get_song_lyric,
    get_album_detail,
    get_style_detail,
    get_similar_songs,
    get_singer_complete_info,
    get_song_artists, denglu,get_song_comments_by_id,get_song_comments_by_name
)
API_KEY = os.environ.get("API_KEY")
chatLLM = ChatOpenAI(
    api_key=API_KEY,
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    model="qwen3-max",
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
    PHONE_NUMBER = "18291009742"

    denglu(PHONE_NUMBER)
    agent = create_agents(chatLLM)
    res = agent.invoke({"messages": [HumanMessage("获取歌曲ID为186016的评论")]})
    print(res)
