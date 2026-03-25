#!/usr/bin/env python
"""
诊断报告：音乐文件下载服务
"""
import requests
from urllib.parse import quote
from pathlib import Path

file_name = "江南_108914.mp3"
encoded = quote(file_name)

print("=" * 70)
print("🎵 音乐文件下载服务诊断报告")
print("=" * 70)

# 检查文件存在
music_dir = Path("./music_MP3")
file_path = music_dir / file_name
print(f"\n📂 文件检查:")
print(f"  路径: {file_path.resolve()}")
print(f"  存在: {'✅ 是' if file_path.exists() else '❌ 否'}")
if file_path.exists():
    size = file_path.stat().st_size
    print(f"  大小: {size / (1024*1024):.2f} MB")

# 检查各端口的FastAPI服务
print(f"\n🔌 FastAPI 端点检查:")
endpoints = [
    ("GET", f"/download/music/{encoded}"),
    ("GET", f"/api/v1/chat/music/files/{encoded}"),
]

for port in [8000, 8001, 8080]:
    print(f"\n  FastAPI @ http://localhost:{port}")
    for method, path in endpoints:
        try:
            resp = requests.get(f"http://localhost:{port}{path}", timeout=2)
            status_color = "✅" if resp.status_code == 200 else "⚠️"
            print(f"    {status_color} {method} {path}: {resp.status_code} ({resp.headers.get('content-type', 'N/A')})")
            if resp.status_code == 200 and 'audio/mpeg' in resp.headers.get('content-type', ''):
                print(f"       → 下载文件大小: {len(resp.content) / (1024*1024):.2f} MB")
        except requests.exceptions.ConnectionError:
            print(f"    ❌ {method} {path}: 无法连接")
        except Exception as e:
            print(f"    ❌ {method} {path}: {e}")

# 检查前端代理
print(f"\n🌐 前端代理检查:")
for port in [3000, 5173, 8081]:
    print(f"\n  @ http://localhost:{port}")
    try:
        resp = requests.get(f"http://localhost:{port}/health", timeout=2)
        print(f"    ✅ 服务运行中 (status: {resp.status_code})")
    except:
        resp = requests.get(f"http://localhost:{port}/", timeout=2)
        if resp.status_code < 500:
            server_type = resp.headers.get('x-powered-by', '未知')
            print(f"    ✅ 服务运行中 ({server_type})")
        else:
            print(f"    ❌ 无响应")

# 提供解决方案
print("\n" + "=" * 70)
print("📋 建议:")
print("=" * 70)
print("""
1. ✅ 【验证】直接访问FastAPI下载端点（应该成功）:
   → http://localhost:8000/download/music/江南_108914.mp3

2. ❌ 【问题】前端代理 (Express @ 8081) 没有 /download/music 路由
   → 需要在前端的Express配置中添加代理规则

3. 🔧 【修复】前端Express代理需要配置:
   app.get('/download/music/*', (req, res) => {
     const filePath = req.path.replace('/download/music/', '');
     res.redirect(`http://localhost:8000/download/music/${filePath}`);
   });

OR 使用 http-proxy-middleware:
   const { createProxyMiddleware } = require('http-proxy-middleware');
   app.use('/download/music', 
     createProxyMiddleware({
       target: 'http://localhost:8000',
       changeOrigin: true,
     })
   );
""")

print("=" * 70)
