#!/usr/bin/env python
"""
诊断前端代理问题：为什么 8081 无法访问 /download/music？
"""
import requests
from urllib.parse import quote

file_name = "江南_108914.mp3"
encoded = quote(file_name)

print("=" * 70)
print("🔧 前端代理故障诊断")
print("=" * 70)

# 测试几个关键路由
test_urls = [
    ("原始名称", f"http://localhost:8081/download/music/江南_108914.mp3"),
    ("URL编码", f"http://localhost:8081/download/music/{encoded}"),
    ("测试简单路由", "http://localhost:8081/"),
    ("测试API路由", "http://localhost:8081/api/v1/chat/completions"),
]

print("\n测试前端代理的不同路由:")
print("-" * 70)

for desc, url in test_urls:
    try:
        resp = requests.get(url, timeout=3)
        headers_str = f"{resp.headers.get('content-type', 'N/A')}"
        print(f"  {desc:15s} | {resp.status_code:3d} | {headers_str}")
        
        # 如果是 404，显示是否真的来自代理
        if resp.status_code == 404:
            if 'X-Powered-By' in resp.headers:
                print(f"                 | ↳ 来自: {resp.headers.get('X-Powered-By')}")
    except Exception as e:
        print(f"  {desc:15s} | ❌ {str(e)[:50]}")

print("\n" + "=" * 70)
print("📋 问题分析:")
print("=" * 70)

print("""
如果 /download/music 返回 404，说明：
1. ❌ Express 代理配置可能没有启用或没有保存
2. ❌ Express 服务器可能需要重启
3. ❌ 代理规则的顺序可能有问题（在其他路由之后）
4. ❌ 代理目标URL可能不对（应该是 http://localhost:8000）

🔧 建议的配置方式（Express）：

方式A - 使用 http-proxy-middleware（最好的办法）:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
const { createProxyMiddleware } = require('http-proxy-middleware');
const express = require('express');
const app = express();

// ⚠️ 重要：这个代理规则要放在其他路由之前！
app.use('/download/music', 
  createProxyMiddleware({
    target: 'http://localhost:8000',
    changeOrigin: true,
    pathRewrite: {
      '^/download/music': '/download/music'  // 保持路径不变
    },
    onError: (err, req, res) => {
      console.error('代理错误:', err);
      res.status(500).send('代理失败');
    }
  })
);

// 其他路由...


方式B - 使用原生 http（简单但不推荐）:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
app.get('/download/music/*', async (req, res) => {
  try {
    const filePath = req.path.substring('/download/music'.length);
    const response = await fetch(`http://localhost:8000/download/music${filePath}`);
    res.set(response.headers);
    response.body.pipe(res);
  } catch (err) {
    res.status(500).send(err.message);
  }
});


⚡ 立即修复步骤：
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 检查前端代码中的 Express 配置
2. 确保代理规则在最前面（早于其他路由）
3. 确保目标是 http://localhost:8000
4. 重启 Express 服务器（npm run serve / yarn serve）
5. 清除浏览器缓存
6. 再次尝试下载
""")

print("\n" + "=" * 70)
print("✅ 如果要直接测试下载（不通过代理），使用:")
print(f"   http://localhost:8000/download/music/{encoded}")
print("=" * 70)
