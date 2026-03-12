import os
import requests
import time
import pickle
from typing import Dict, Any, Optional, List
import pymysql

# 配置保持不变
DB_CONFIG = {
    'host': os.getenv('DB_HOST', 'localhost'),
    'port': int(os.getenv('DB_PORT', 3306)),
    'user': os.getenv('DB_USER', 'root'),
    'password': os.getenv('DB_PASSWORD', '024513'),
    'database': os.getenv('DB_NAME', 'music'),
    'charset': 'utf8mb4'
}

def get_db_connection():
    return pymysql.connect(**DB_CONFIG)

BASE_URL = "http://localhost:3000"
GLOBAL_COOKIE = ""
COOKIE_FILE = "netease_cookie.pkl"

def save_cookie_to_file():
    """将Cookie保存到本地文件"""
    if not GLOBAL_COOKIE:
        print("⚠️  无有效Cookie，跳过保存")
        return
    try:
        with open(COOKIE_FILE, "wb") as f:
            pickle.dump({"cookie": GLOBAL_COOKIE, "save_time": time.time()}, f)
        print(f"✅ Cookie已保存到本地文件：{COOKIE_FILE}")
    except Exception as e:
        print(f"❌ 保存Cookie失败：{str(e)}")

def load_cookie_from_file():
    """从本地文件加载Cookie"""
    global GLOBAL_COOKIE
    if not os.path.exists(COOKIE_FILE):
        print("⚠️  未找到本地Cookie文件，需要重新登录")
        return False
    try:
        with open(COOKIE_FILE, "rb") as f:
            cookie_data = pickle.load(f)
        # 检查Cookie是否过期（默认7天有效期，可调整）
        if time.time() - cookie_data["save_time"] > 7 * 24 * 3600:
            print("⚠️  Cookie已过期（超过7天），需要重新登录")
            os.remove(COOKIE_FILE)
            return False
        GLOBAL_COOKIE = cookie_data["cookie"]
        print(f"✅ 从本地加载Cookie成功（片段）：{GLOBAL_COOKIE[:50]}...")
        return True
    except Exception as e:
        print(f"❌ 加载Cookie失败：{str(e)}")
        return False

def _request_api(path: str, method: str = "POST", data: Dict = None) -> Dict:
    headers = {"Cookie": GLOBAL_COOKIE} if GLOBAL_COOKIE else {}
    try:
        if method == "GET":
            resp = requests.get(f"{BASE_URL}{path}", params=data, headers=headers, timeout=15)
        else:
            resp = requests.post(f"{BASE_URL}{path}", json=data if data else {}, headers=headers, timeout=15)
        resp.raise_for_status()
        return {"success": True, "data": resp.json()}
    except Exception as e:
        return {"success": False, "error": str(e)}

def send_sms_captcha(phone: str) -> bool:
    """发送短信验证码"""
    result = _request_api("/captcha/sent", data={"phone": phone, "timestamp": int(time.time()*1000)})
    if result["success"] and result["data"]["code"] == 200:
        print(f"✅ 验证码已发送到手机号 {phone}")
        return True
    else:
        print(f"❌ 发送验证码失败：{result['data'].get('msg', result['error'])}")
        return False

def login_by_captcha(phone: str, captcha: str) -> bool:
    """手机号验证码登录"""
    global GLOBAL_COOKIE
    result = _request_api(
        "/login/cellphone",
        data={"phone": phone, "captcha": captcha, "timestamp": int(time.time()*1000)}
    )
    if result["success"] and result["data"]["code"] == 200:
        GLOBAL_COOKIE = result["data"].get("cookie", "")
        user_info = result["data"].get("profile", {})
        print(f"🎉 登录成功！")
        print(f"👤 用户名：{user_info.get('nickname', '未知')}")
        print(f"🆔 用户ID：{user_info.get('userId', '未知')}")
        print("="*60)
        save_cookie_to_file()  # 登录成功后自动保存Cookie
        return True
    else:
        print(f"❌ 登录失败：{result['data'].get('msg', result['error'])}")
        return False

# ---------------------- 验证登录态（业务接口） ----------------------
def test_login_api():
    if not GLOBAL_COOKIE:
        print("❌ 未登录，无法调用接口")
        return
    # 调用用户歌单接口验证
    result = _request_api("/user/playlist", data={"uid": "0"})
    if result["success"]:
        print("\n✅ 登录态验证成功！")
        playlists = result["data"].get("playlist", [])
        if playlists:
            print(f"📜 你的歌单列表（前3个）：")
            for idx, pl in enumerate(playlists[:3]):
                print(f"  {idx+1}. {pl.get('name')}（歌曲数：{pl.get('trackCount')}）")
        else:
            print(f"📜 暂无创建的歌单")
    else:
        print(f"\n❌ 登录态验证失败：{result['error']}")
def denglu(phone:str):
    if load_cookie_from_file():
        # 加载成功，直接验证登录态
        test_login_api()
    else:
        if not send_sms_captcha(phone):
            exit("❌ 发送验证码失败，程序退出")
        # 2. 输入验证码
        captcha = input("📱 请输入收到的验证码：").strip()
        while not captcha.isdigit():
            captcha = input("❌ 验证码必须是数字，请重新输入：").strip()
        # 3. 执行登录
        if not login_by_captcha(phone, captcha):
            exit("❌ 登录失败，程序退出")
        # 4. 验证登录态
        test_login_api()

def download_song(song_i: str, level: str = "exhigh") -> Dict:
    """
    下载歌曲并更新数据库中的 source_data 字段。
    返回: {"success": bool, "file_path": str, "song_id": int, "error": str (可选)}
    """
    import os
    song_id = int(song_i)

    # 参数校验
    if song_id <= 0:
        return {"success": False, "error": f"歌曲ID {song_id} 必须为正整数"}

    valid_levels = ["standard", "higher", "exhigh", "lossless", "hires", "jyeffect", "sky", "dolby", "jymaster"]
    if level not in valid_levels:
        return {"success": False, "error": f"音质等级 {level} 无效"}

    # 内部请求函数
    def _req(path: str, params: Dict = None) -> Optional[Dict]:
        try:
            headers = {"Cookie": GLOBAL_COOKIE} if GLOBAL_COOKIE else {}
            headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": "https://music.163.com/"
            })
            resp = requests.get(f"{BASE_URL}{path}", params=params, headers=headers, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return None

    # 获取下载链接
    download_data = _req("/song/download/url/v1", {"id": song_id, "level": level})
    download_url = None
    if download_data and download_data.get("code") == 200:
        data = download_data.get("data")
        if data:
            song_info = data if isinstance(data, dict) else (data[0] if isinstance(data, list) and data else None)
            if song_info:
                download_url = song_info.get("url")

    if not download_url:
        # 尝试试听接口
        play_data = _req("/song/url/v1", {"id": song_id, "level": level})
        if play_data and play_data.get("code") == 200:
            data = play_data.get("data")
            if data:
                song_info = data if isinstance(data, dict) else (data[0] if isinstance(data, list) and data else None)
                if song_info:
                    download_url = song_info.get("url")

    if not download_url:
        return {"success": False, "error": "未获取到下载链接"}

    # 创建下载目录
    download_dir = "music_MP3"
    os.makedirs(download_dir, exist_ok=True)

    # 获取歌曲名称
    song_info_data = _req("/song/detail", {"ids": song_id})
    song_name = f"song_{song_id}"
    if song_info_data and song_info_data.get("code") == 200:
        songs = song_info_data.get("songs", [])
        if songs:
            song_name = songs[0].get("name", f"song_{song_id}")

    # 下载文件
    file_path = None
    try:
        headers = {"Cookie": GLOBAL_COOKIE} if GLOBAL_COOKIE else {}
        headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"})
        response = requests.get(download_url, headers=headers, timeout=30)
        response.raise_for_status()
        file_path = os.path.join(download_dir, f"{song_name}.mp3")
        with open(file_path, "wb") as f:
            f.write(response.content)
    except Exception as e:
        return {"success": False, "error": f"下载失败: {str(e)}"}

    # 更新数据库
    try:
        conn = pymysql.connect(**DB_CONFIG)
        with conn.cursor() as cursor:
            sql = "UPDATE xs_music SET source_data = %s WHERE wyy_id = %s"
            cursor.execute(sql, (file_path, song_id))
            affected = cursor.rowcount
        conn.commit()
    except Exception as e:
        return {"success": False, "error": f"数据库更新失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

    return {"success": True, "file_path": file_path, "song_id": song_id, "updated": affected > 0}


def search_song(keyword: str) -> Dict:
    """
    搜索歌曲，存储前5首及歌手信息，并触发歌词、下载和歌手详情补全。
    返回: {
        "success": bool,
        "keyword": str,
        "songs_stored": List[{"id": int, "name": str}],
        "singer_ids": List[int],
        "error": str (可选)
    }
    """
    if not keyword:
        return {"success": False, "error": "搜索关键词不能为空"}

    result = _request_api("/search", method="GET", data={"keywords": keyword})
    if not result["success"]:
        return {"success": False, "error": result["error"]}

    songs = result["data"]["result"].get("songs", [])
    if not songs:
        return {"success": True, "keyword": keyword, "songs_stored": [], "singer_ids": []}

    all_singer_ids = set()
    song_items = []

    for idx, song in enumerate(songs[:5]):
        song_id = song.get('id')
        name = song.get('name')
        if not song_id or not name:
            continue

        album = song.get('album', {})
        img_url = album.get('picUrl')
        if not img_url and album.get('picId'):
            pic_id = album.get('picId')
            img_url = f"https://p4.music.126.net/{pic_id}/{pic_id}.jpg?param=300x300"

        duration = song.get('duration', 0)
        source = 'netease'
        source_data = str(song_id)

        conn = None
        try:
            conn = pymysql.connect(**DB_CONFIG)
            with conn.cursor() as cursor:
                song_sql = """
                    INSERT INTO xs_music (name, img_url, duration, source, source_data, wyy_id)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        id = LAST_INSERT_ID(id),
                        name = VALUES(name),
                        img_url = VALUES(img_url),
                        duration = VALUES(duration),
                        wyy_id = VALUES(wyy_id)
                """
                cursor.execute(song_sql, (name, img_url, duration, source, source_data, song_id))
                music_db_id = cursor.lastrowid

                artists = song.get('artists', [])
                for artist in artists:
                    wyy_artist_id = artist.get('id')
                    artist_name = artist.get('name')
                    if not wyy_artist_id or not artist_name:
                        continue
                    artist_img = artist.get('img1v1Url')
                    all_singer_ids.add(wyy_artist_id)

                    singer_sql = """
                        INSERT INTO xs_singer (wyy_id, name, img1v1_url)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            id = LAST_INSERT_ID(id),
                            name = VALUES(name),
                            img1v1_url = VALUES(img1v1_url)
                    """
                    cursor.execute(singer_sql, (wyy_artist_id, artist_name, artist_img))
                    singer_db_id = cursor.lastrowid

                    relation_sql = """
                        INSERT INTO xs_singer_music (singer, music)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE id = id
                    """
                    cursor.execute(relation_sql, (singer_db_id, music_db_id))

            conn.commit()
            song_items.append({"id": song_id, "name": name})
        except Exception as e:
            if conn:
                conn.rollback()
            # 记录错误但不中断
        finally:
            if conn:
                conn.close()

    # 后续处理（歌词、下载、歌手详情）
    for item in song_items:
        try:
            get_song_lyric(item["id"])
            time.sleep(0.5)
            download_song(str(item["id"]), "exhigh")
            time.sleep(1)
        except Exception:
            pass  # 静默处理

    for singer_id in all_singer_ids:
        try:
            get_singer_complete_info(singer_id)
            time.sleep(0.5)
        except Exception:
            pass

    return {
        "success": True,
        "keyword": keyword,
        "songs_stored": song_items,
        "singer_ids": list(all_singer_ids)
    }


def get_song_artists(song_ids: str) -> Dict:
    """
    根据歌曲 ID 查询对应的歌手信息。
    返回: {
        "success": bool,
        "songs": List[{"song_id": int, "song_name": str, "artists": List[{"id": int, "name": str}]}],
        "error": str (可选)
    }
    """
    if not song_ids:
        return {"success": False, "error": "歌曲 ID 不能为空"}

    result = _request_api("/song/detail", method="GET", data={"ids": song_ids})
    if not result["success"]:
        return {"success": False, "error": result["error"]}

    api_data = result["data"]
    if api_data.get("code") != 200:
        return {"success": False, "error": f"接口返回异常，状态码：{api_data.get('code')}"}

    songs = api_data.get("songs", [])
    if not songs:
        return {"success": True, "songs": []}

    output = []
    for song in songs:
        song_info = {
            "song_id": song.get("id"),
            "song_name": song.get("name"),
            "artists": [
                {"id": artist.get("id"), "name": artist.get("name")}
                for artist in song.get("ar", [])
            ]
        }
        output.append(song_info)

    return {"success": True, "songs": output}


def get_singer_complete_info(singer_id: int) -> Dict:
    """
    获取歌手完整信息并存入数据库。
    """
    if not isinstance(singer_id, int) or singer_id <= 0:
        return {"success": False, "error": f"歌手ID {singer_id} 必须为正整数"}

    singer_data = {
        'wyy_id': singer_id,
        'name': None,
        'img_url': None,
        'img1v1_url': None,
        'description': None
    }

    # 1. 从 /artists 获取基础信息（名称和图片）
    artists_resp = _request_api("/artists", method="GET", data={"id": singer_id})
    if artists_resp["success"] and artists_resp["data"].get("code") == 200:
        artist = artists_resp["data"].get("artist", {})
        singer_data['name'] = artist.get("name")
        singer_data['img_url'] = artist.get("picUrl")
        singer_data['img1v1_url'] = artist.get("img1v1Url")

    # 2. 从 /artist/detail 补充信息（包括简介）
    detail_resp = _request_api("/artist/detail", method="GET", data={"id": singer_id})
    if detail_resp["success"] and detail_resp["data"].get("code") == 200:
        detail = detail_resp["data"].get("data", {}).get("artist", {})
        # 图片（如果之前未获取到）
        if not singer_data['img_url']:
            singer_data['img_url'] = detail.get("picUrl")
        if not singer_data['img1v1_url']:
            singer_data['img1v1_url'] = detail.get("img1v1Url")
        # 简介：优先使用 briefDesc
        brief_desc = detail.get("briefDesc")
        if brief_desc:
            singer_data['description'] = brief_desc.strip()

    # 3. 如果 briefDesc 为空，再尝试从 /artist/desc 获取
    if not singer_data['description']:
        desc_resp = _request_api("/artist/desc", method="GET", data={"id": singer_id})
        if desc_resp["success"] and desc_resp["data"].get("code") == 200:
            singer_data['description'] = desc_resp["data"].get("desc", "").strip()
        if not singer_data['description']:
            singer_data['description'] = "暂无介绍"

    # 4. 存入数据库（保持不变）
    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG)
        with conn.cursor() as cursor:
            sql = """
                INSERT INTO xs_singer (wyy_id, name, img_url, img1v1_url, description)
                VALUES (%s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    id = LAST_INSERT_ID(id),
                    name = VALUES(name),
                    img_url = VALUES(img_url),
                    img1v1_url = VALUES(img1v1_url),
                    description = VALUES(description)
            """
            cursor.execute(sql, (
                singer_id,
                singer_data['name'],
                singer_data['img_url'],
                singer_data['img1v1_url'],
                singer_data['description']
            ))
        conn.commit()
    except Exception as e:
        return {"success": False, "error": f"存入数据库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

    return {
        "success": True,
        "singer_id": singer_id,
        "data": singer_data
    }
def get_song_lyric(song_id: int) -> Dict:
    """
    获取歌曲歌词并存入数据库。
    返回: {
        "success": bool,
        "song_id": int,
        "lyric": str,
        "parsed": List[{"time": str, "content": str}],
        "error": str (可选)
    }
    """
    if not isinstance(song_id, int) or song_id <= 0:
        return {"success": False, "error": "歌曲ID必须是正整数"}

    params = {"id": song_id}
    result = _request_api("/lyric", method="GET", data=params)

    if not result["success"]:
        return {"success": False, "error": f"调用歌词接口失败：{result['error']}"}

    api_data = result["data"]
    if api_data.get("code") != 200:
        return {"success": False, "error": f"接口返回异常，状态码：{api_data.get('code')}"}

    raw_lyric = api_data.get("lrc", {}).get("lyric", "")
    parsed = []
    if raw_lyric:
        import re
        lyric_pattern = re.compile(r"\[(\d{2}:\d{2}\.\d{3})\]\s*(.*)")
        matches = lyric_pattern.findall(raw_lyric)
        for time_str, content in matches:
            if content.strip():
                parsed.append({"time": time_str, "content": content.strip()})

    # 存入数据库
    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG)
        with conn.cursor() as cursor:
            sql = "UPDATE xs_music SET lyric = %s WHERE wyy_id = %s"
            cursor.execute(sql, (raw_lyric, song_id))
        conn.commit()
    except Exception as e:
        return {"success": False, "error": f"歌词存入数据库失败：{str(e)}"}
    finally:
        if conn:
            conn.close()

    return {
        "success": True,
        "song_id": song_id,
        "lyric": raw_lyric,
        "parsed": parsed
    }


def get_album_detail(album_id: int) -> Dict:
    """
    获取专辑详情并存入数据库。
    返回: {
        "success": bool,
        "album_id": int,
        "info": dict,  # 专辑核心信息
        "songs_count": int,
        "error": str (可选)
    }
    """
    if not isinstance(album_id, int) or album_id <= 0:
        return {"success": False, "error": f"专辑ID {album_id} 必须为正整数"}

    try:
        resp = requests.get(f"{BASE_URL}/album", params={"id": album_id}, timeout=15)
        resp.raise_for_status()
        api_data = resp.json()
    except Exception as e:
        return {"success": False, "error": f"接口调用失败：{str(e)}"}

    if api_data.get("code") != 200:
        return {"success": False, "error": f"接口返回异常，状态码：{api_data.get('code')}"}

    album_raw = api_data.get("album", {})
    if not album_raw:
        return {"success": False, "error": f"未查询到专辑ID {album_id} 的相关信息"}

    songs_data = api_data.get("songs", [])

    # 构建核心信息（用于返回）
    core_info = {
        "专辑名称": album_raw.get("name", "未知"),
        "专辑类型": album_raw.get("subType", "未知"),
        "专辑ID": album_raw.get("id", album_id),
        "主艺人": album_raw.get("artist", {}).get("name", "未知"),
        "主艺人ID": album_raw.get("artist", {}).get("id", "未知"),
        "参与艺人": [ar.get("name") for ar in album_raw.get("artists", []) if ar.get("name")],
        "发布时间": time.strftime("%Y-%m-%d", time.localtime(album_raw.get("publishTime", 0)/1000)) if album_raw.get("publishTime") else "未知",
        "发行公司": album_raw.get("company", "未知"),
        "封面URL": album_raw.get("picUrl", "未知"),
        "专辑介绍": album_raw.get("description", "无").strip(),
        "专辑曲目数量": album_raw.get("size", 0),
        "包含歌曲": [
            {
                "歌曲ID": song.get("id"),
                "歌曲名称": song.get("name"),
                "歌手": [ar.get("name") for ar in song.get("ar", [])],
                "时长": f"{int(song.get('dt', 0) / 1000) // 60}分{int(song.get('dt', 0) / 1000) % 60}秒",
                "热度": song.get("pop", 0)
            }
            for song in songs_data
        ]
    }

    # 存入数据库（原有逻辑，略作简化但保留）
    conn = None
    singer_map = {}
    try:
        conn = pymysql.connect(**DB_CONFIG)
        with conn.cursor() as cursor:
            # 插入专辑
            album_sql = """
                INSERT INTO xs_album (name, img_url, source, source_id)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    id = LAST_INSERT_ID(id),
                    name = VALUES(name),
                    img_url = VALUES(img_url)
            """
            cursor.execute(album_sql, (album_raw.get("name"), album_raw.get("picUrl"), 'netease', str(album_id)))
            album_db_id = cursor.lastrowid

            # 收集歌手
            main_artist = album_raw.get("artist", {})
            if main_artist.get("id"):
                singer_map[main_artist["id"]] = (main_artist.get("name"), main_artist.get("img1v1Url"))
            for ar in album_raw.get("artists", []):
                if ar.get("id") and ar["id"] not in singer_map:
                    singer_map[ar["id"]] = (ar.get("name"), ar.get("img1v1Url"))

            # 插入歌手和专辑-歌手关联
            for wyy_singer_id, (singer_name, singer_img) in singer_map.items():
                if not singer_name:
                    continue
                singer_sql = """
                    INSERT INTO xs_singer (wyy_id, name, img1v1_url)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        id = LAST_INSERT_ID(id),
                        name = VALUES(name),
                        img1v1_url = VALUES(img1v1_url)
                """
                cursor.execute(singer_sql, (wyy_singer_id, singer_name, singer_img))
                singer_db_id = cursor.lastrowid
                album_singer_sql = """
                    INSERT INTO xs_album_singer (album, singer)
                    VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE id = id
                """
                cursor.execute(album_singer_sql, (album_db_id, singer_db_id))

            # 处理歌曲
            for song in songs_data:
                song_wyy_id = song.get("id")
                song_name = song.get("name")
                if not song_wyy_id or not song_name:
                    continue
                song_img = song.get("al", {}).get("picUrl") or album_raw.get("picUrl")
                duration = song.get("dt", 0)
                song_sql = """
                    INSERT INTO xs_music (name, img_url, duration, source, source_data, wyy_id)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        id = LAST_INSERT_ID(id),
                        name = VALUES(name),
                        img_url = VALUES(img_url),
                        duration = VALUES(duration),
                        wyy_id = VALUES(wyy_id)
                """
                cursor.execute(song_sql, (song_name, song_img, duration, 'netease', str(song_wyy_id), song_wyy_id))
                song_db_id = cursor.lastrowid

                album_music_sql = """
                    INSERT INTO xs_album_music (album, music)
                    VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE id = id
                """
                cursor.execute(album_music_sql, (album_db_id, song_db_id))

                # 歌曲歌手关联
                for ar in song.get("ar", []):
                    ar_id = ar.get("id")
                    ar_name = ar.get("name")
                    ar_img = ar.get("img1v1Url")
                    if not ar_id or not ar_name:
                        continue
                    ar_sql = """
                        INSERT INTO xs_singer (wyy_id, name, img1v1_url)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            id = LAST_INSERT_ID(id),
                            name = VALUES(name),
                            img1v1_url = VALUES(img1v1_url)
                    """
                    cursor.execute(ar_sql, (ar_id, ar_name, ar_img))
                    ar_db_id = cursor.lastrowid
                    singer_music_sql = """
                        INSERT INTO xs_singer_music (singer, music)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE id = id
                    """
                    cursor.execute(singer_music_sql, (ar_db_id, song_db_id))

                # 获取并更新歌词
                lyric_resp = _request_api("/lyric", method="GET", data={"id": song_wyy_id})
                if lyric_resp["success"] and lyric_resp["data"].get("code") == 200:
                    raw_lyric = lyric_resp["data"].get("lrc", {}).get("lyric", "")
                    if raw_lyric:
                        cursor.execute("UPDATE xs_music SET lyric = %s WHERE id = %s", (raw_lyric, song_db_id))

        conn.commit()
    except Exception as e:
        if conn:
            conn.rollback()
        return {"success": False, "error": f"存入数据库失败：{str(e)}"}
    finally:
        if conn:
            conn.close()

    # 补全歌手详情（静默）
    for wyy_singer_id in singer_map.keys():
        try:
            get_singer_complete_info(wyy_singer_id)
            time.sleep(0.5)
        except Exception:
            pass

    return {
        "success": True,
        "album_id": album_id,
        "info": core_info,
        "songs_count": len(songs_data)
    }


def get_similar_songs(song_i: int) -> Dict:
    """
    获取相似歌曲。
    返回: {
        "success": bool,
        "song_id": int,
        "similar_songs": List[dict],
        "error": str (可选)
    }
    """
    song_id = int(song_i)
    if song_id <= 0:
        return {"success": False, "error": f"歌曲ID {song_id} 必须为正整数"}

    def _req(path: str, params: Dict = None) -> Optional[Dict]:
        try:
            resp = requests.get(f"{BASE_URL}{path}", params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return None

    simi_data = _req("/simi/song", {"id": song_id})
    if not simi_data or simi_data.get("code") != 200:
        return {"success": False, "error": "获取相似歌曲失败"}

    similar_songs = simi_data.get("songs", [])
    result = []
    for song in similar_songs:
        result.append({
            "id": song.get("id"),
            "name": song.get("name"),
            "artists": [{"name": a.get("name")} for a in song.get("artists", [])],
            "album": song.get("album", {}).get("name"),
            "duration": song.get("duration", 0),
            "popularity": song.get("popularity", 0),
            "recommend_reason": song.get("recommendReason", "相似歌曲")
        })

    return {
        "success": True,
        "song_id": song_id,
        "similar_songs": result
    }


def search_suggest(keywords: str) -> Dict:
    """
    获取搜索建议。
    返回: {
        "success": bool,
        "keywords": str,
        "albums": List[dict],
        "songs": List[dict],
        "order": List[str],
        "error": str (可选)
    }
    """
    if not keywords:
        return {"success": False, "error": "搜索关键词不能为空"}

    result = _request_api("/search/suggest", method="GET", data={"keywords": keywords})
    if not result["success"]:
        return {"success": False, "error": result["error"]}

    api_data = result["data"]
    if api_data.get("code") != 200:
        return {"success": False, "error": f"接口返回异常，状态码：{api_data.get('code')}"}

    suggest_result = api_data.get("result", {})
    if not suggest_result:
        return {"success": True, "keywords": keywords, "albums": [], "songs": [], "order": []}

    albums = suggest_result.get("albums", [])
    songs = suggest_result.get("songs", [])

    # 简化返回数据，只保留关键字段
    album_list = []
    for alb in albums:
        album_list.append({
            "id": alb.get("id"),
            "name": alb.get("name"),
            "artist": alb.get("artist", {}).get("name"),
            "publish_time": alb.get("publishTime"),
            "size": alb.get("size")
        })

    song_list = []
    for s in songs:
        song_list.append({
            "id": s.get("id"),
            "name": s.get("name"),
            "artists": [{"id": a.get("id"), "name": a.get("name")} for a in s.get("artists", [])],
            "album": s.get("album", {}).get("name"),
            "duration": s.get("duration", 0)
        })

    order = suggest_result.get("order", [])

    return {
        "success": True,
        "keywords": keywords,
        "albums": album_list,
        "songs": song_list,
        "order": order
    }


def get_style_detail(style_name: str) -> Dict:
    """
    获取曲风详情，存储曲风下的歌曲、歌手、歌词、下载，并补全歌手详情。
    返回: {
        "success": bool,
        "style_name": str,
        "tag_id": int,
        "songs_processed": int,
        "singer_ids": List[int],
        "error": str (可选)
    }
    """
    if not style_name or not isinstance(style_name, str):
        return {"success": False, "error": "曲风名称不能为空且必须为字符串"}

    def _req(path: str, params: Dict = None) -> Optional[Dict]:
        try:
            resp = requests.get(f"{BASE_URL}{path}", params=params, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            return None

    # 获取曲风ID
    style_list = _req("/style/list")
    tag_id = None
    if style_list and style_list.get("code") == 200:
        data = style_list.get("data")
        styles = data if isinstance(data, list) else data.get("styles", [])
        def find_style(lst, name):
            for st in lst:
                if st.get("tagName") == name:
                    return st.get("tagId")
                children = st.get("childrenTags")
                if children:
                    child_id = find_style(children, name)
                    if child_id:
                        return child_id
            return None
        tag_id = find_style(styles, style_name)

    if not tag_id:
        return {"success": False, "error": f"未找到曲风 '{style_name}' 对应的ID"}

    # 获取曲风歌曲
    style_songs = _req("/style/song", {"tagId": tag_id, "size": 20, "sort": 0})
    if not style_songs or style_songs.get("code") != 200:
        return {"success": False, "error": "无法获取曲风歌曲列表"}

    songs = style_songs.get("data", {}).get("songs", [])
    if not songs:
        return {"success": True, "style_name": style_name, "tag_id": tag_id, "songs_processed": 0, "singer_ids": []}

    all_singer_ids = set()
    processed_count = 0

    # 存储基础信息
    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG)
        with conn.cursor() as cursor:
            for idx, song in enumerate(songs):
                song_id = song.get("id")
                if not song_id:
                    continue
                detail_resp = _req("/song/detail", {"ids": song_id})
                if not detail_resp or detail_resp.get("code") != 200:
                    continue
                song_info = detail_resp.get("songs", [])
                if not song_info:
                    continue
                song_info = song_info[0]

                song_name = song_info.get("name")
                song_img = song_info.get("al", {}).get("picUrl")
                duration = song_info.get("dt", 0)
                source = 'netease'
                source_data = str(song_id)
                wyy_id = song_id
                song_type = style_name

                song_sql = """
                    INSERT INTO xs_music (name, img_url, duration, source, source_data, wyy_id, type)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        id = LAST_INSERT_ID(id),
                        name = VALUES(name),
                        img_url = VALUES(img_url),
                        duration = VALUES(duration),
                        type = VALUES(type)
                """
                cursor.execute(song_sql, (song_name, song_img, duration, source, source_data, wyy_id, song_type))
                music_db_id = cursor.lastrowid

                artists = song_info.get("ar", [])
                for ar in artists:
                    ar_id = ar.get("id")
                    ar_name = ar.get("name")
                    ar_img = ar.get("img1v1Url")
                    if not ar_id or not ar_name:
                        continue
                    all_singer_ids.add(ar_id)
                    singer_sql = """
                        INSERT INTO xs_singer (wyy_id, name, img1v1_url)
                        VALUES (%s, %s, %s)
                        ON DUPLICATE KEY UPDATE
                            id = LAST_INSERT_ID(id),
                            name = VALUES(name),
                            img1v1_url = VALUES(img1v1_url)
                    """
                    cursor.execute(singer_sql, (ar_id, ar_name, ar_img))
                    singer_db_id = cursor.lastrowid
                    relation_sql = """
                        INSERT INTO xs_singer_music (singer, music)
                        VALUES (%s, %s)
                        ON DUPLICATE KEY UPDATE id = id
                    """
                    cursor.execute(relation_sql, (singer_db_id, music_db_id))
                processed_count += 1
        conn.commit()
    except Exception as e:
        if conn:
            conn.rollback()
        return {"success": False, "error": f"数据库存储失败：{str(e)}"}
    finally:
        if conn:
            conn.close()

    # 后续处理：歌词、下载、歌手详情
    for song in songs:
        try:
            get_song_lyric(song["id"])
            download_song(str(song["id"]), "exhigh")
            time.sleep(1)
        except Exception:
            pass

    for sid in all_singer_ids:
        try:
            get_singer_complete_info(sid)
            time.sleep(0.5)
        except Exception:
            pass

    return {
        "success": True,
        "style_name": style_name,
        "tag_id": tag_id,
        "songs_processed": processed_count,
        "singer_ids": list(all_singer_ids)
    }

def get_song_comments_by_id(song_id: str) -> Dict:
    """
    获取歌曲评论。
    :param song_id: 音乐ID（必选）
    :param limit: 取出评论数量，默认为20
    :param offset: 偏移数量，用于分页，如 (页数-1)*limit
    :return: {
        "success": bool,
        "data": dict,  # 原始API返回的数据（包含评论列表、总评论数等）
        "comments": List[dict],  # 简化后的评论列表（包含评论内容、用户、时间等）
        "total": int,  # 总评论数
        "error": str (可选)
    }
    """
    # 参数校验\
    song_id=int(song_id)
    if not isinstance(song_id, int) or song_id <= 0:
        return {"success": False, "error": "歌曲ID必须是正整数"}

    # 构建请求参数
    params = {"id": song_id, "limit": 500, "offset": 0}

    # 调用API
    result = _request_api("/comment/music", method="GET", data=params)

    if not result["success"]:
        return {"success": False, "error": result["error"]}

    api_data = result["data"]
    if api_data.get("code") != 200:
        return {"success": False, "error": f"接口返回异常，状态码：{api_data.get('code')}"}

    # 提取评论数据
    comments_data = api_data.get("comments", [])
    total = api_data.get("total", 0)

    # 简化评论内容（可选，便于直接使用）
    simplified_comments = []
    for c in comments_data:
        simplified_comments.append({
            "comment_id": c.get("commentId"),
            "user_id": c.get("user", {}).get("userId"),
            "nickname": c.get("user", {}).get("nickname"),
            "avatar": c.get("user", {}).get("avatarUrl"),
            "content": c.get("content"),
            "time": c.get("time"),
            "liked_count": c.get("likedCount"),
            "reply_count": c.get("replyCount"),
        })

    return {
        "success": True,
        "data": api_data,
        "comments": simplified_comments,
        "total": total
    }
def get_song_comments_by_name(song_name: str, artist: str = None) -> Dict:
    """
    根据歌曲名（可选歌手名）搜索歌曲，返回第一首的评论，并附候选列表。
    :param song_name: 歌曲名称（必选）
    :param artist: 歌手名称（可选），提供后可提高匹配准确性
    :return: {
        "success": bool,
        "song_id": int,
        "song_name": str,
        "artist": str,          # 实际匹配到的歌手
        "comments": List[dict],  # 评论列表
        "total": int,            # 总评论数
        "candidates": List[dict],# 候选歌曲列表（供人工选择）
        "error": str (可选)
    }
    """
    if not song_name:
        return {"success": False, "error": "歌曲名称不能为空"}

    # 拼接关键词，如果提供歌手则加上
    keywords = f"{artist} {song_name}" if artist else song_name
    search_params = {
        "keywords": keywords,
        "type": 1,
        "limit": 5,
        "offset": 0
    }
    search_res = _request_api("/search", method="GET", data=search_params)
    if not search_res["success"]:
        return {"success": False, "error": search_res["error"]}

    songs = search_res["data"].get("result", {}).get("songs", [])
    if not songs:
        return {"success": False, "error": "未找到相关歌曲"}

    # 构建候选列表
    candidates = []
    for s in songs:
        candidates.append({
            "id": s.get("id"),
            "name": s.get("name"),
            "artists": [a.get("name") for a in s.get("artists", [])],
            "album": s.get("album", {}).get("name")
        })

    # 取第一首获取评论
    first = songs[0]
    song_id = first.get("id")
    if not song_id:
        return {"success": False, "error": "搜索结果中缺少歌曲ID"}

    # 调用评论接口
    comment_params = {"id": song_id, "limit": 500, "offset": 0}
    comment_res = _request_api("/comment/music", method="GET", data=comment_params)
    if not comment_res["success"]:
        return {"success": False, "error": comment_res["error"]}

    api_data = comment_res["data"]
    if api_data.get("code") != 200:
        return {"success": False, "error": f"评论接口异常，状态码：{api_data.get('code')}"}

    # 处理评论
    comments_data = api_data.get("comments", [])
    simplified = []
    for c in comments_data:
        simplified.append({
            "comment_id": c.get("commentId"),
            "user_id": c.get("user", {}).get("userId"),
            "nickname": c.get("user", {}).get("nickname"),
            "avatar": c.get("user", {}).get("avatarUrl"),
            "content": c.get("content"),
            "time": c.get("time"),
            "liked_count": c.get("likedCount"),
            "reply_count": c.get("replyCount"),
        })

    return {
        "success": True,
        "song_id": song_id,
        "song_name": first.get("name"),
        "artist": ", ".join([a.get("name") for a in first.get("artists", [])]),
        "comments": simplified,
        "total": api_data.get("total", 0),
        "candidates": candidates
    }
if __name__ == '__main__':
    result = get_song_comments_by_id(186016)
    if result["success"]:
        print(f"总评论数：{result['total']}")
        for comment in result["comments"]:
            print(f"{comment['nickname']}: {comment['content']}")
    else:
        print("获取评论失败：", result["error"])
    results = get_song_comments_by_name("晴天", artist="周杰伦")
    if results["success"]:
        print(f"总评论数：{results['total']}")
        for comment in results["comments"]:
            print(f"{comment['nickname']}: {comment['content']}")
    else:
        print("获取评论失败：", results["error"])
