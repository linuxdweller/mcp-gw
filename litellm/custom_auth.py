import asyncio
import json
import os

import httpx
import jwt
from jwt import PyJWKClient

from litellm.proxy._types import LiteLLM_ObjectPermissionTable, UserAPIKeyAuth

ISSUERS = json.loads(os.environ.get("MCPGW_ISSUERS", "{}"))
AUDIENCE = os.environ.get("MCPGW_AUDIENCE", "mcp-gw")
OPA_URL = os.environ.get("MCPGW_OPA_URL", "http://127.0.0.1:8181/v1/data/opa/authz/result")
JWKS_TOKEN_FILE = os.environ.get("MCPGW_JWKS_TOKEN_FILE", "")
JWKS_LIFESPAN = int(os.environ.get("MCPGW_JWKS_LIFESPAN", "300"))
JWKS_TIMEOUT = int(os.environ.get("MCPGW_JWKS_TIMEOUT", "5"))
OPA_TIMEOUT = float(os.environ.get("MCPGW_OPA_TIMEOUT", "3"))

_clients = {}


def _jwks_headers():
    if not JWKS_TOKEN_FILE:
        return {}
    with open(JWKS_TOKEN_FILE) as f:
        return {"Authorization": "Bearer " + f.read().strip()}


class _Client(PyJWKClient):
    _last = None

    def fetch_data(self):
        self.headers = _jwks_headers()
        try:
            self._last = super().fetch_data()
        except Exception:
            if self._last is None:
                raise
        return self._last


def _client(issuer):
    if issuer not in _clients:
        _clients[issuer] = _Client(
            ISSUERS[issuer], lifespan=JWKS_LIFESPAN, timeout=JWKS_TIMEOUT
        )
    return _clients[issuer]


def _verify(token):
    issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
    if issuer not in ISSUERS:
        raise ValueError("untrusted issuer")
    key = _client(issuer).get_signing_key_from_jwt(token).key
    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=AUDIENCE,
        issuer=issuer,
        options={"require": ["exp", "iss", "sub", "aud"]},
    )


async def _allowed_tools(claims):
    body = {
        "input": {
            "attributes": {
                "metadataContext": {
                    "filterMetadata": {"envoy.filters.http.jwt_authn": {"jwt_payload": claims}}
                }
            }
        }
    }
    async with httpx.AsyncClient(timeout=OPA_TIMEOUT) as c:
        r = await c.post(OPA_URL, json=body)
    r.raise_for_status()
    result = r.json().get("result")
    if not result or not result.get("allowed"):
        raise ValueError("no tool packages for this identity")
    csv = result["headers"].get("x-allowed-tools", "")
    perms = {}
    for entry in filter(None, csv.split(",")):
        server, _, tool = entry.partition("/")
        perms.setdefault(server, []).append(tool)
    if not perms:
        raise ValueError("no tools for this identity")
    return result["headers"].get("x-tool-packages", ""), perms


async def user_api_key_auth(request, api_key):
    token = api_key[7:] if api_key.lower().startswith("bearer ") else api_key
    try:
        claims = await asyncio.to_thread(_verify, token)
        packages, perms = await _allowed_tools(claims)
    except Exception as e:
        raise Exception("unauthorized") from e
    sa = claims.get("kubernetes.io", {}).get("serviceaccount", {}).get("name", "")
    ns = claims.get("kubernetes.io", {}).get("namespace", "")
    cluster = claims["iss"].rstrip("/").split("/")[-2]
    agent = sa.removeprefix("agent-")
    ident = f"{agent}@{cluster}"
    return UserAPIKeyAuth(
        api_key=ident,
        user_id=ident,
        metadata={"cluster": cluster, "namespace": ns, "agent": agent, "packages": packages},
        object_permission=LiteLLM_ObjectPermissionTable(
            object_permission_id="op-" + ident,
            mcp_servers=sorted(perms),
            mcp_tool_permissions=perms,
        ),
    )
