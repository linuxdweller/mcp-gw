import json
import os
import queue
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

MODE = os.environ.get("MODE", "k8s")
PORT = int(os.environ.get("PORT", "8080"))
CREDENTIAL = os.environ.get("CREDENTIAL", "")
ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h]

TOOLS = {
    "k8s": {
        "pods_list": False,
        "pods_get": False,
        "mock_extra": False,
        "resources_list": False,
        "pods_delete": True,
    },
    "grafana": {
        "search_dashboards": False,
        "query_prometheus": False,
        "update_dashboard": True,
    },
}[MODE]

CALLS = []
LOCK = threading.Lock()
SESSIONS = {}


def credential_ok(headers):
    if not CREDENTIAL:
        return True
    if MODE == "k8s":
        return headers.get("x-api-key") == CREDENTIAL
    return headers.get("authorization") == "Bearer " + CREDENTIAL


def tool_defs():
    out = []
    for name, write in TOOLS.items():
        out.append({
            "name": name,
            "description": ("write: " if write else "read: ") + name,
            "inputSchema": {"type": "object", "properties": {"arg": {"type": "string"}}},
            "annotations": {"readOnlyHint": not write},
        })
    return out


def handle_rpc(msg, headers):
    method = msg.get("method")
    rid = msg.get("id")
    if rid is None:
        return None
    if method == "initialize":
        result = {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "mock-" + MODE, "version": "0.0.1"},
        }
    elif method == "tools/list":
        result = {"tools": tool_defs()}
    elif method == "tools/call":
        name = msg["params"]["name"]
        with LOCK:
            CALLS.append({"tool": name, "x-api-key": headers.get("x-api-key"), "authorization": headers.get("authorization")})
        if name not in TOOLS:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown tool"}}
        result = {"content": [{"type": "text", "text": "mock-%s:%s" % (MODE, name)}], "isError": False}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def hdrs(self):
        return {k.lower(): v for k, v in self.headers.items()}

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def host_ok(self):
        ok = not ALLOWED_HOSTS or self.headers.get("Host") in ALLOWED_HOSTS
        if not ok:
            print("rejected host %r" % self.headers.get("Host"), flush=True)
        return ok

    def do_GET(self):
        u = urlparse(self.path)
        if u.path not in ("/healthz", "/_calls") and not self.host_ok():
            return self.send_json(403, "forbidden: host not allowed")
        if u.path == "/_calls":
            with LOCK:
                return self.send_json(200, CALLS)
        if u.path == "/healthz":
            return self.send_json(200, {"ok": True})
        if MODE == "grafana" and u.path == "/sse":
            if not credential_ok(self.hdrs()):
                return self.send_json(401, {"error": "unauthorized"})
            sid = uuid.uuid4().hex
            q = queue.Queue()
            SESSIONS[sid] = q
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(("event: endpoint\ndata: /message?sessionId=%s\n\n" % sid).encode())
                self.wfile.flush()
                while True:
                    try:
                        item = q.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        continue
                    self.wfile.write(("event: message\ndata: %s\n\n" % json.dumps(item)).encode())
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                SESSIONS.pop(sid, None)
            return
        self.send_json(404, {"error": "not found"})

    def do_DELETE(self):
        self.send_json(200, {})

    def do_POST(self):
        u = urlparse(self.path)
        raw = self.body()
        if u.path != "/_reset" and not self.host_ok():
            return self.send_json(403, "forbidden: host not allowed")
        h = self.hdrs()
        if u.path == "/_reset":
            with LOCK:
                CALLS.clear()
            return self.send_json(200, {})
        if not credential_ok(h):
            return self.send_json(401, {"error": "unauthorized"})
        try:
            msg = json.loads(raw or b"{}")
        except ValueError:
            return self.send_json(400, {"error": "bad json"})
        if MODE == "k8s" and u.path == "/mcp":
            resp = handle_rpc(msg, h)
            if resp is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", h.get("mcp-session-id") or "mock-session")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if MODE == "grafana" and u.path == "/message":
            sid = parse_qs(u.query).get("sessionId", [""])[0]
            q = SESSIONS.get(sid)
            if q is None:
                return self.send_json(404, {"error": "no session"})
            resp = handle_rpc(msg, h)
            if resp is not None:
                q.put(resp)
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_json(404, {"error": "not found"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
