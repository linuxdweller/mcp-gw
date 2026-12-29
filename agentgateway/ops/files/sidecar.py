import json
import os
import sys
import time
import urllib.request

SOURCES = dict(s.split("=", 1) for s in os.environ["JWKS_SOURCES"].split(",") if s)
OUT_DIR = os.environ.get("OUT_DIR", "/jwks")
TOKEN_FILE = os.environ.get("TOKEN_FILE", "")
INTERVAL = int(os.environ.get("INTERVAL", "300"))
ONCE = os.environ.get("ONCE", "") == "1"
TIMEOUT = int(os.environ.get("TIMEOUT", "10"))


def fetch(url):
    headers = {}
    if TOKEN_FILE:
        with open(TOKEN_FILE) as f:
            headers["Authorization"] = "Bearer " + f.read().strip()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = r.read()
    doc = json.loads(body)
    if not isinstance(doc.get("keys"), list):
        raise ValueError("no keys array")
    return json.dumps(doc, sort_keys=True)


def write(name, content):
    path = os.path.join(OUT_DIR, name + ".json")
    try:
        with open(path) as f:
            if f.read() == content:
                return False
    except FileNotFoundError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, path)
    return True


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    while True:
        for name, url in SOURCES.items():
            try:
                changed = write(name, fetch(url))
                if changed:
                    print("updated %s" % name, flush=True)
            except Exception as e:
                print("fetch %s failed: %s" % (name, e), file=sys.stderr, flush=True)
                if not os.path.exists(os.path.join(OUT_DIR, name + ".json")):
                    write(name, '{"keys": []}')
        if ONCE:
            return
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
