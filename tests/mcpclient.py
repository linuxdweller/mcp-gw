import json
import urllib.error
import urllib.request


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def rpc(self):
        text = self.body.decode() if isinstance(self.body, bytes) else self.body
        text = text.strip()
        if not text:
            return None
        if text.startswith("{"):
            return json.loads(text)
        for line in text.splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                if data.startswith("{"):
                    return json.loads(data)
        return None


def post(url, payload, token=None, headers=None, timeout=20):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        h["Authorization"] = "Bearer " + token
    h.update(headers or {})
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, {k.lower(): v for k, v in e.headers.items()}, e.read())


class Session:
    def __init__(self, url, token=None, headers=None):
        self.url = url
        self.token = token
        self.extra = headers or {}
        self.sid = None
        self.n = 0
        self.init_response = None

    def _headers(self):
        h = dict(self.extra)
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        return h

    def initialize(self):
        r = post(self.url, {
            "jsonrpc": "2.0", "id": self._id(), "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "tests", "version": "0"}},
        }, self.token, self._headers())
        self.init_response = r
        if r.status != 200:
            return r
        self.sid = r.headers.get("mcp-session-id")
        post(self.url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, self.token, self._headers())
        return r

    def _id(self):
        self.n += 1
        return self.n

    def call(self, method, params=None):
        return post(self.url, {"jsonrpc": "2.0", "id": self._id(), "method": method, "params": params or {}}, self.token, self._headers())

    def list_tools(self):
        r = self.call("tools/list")
        msg = r.rpc()
        if r.status != 200 or not msg or "result" not in msg:
            return None
        return sorted(t["name"] for t in msg["result"]["tools"])

    def call_tool(self, name, args=None):
        return self.call("tools/call", {"name": name, "arguments": args or {}})
