import base64
import hashlib
import json
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
pem = os.path.join(out, "signing.pem")
if not os.path.exists(pem):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with open(pem, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
with open(pem, "rb") as f:
    key = serialization.load_pem_private_key(f.read(), None)
nums = key.public_key().public_numbers()


def b64(n):
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


kid = base64.urlsafe_b64encode(hashlib.sha256(b64(nums.n).encode()).digest()).rstrip(b"=").decode()
jwk = {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": b64(nums.n), "e": b64(nums.e)}
for c in ("agents-dev", "agents-prd"):
    with open(os.path.join(out, c + ".json"), "w") as f:
        json.dump({"keys": [jwk]}, f)
