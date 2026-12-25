"""Check a running deployment end to end, using a guest workspace that is deleted afterwards. Standard library only.

    python scripts/smoke.py https://your-app.example
"""
import http.cookiejar
import json
import re
import sys
import time
import urllib.request
import uuid
from pathlib import Path

BASE = sys.argv[1].rstrip("/")
jar = http.cookiejar.CookieJar(http.cookiejar.DefaultCookiePolicy(secure_protocols=("https", "wss", "http")))
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
csrf = ""


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, data, {"Content-Type": "application/json", "X-Requested-With": "docusense", "X-CSRF-Token": csrf}, method=method)
    with opener.open(request, timeout=120) as r:
        text = r.read().decode()
        return json.loads(text) if "json" in r.headers.get("content-type", "") else text


def upload(path):
    mark = uuid.uuid4().hex
    body = (f'--{mark}\r\nContent-Disposition: form-data; name="files"; filename="{path.name}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
    body += path.read_bytes() + f"\r\n--{mark}--\r\n".encode()
    request = urllib.request.Request(f"{BASE}/api/import/document", body, {"Content-Type": f"multipart/form-data; boundary={mark}", "X-CSRF-Token": csrf})
    with opener.open(request, timeout=120) as r:
        return json.load(r)["results"][0]["id"]


def check(name, ok):
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        sys.exit(1)


check("server and database respond", call("GET", "/healthz")["status"] == "ok")
call("POST", "/api/auth/guest", {"timezone": "Asia/Kolkata"})
csrf = re.search(r'name="csrf" content="([^"]+)"', call("GET", "/"))[1]
chat = "01/03/31, 9:05 am - Rahul: Hello everyone\n01/03/31, 9:06 am - Sara: The review meeting is on 5 March at 3 PM"
notice = "The technical assessment is scheduled for 28 March 2031 at 10 AM. Registration closes on 26 March 2031. The fee is Rs. 450. Bring your college ID."
for label, body, wanted in (("notice", {"text": notice}, "Complete registration"), ("chat export", {"text": chat, "kind": "whatsapp"}, "Attend review meeting")):
    source = call("POST", "/api/import-text", body)["results"][0]["id"]
    for _ in range(90):
        item = call("GET", f"/api/sources/{source}")
        if item["status"] in ("ready", "failed"):
            break
        time.sleep(1)
    check(f"{label} is processed", item["status"] == "ready" and bool(item["summary"]))
    check(f"{label} gives the task “{wanted}”", wanted in [t["title"] for t in item["tasks"]])
samples = Path(__file__).parent / "samples"  # fictional files; both need text recognition
for name, wanted in (("example_bill.png", "Pay the electricity bill"), ("example_scan.pdf", "Complete registration")):
    started, source = time.time(), upload(samples / name)
    while (item := call("GET", f"/api/sources/{source}"))["status"] not in ("ready", "failed") and time.time() - started < 240:
        time.sleep(2)
    check(f"{name} is read by OCR and gives “{wanted}” ({time.time() - started:.0f} s)", wanted in [t["title"] for t in item.get("tasks", [])])
check("question is answered from the source", "450" in call("POST", "/api/ask", {"question": "How much is the fee?"})["answer"])
check("reminders are scheduled", "Nothing scheduled" not in call("GET", "/reminders"))
for page in ("/inbox", "/tasks", "/info", "/digest", "/integrations", "/settings"):
    check(f"page {page} loads", "<h1" in call("GET", page))
call("POST", "/api/auth/logout")
print("All checks passed. The guest workspace was deleted.")
