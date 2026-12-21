"""Exercise the dummy API and print sample chat streams as JSON."""
import io
import json
import sys
import zipfile
from urllib.request import Request, urlopen

base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8090").rstrip("/")
headers = {"Content-Type": "application/json"}

def call(path, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(base + path, data, headers, method=method), timeout=15) as response:
        return response.read()

token = json.loads(call("/auth/dev-token", {"user_id":"ui-check"}))["access_token"]
headers["Authorization"] = "Bearer " + token
session = "/v1/sessions/" + json.loads(call("/v1/sessions", {}))["session_id"]
samples = []
try:
    for text in ["yes", "text", "show a table", "no rows", "how many agreements",
                 "rebate", "list the products", "revenue by agreement", "yes",
                 "price", "Agreement", "email", "pdf", "powerpoint", "churn",
                 "margin accretive", "fail this", "heatmap"]:
        resume = text == "Agreement"
        path = session + ("/resume" if resume else "/messages")
        body = {"answer": text} if resume else {"text": text}
        events = []
        for chunk in call(path, body).decode().strip().split("\n\n"):
            name, data = chunk.splitlines()
            events.append({"event":name[7:], "data":json.loads(data[6:])})
        assert events[0]["event"] == "progress" and events[-1]["event"] == "done", text
        terminal = events[-2]
        print(text, terminal["event"], file=sys.stderr)
        for block in terminal["data"]["payload"]["blocks"]:
            if block["type"] == "file":
                content = call(block.get("download_url") or "/v1/exports/" + block["file_id"])
                assert content
                if block["format"] == "xlsx":
                    sheet = zipfile.ZipFile(io.BytesIO(content)).read("xl/worksheets/sheet1.xml")
                    assert sheet.count(b"<row") == block["row_count"] + 1
        samples.append(dict(path=path, body=body, events=events))
finally:
    call(session, method="DELETE")
print(json.dumps(samples, indent=2, ensure_ascii=False))
