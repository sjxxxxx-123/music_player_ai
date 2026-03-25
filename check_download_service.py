#!/usr/bin/env python
import sys
import socket
import time

def is_port_open(port, timeout=2):
    """检查端口是否有服务在监听"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        result = sock.connect_ex(('localhost', port))
        return result == 0
    except:
        return False
    finally:
        sock.close()

# 检查关键端口
ports = {
    8000: "FastAPI 后端（下载服务）",
    8080: "FastAPI 后端（Swagger）",
    8081: "前端代理（Express）",
    3000: "Netease API",
    5173: "Vite Dev（前端） ",
}

print("=" * 70)
print("🔍 服务端口检查")
print("=" * 70)

for port, desc in ports.items():
    is_open = is_port_open(port)
    status = "✅ 运行中" if is_open else "❌ 未启动"
    print(f"  {port:5d} - {desc:30s} {status}")

print("\n" + "=" * 70)

# FastAPI 详细检查
if is_port_open(8000):
    print("\n✅ FastAPI 后端已启动，现在测试下载端点...")
    import requests
    from urllib.parse import quote
    
    file_name = "江南_108914.mp3"
    encoded = quote(file_name)
    
    url = f"http://localhost:8000/download/music/{encoded}"
    print(f"  URL: {url}")
    
    try:
        resp = requests.get(url, timeout=5)
        print(f"  状态码: {resp.status_code}")
        print(f"  Content-Type: {resp.headers.get('content-type')}")
        print(f"  文件大小: {len(resp.content) / 1024 / 1024:.2f} MB")
        
        if resp.status_code == 200 and 'audio/mpeg' in resp.headers.get('content-type', ''):
            print(f"\n✅ FastAPI 下载服务正常！")
        else:
            print(f"\n⚠️ 返回状态异常")
    except Exception as e:
        print(f"  ❌ 请求失败: {e}")
else:
    print("\n❌ FastAPI 后端未启动！")
    print("\n📝 请在另一个终端运行:")
    print("  cd d:\\桌面\\code\\music_player_ai_python")
    print("  uvicorn app.main:app --reload")
    sys.exit(1)

# 前端代理检查
print("\n" + "=" * 70)
if is_port_open(8081):
    print("\n✅ 前端代理已启动，测试代理转发...")
    import requests
    from urllib.parse import quote
    
    file_name = "江南_108914.mp3"
    encoded = quote(file_name)
    
    url = f"http://localhost:8081/download/music/{encoded}"
    print(f"  URL: {url}")
    
    try:
        resp = requests.get(url, timeout=5)
        print(f"  状态码: {resp.status_code}")
        print(f"  Content-Type: {resp.headers.get('content-type')}")
        
        if resp.status_code == 200:
            print(f"  文件大小: {len(resp.content) / 1024 / 1024:.2f} MB")
            print(f"\n✅ 前端代理转发正常！")
        else:
            print(f"\n⚠️ 前端代理返回异常状态: {resp.status_code}")
            if resp.status_code >= 400:
                print(f"  响应体: {resp.text[:500]}")
    except Exception as e:
        print(f"  ❌ 请求失败: {e}")
else:
    print("\n❌ 前端代理未启动")

print("\n" + "=" * 70)
