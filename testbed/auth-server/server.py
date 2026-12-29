import base64
import hashlib
import json
import math
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8080"))
ISSUER = os.environ.get("ISSUER", "https://auth.example.com")
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
SMALL_PRIMES = [p for p in range(3, 1000, 2) if all(p % q for q in range(3, int(p**0.5) + 1, 2))]


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64int(n):
    return b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


def is_prime(n, rounds=40):
    if any(n % p == 0 for p in SMALL_PRIMES):
        return n in SMALL_PRIMES
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(rounds):
        x = pow(2 + secrets.randbelow(n - 3), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def gen_prime(bits):
    while True:
        n = secrets.randbits(bits) | (3 << (bits - 2)) | 1
        if is_prime(n):
            return n


def gen_key(bits=2048, e=65537):
    while True:
        p, q = gen_prime(bits // 2), gen_prime(bits // 2)
        phi = (p - 1) * (q - 1)
        if p != q and math.gcd(e, phi) == 1:
            return p * q, e, pow(e, -1, phi)


N, E, D = gen_key()
KID = b64(hashlib.sha256(b64int(N).encode()).digest())
JWKS = json.dumps({"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": KID, "n": b64int(N), "e": b64int(E)}]}).encode()


def sign(claims):
    header = {"alg": "RS256", "typ": "JWT", "kid": KID}
    signing_input = b64(json.dumps(header).encode()) + "." + b64(json.dumps(claims).encode())
    size = (N.bit_length() + 7) // 8
    digest = SHA256_PREFIX + hashlib.sha256(signing_input.encode()).digest()
    padded = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    sig = pow(int.from_bytes(padded, "big"), D, N).to_bytes(size, "big")
    return signing_input + "." + b64(sig)


def mint(req):
    now = int(time.time())
    ns, sa = req["namespace"], req["serviceaccount"]
    claims = {
        "iss": req.get("issuer", ISSUER),
        "sub": "system:serviceaccount:%s:%s" % (ns, sa),
        "aud": [req.get("audience", "mcp-gw")],
        "iat": now,
        "nbf": now,
        "exp": now + int(req.get("ttl", 1800)),
        "kubernetes.io": {"namespace": ns, "serviceaccount": {"name": sa}},
    }
    return sign(claims)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            return self.reply(200, b"ok", "text/plain")
        if self.path == "/.well-known/jwks.json":
            return self.reply(200, JWKS, "application/jwk-set+json")
        self.reply(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path != "/token":
            return self.reply(404, b"not found", "text/plain")
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        try:
            token = mint(json.loads(body))
        except (ValueError, KeyError) as e:
            return self.reply(400, str(e).encode(), "text/plain")
        self.reply(200, json.dumps({"token": token}).encode(), "application/json")

    def reply(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


ThreadingHTTPServer(("", PORT), Handler).serve_forever()
