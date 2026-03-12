from __future__ import annotations

import os
from typing import Any

import requests

_NETEASE_BASE_URL = (
    os.getenv("WYY_API_BASE_URL")
    or os.getenv("NETEASE_API_BASE_URL")
    or "http://localhost:3000"
).rstrip("/")


def _request_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        response = requests.get(f"{_NETEASE_BASE_URL}{path}", params=params or {}, timeout=15)
        response.raise_for_status()
        payload = response.json()
        return {"success": True, "data": payload}
    except Exception as exc:
        return {
            "success": False,
            "error": f"网易云接口调用失败: {exc}",
            "path": path,
            "base_url": _NETEASE_BASE_URL,
        }


def search_song(*, keyword: str, limit: int = 10) -> dict[str, Any]:
    if not keyword.strip():
        return {"success": False, "error": "keyword 不能为空"}

    rows = _request_get("/search", {"keywords": keyword.strip(), "type": 1, "limit": max(1, min(limit, 30))})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    songs = data.get("result", {}).get("songs", []) or []
    items: list[dict[str, Any]] = []
    for song in songs:
        artists = [a.get("name") for a in (song.get("artists") or song.get("ar") or []) if a.get("name")]
        album = song.get("album") or song.get("al") or {}
        items.append(
            {
                "id": song.get("id"),
                "name": song.get("name"),
                "artists": artists,
                "album": album.get("name"),
                "duration_ms": song.get("duration") or song.get("dt"),
                "popularity": song.get("popularity") or song.get("pop"),
            }
        )

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "keyword": keyword,
        "count": len(items),
        "songs": items,
    }


def get_song_lyric(*, song_id: int) -> dict[str, Any]:
    if song_id <= 0:
        return {"success": False, "error": "song_id 必须为正整数"}

    rows = _request_get("/lyric", {"id": song_id})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    lyric = (data.get("lrc") or {}).get("lyric", "")
    tlyric = (data.get("tlyric") or {}).get("lyric", "")
    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "song_id": song_id,
        "lyric": lyric,
        "translated_lyric": tlyric,
    }


def get_album_detail(*, album_id: int) -> dict[str, Any]:
    if album_id <= 0:
        return {"success": False, "error": "album_id 必须为正整数"}

    rows = _request_get("/album", {"id": album_id})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    album = data.get("album", {}) or {}
    songs = data.get("songs", []) or []
    song_items = []
    for song in songs[:30]:
        song_items.append(
            {
                "id": song.get("id"),
                "name": song.get("name"),
                "artists": [a.get("name") for a in song.get("ar", []) if a.get("name")],
                "duration_ms": song.get("dt"),
            }
        )

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "album": {
            "id": album.get("id", album_id),
            "name": album.get("name"),
            "artist": (album.get("artist") or {}).get("name"),
            "publish_time": album.get("publishTime"),
            "size": album.get("size"),
            "company": album.get("company"),
            "description": album.get("description"),
        },
        "songs_count": len(song_items),
        "songs": song_items,
    }


def get_artist_info(*, singer_id: int) -> dict[str, Any]:
    if singer_id <= 0:
        return {"success": False, "error": "singer_id 必须为正整数"}

    artists_resp = _request_get("/artists", {"id": singer_id})
    detail_resp = _request_get("/artist/detail", {"id": singer_id})
    desc_resp = _request_get("/artist/desc", {"id": singer_id})

    if not artists_resp["success"]:
        return artists_resp

    artists_data = artists_resp.get("data", {})
    if artists_data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {artists_data.get('code')}"}

    artist = artists_data.get("artist", {}) or {}
    detail_artist = (
        (detail_resp.get("data", {}) if detail_resp.get("success") else {})
        .get("data", {})
        .get("artist", {})
    )
    desc = ((desc_resp.get("data", {}) if desc_resp.get("success") else {}).get("desc", "") or "").strip()

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "artist": {
            "id": singer_id,
            "name": artist.get("name") or detail_artist.get("name"),
            "pic_url": artist.get("picUrl") or detail_artist.get("picUrl"),
            "img1v1_url": artist.get("img1v1Url") or detail_artist.get("img1v1Url"),
            "description": desc,
        },
    }


def get_similar_songs(*, song_id: int, limit: int = 10) -> dict[str, Any]:
    if song_id <= 0:
        return {"success": False, "error": "song_id 必须为正整数"}

    rows = _request_get("/simi/song", {"id": song_id})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    songs = data.get("songs", []) or []
    items: list[dict[str, Any]] = []
    for song in songs[: max(1, min(limit, 30))]:
        items.append(
            {
                "id": song.get("id"),
                "name": song.get("name"),
                "artists": [a.get("name") for a in song.get("artists", []) if a.get("name")],
                "album": (song.get("album") or {}).get("name"),
                "duration_ms": song.get("duration"),
                "popularity": song.get("popularity"),
            }
        )

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "song_id": song_id,
        "count": len(items),
        "similar_songs": items,
    }


def search_suggest(*, keywords: str) -> dict[str, Any]:
    if not keywords.strip():
        return {"success": False, "error": "keywords 不能为空"}

    rows = _request_get("/search/suggest", {"keywords": keywords.strip()})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    result = data.get("result", {}) or {}
    albums = result.get("albums", []) or []
    songs = result.get("songs", []) or []

    album_items = [
        {
            "id": x.get("id"),
            "name": x.get("name"),
            "artist": (x.get("artist") or {}).get("name"),
        }
        for x in albums[:20]
    ]
    song_items = [
        {
            "id": x.get("id"),
            "name": x.get("name"),
            "artists": [a.get("name") for a in x.get("artists", []) if a.get("name")],
            "album": (x.get("album") or {}).get("name"),
        }
        for x in songs[:20]
    ]

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "keywords": keywords,
        "albums": album_items,
        "songs": song_items,
        "order": result.get("order", []),
    }


def get_song_artists(*, song_ids: list[int]) -> dict[str, Any]:
    normalized = [sid for sid in song_ids if isinstance(sid, int) and sid > 0]
    if not normalized:
        return {"success": False, "error": "song_ids 不能为空，且必须是正整数列表"}

    ids_arg = ",".join(str(x) for x in normalized)
    rows = _request_get("/song/detail", {"ids": ids_arg})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    songs = data.get("songs", []) or []
    payload = []
    for song in songs:
        payload.append(
            {
                "song_id": song.get("id"),
                "song_name": song.get("name"),
                "artists": [{"id": a.get("id"), "name": a.get("name")} for a in song.get("ar", [])],
            }
        )

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "songs": payload,
    }


def get_song_comments_by_id(*, song_id: int, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    if song_id <= 0:
        return {"success": False, "error": "song_id 必须为正整数"}

    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    rows = _request_get("/comment/music", {"id": song_id, "limit": bounded_limit, "offset": bounded_offset})
    if not rows["success"]:
        return rows

    data = rows["data"]
    if data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {data.get('code')}"}

    comments = data.get("comments", []) or []
    simplified: list[dict[str, Any]] = []
    for item in comments:
        user = item.get("user") or {}
        simplified.append(
            {
                "comment_id": item.get("commentId"),
                "user_id": user.get("userId"),
                "nickname": user.get("nickname"),
                "avatar": user.get("avatarUrl"),
                "content": item.get("content"),
                "time": item.get("time"),
                "liked_count": item.get("likedCount"),
                "reply_count": item.get("replyCount"),
            }
        )

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "song_id": song_id,
        "total": data.get("total", 0),
        "count": len(simplified),
        "comments": simplified,
    }


def get_song_comments_by_name(
    *,
    song_name: str,
    artist: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    normalized_name = (song_name or "").strip()
    if not normalized_name:
        return {"success": False, "error": "song_name 不能为空"}

    keyword = f"{artist} {normalized_name}".strip() if artist else normalized_name
    search_rows = _request_get("/search", {"keywords": keyword, "type": 1, "limit": 5, "offset": 0})
    if not search_rows["success"]:
        return search_rows

    search_data = search_rows["data"]
    if search_data.get("code") != 200:
        return {"success": False, "error": f"接口状态异常: {search_data.get('code')}"}

    songs = search_data.get("result", {}).get("songs", []) or []
    if not songs:
        return {
            "success": False,
            "error": "未找到相关歌曲",
            "base_url": _NETEASE_BASE_URL,
            "song_name": normalized_name,
            "artist": artist,
        }

    candidates: list[dict[str, Any]] = []
    for song in songs:
        candidates.append(
            {
                "id": song.get("id"),
                "name": song.get("name"),
                "artists": [a.get("name") for a in (song.get("artists") or song.get("ar") or []) if a.get("name")],
                "album": (song.get("album") or song.get("al") or {}).get("name"),
            }
        )

    first_song = songs[0] or {}
    target_id = first_song.get("id")
    if not isinstance(target_id, int) or target_id <= 0:
        return {"success": False, "error": "搜索结果中缺少有效歌曲ID"}

    comments_payload = get_song_comments_by_id(song_id=target_id, limit=limit, offset=offset)
    if not comments_payload.get("success"):
        comments_payload["candidates"] = candidates
        return comments_payload

    return {
        "success": True,
        "base_url": _NETEASE_BASE_URL,
        "song_id": target_id,
        "song_name": first_song.get("name"),
        "artist": ", ".join(
            [a.get("name") for a in (first_song.get("artists") or first_song.get("ar") or []) if a.get("name")]
        ),
        "total": comments_payload.get("total", 0),
        "count": comments_payload.get("count", 0),
        "comments": comments_payload.get("comments", []),
        "candidates": candidates,
    }
