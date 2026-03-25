#!/usr/bin/env python
import requests
from urllib.parse import quote

file_name = "江南_108914.mp3"
encoded = quote(file_name)
url = f"http://localhost:8081/download/music/{encoded}"

print(f"Testing URL: {url}")
print("-" * 60)

try:
    resp = requests.get(url, timeout=5)
    print(f"Status Code: {resp.status_code}")
    print(f"Content-Type: {resp.headers.get('content-type')}")
    print(f"Content-Length: {resp.headers.get('content-length')}")
    print(f"Headers: {dict(resp.headers)}")
    print("-" * 60)
    
    if resp.status_code == 200:
        print(f"✅ SUCCESS! Got {len(resp.content)} bytes")
        # Check if it's an MP3 (starts with ID3 or FF FB)
        start = resp.content[:4]
        print(f"File start bytes: {start.hex()}")
    else:
        print(f"❌ ERROR: Status {resp.status_code}")
        print(f"Response body: {resp.text[:500]}")
        
except Exception as e:
    print(f"❌ Exception: {e}")
