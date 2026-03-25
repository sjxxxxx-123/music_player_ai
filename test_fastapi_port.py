#!/usr/bin/env python
import requests
from urllib.parse import quote

file_name = "江南_108914.mp3"
encoded = quote(file_name)

ports_to_test = [8000, 8001, 8080, 8081, 5173, 3000]

for port in ports_to_test:
    for endpoint in [f"/download/music/{encoded}", f"/api/v1/chat/music/files/{encoded}"]:
        url = f"http://localhost:{port}{endpoint}"
        try:
            resp = requests.get(url, timeout=2)
            print(f"✓ {port}{endpoint}: {resp.status_code} ({resp.headers.get('content-type', 'N/A')})")
            if resp.status_code == 200:
                print(f"  ✅ SUCCESS! Found on port {port}")
        except requests.exceptions.ConnectionError:
            pass
        except Exception as e:
            print(f"✗ {port}{endpoint}: {e}")

print("\n" + "="*60)
print("Testing health endpoints to detect FastAPI server:")
for port in [8000, 8001, 8080]:
    try:
        resp = requests.get(f"http://localhost:{port}/health", timeout=2)
        print(f"✓ Port {port} /health: {resp.status_code}")
    except:
        pass
