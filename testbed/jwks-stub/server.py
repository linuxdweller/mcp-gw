import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEYS_DIR = os.environ.get("KEYS_DIR", "/jwks")
PORT = int(os.environ.get("PORT", "8080"))
PATH = re.compile(r"^/(agents-(?:dev|prd))/\1-cluster/openid/v1/jwks$")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, b"ok", "text/plain")
        m = PATH.match(self.path)
        if not m:
            return self.reply(404, b"not found", "text/plain")
        try:
            with open(os.path.join(KEYS_DIR, m.group(1) + ".json"), "rb") as f:
                body = f.read()
        except FileNotFoundError:
            return self.reply(404, b"not found", "text/plain")
        self.reply(200, body, "application/jwk-set+json")

    def reply(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


ThreadingHTTPServer(("", PORT), Handler).serve_forever()
