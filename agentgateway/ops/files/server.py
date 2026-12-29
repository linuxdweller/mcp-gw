import gzip
import hashlib
import io
import os
import tarfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SRC = os.environ.get("POLICY_DIR", "/policy")
PORT = int(os.environ.get("PORT", "8080"))

DATA_NAMES = {"packages.yaml": "data.yaml"}


def build():
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        for name in sorted(os.listdir(SRC)):
            path = os.path.join(SRC, name)
            if name.startswith("..") or name.endswith("_test.rego") or not os.path.isfile(path):
                continue
            if not (name.endswith(".rego") or name in DATA_NAMES):
                continue
            with open(path, "rb") as f:
                content = f.read()
            info = tarfile.TarInfo(DATA_NAMES.get(name, name))
            info.size = len(content)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path != "/bundle.tar.gz":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = build()
        etag = '"%s"' % hashlib.sha256(body).hexdigest()
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
