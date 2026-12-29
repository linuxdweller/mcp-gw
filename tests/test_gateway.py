import fcntl
import functools
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import mcpclient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY = os.environ.get("GATEWAY", "agentgateway")
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:13000/mcp")
METRICS_URL = os.environ.get("METRICS_URL", "http://localhost:13020/metrics")
MOCK_K8S = os.environ.get("MOCK_K8S_URL", "http://localhost:18081")
MOCK_GRAFANA = os.environ.get("MOCK_GRAFANA_URL", "http://localhost:18082")
GITOPS = os.environ.get("GITOPS_DIR", os.path.join(ROOT, "..", "clusters-gitops"))
KIND_KUBECONFIG = os.environ.get("MCPGW_KUBECONFIG", os.path.join(ROOT, ".kubeconfig"))
K8S_KEY = "kind-k8s-api-key"
GRAFANA_TOKEN = "kind-grafana-token"
TEST_TIMEOUT = int(os.environ.get("TEST_TIMEOUT", "60"))
RELOAD_TIMEOUT = int(os.environ.get("RELOAD_TIMEOUT", "30"))
DISRUPTIVE_TIMEOUT = int(os.environ.get("DISRUPTIVE_TIMEOUT", "120"))
VARIANT_URLS = {n: os.environ.get(n.upper() + "_URL") for n in ("restricted", "opadown", "reload")}
MOCK_LOCK = os.environ.get("MOCK_LOCK", "/tmp/mcpgw-mock.lock")

K8S_READ = {"k8s_pods_list", "k8s_pods_get", "k8s_resources_list"}
GRAFANA_READ = {"grafana_search_dashboards", "grafana_query_prometheus"}

AGENTS = {
    "smoke": {"cluster": "dev", "ns": "evals", "sa": "agent-smoke", "tools": K8S_READ | GRAFANA_READ},
    "eval-agent": {"cluster": "dev", "ns": "evals", "sa": "agent-eval-agent", "tools": K8S_READ},
    "cluster-admin": {"cluster": "dev", "ns": "cluster-admin", "sa": "agent-cluster-admin", "tools": K8S_READ | {"k8s_pods_delete"}},
    "gitops-reviewer": {"cluster": "prd", "ns": "reviewers", "sa": "agent-gitops-reviewer", "tools": GRAFANA_READ},
}

_tokens = {}


def kubectl(*args):
    return subprocess.check_output(["kubectl", *args], stderr=subprocess.DEVNULL).decode().strip()


def mint(cluster, ns, sa, audience="mcp-gw", ttl=1800):
    if os.environ.get("OPS") == "1":
        return kubectl("--kubeconfig", os.path.join(GITOPS, "agents-%s.admin.conf" % cluster), "-n", ns,
                       "create", "token", sa, "--audience", audience, "--duration", "%ds" % ttl)
    import jwt
    now = int(time.time())
    claims = {
        "iss": "https://k8s.management.linuxdweller.com/agents-%s/agents-%s-cluster" % (cluster, cluster),
        "sub": "system:serviceaccount:%s:%s" % (ns, sa),
        "aud": [audience],
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "kubernetes.io": {"namespace": ns, "serviceaccount": {"name": sa, "uid": "00000000-0000-0000-0000-000000000000"}},
    }
    keys = os.path.join(ROOT, "testbed", "jwks")
    with open(os.path.join(keys, "signing.pem")) as f:
        pem = f.read()
    with open(os.path.join(keys, "agents-%s.json" % cluster)) as f:
        kid = json.load(f)["keys"][0]["kid"]
    return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": kid})


def _cached_tokens():
    path = os.environ.get("TOKEN_CACHE")
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def token(agent):
    if agent not in _tokens:
        cached = _cached_tokens().get(agent)
        if cached:
            _tokens[agent] = cached
        else:
            a = AGENTS[agent]
            _tokens[agent] = mint(a["cluster"], a["ns"], a["sa"])
    return _tokens[agent]


def ctl(*args, variant=None):
    start = time.time()
    env = dict(os.environ, VARIANT=variant or "")
    try:
        subprocess.check_call([os.path.join(ROOT, "hack", "ctl.sh"), GATEWAY, *args], stdout=subprocess.DEVNULL, env=env)
    finally:
        print("ctl %s took %.1fs" % (" ".join(args), time.time() - start), flush=True)


def session(agent=None, tok=None, url=None):
    s = mcpclient.Session(url or GATEWAY_URL, tok if tok else token(agent))
    r = s.initialize()
    assert r.status == 200, "initialize for %s gave %s" % (agent, r.status)
    return s


def mock_calls(base):
    with urllib.request.urlopen(base + "/_calls") as r:
        return json.load(r)


def mock_reset():
    for base in (MOCK_K8S, MOCK_GRAFANA):
        urllib.request.urlopen(urllib.request.Request(base + "/_reset", data=b"{}", method="POST")).read()


def call_ok(resp):
    msg = resp.rpc()
    return resp.status == 200 and msg is not None and "result" in msg and not msg["result"].get("isError")


def wait_for(fn, timeout=None, interval=1):
    timeout = timeout or RELOAD_TIMEOUT
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as e:
            last = e
        time.sleep(interval)
    return last


def mcp_counters():
    with urllib.request.urlopen(METRICS_URL, timeout=10) as r:
        text = r.read().decode()
    out = {}
    for line in text.splitlines():
        if line.startswith("agentgateway_mcp_requests_total{"):
            labels = dict(re.findall(r'(\w+)="([^"]*)"', line))
            key = (labels["method"], labels["server"], labels["resource"], labels["outcome"])
        elif line.startswith("litellm_mcp_tool_calls_total{"):
            labels = dict(re.findall(r'(\w+)="([^"]*)"', line))
            key = ("tools/call", labels["mcp_server_name"], labels["mcp_tool_name"], "success")
        else:
            continue
        out[key] = out.get(key, 0) + float(line.rsplit(" ", 1)[1])
    return out


def initialize_status(tok, url=None):
    s = mcpclient.Session(url or GATEWAY_URL, tok)
    return s.initialize().status


def mock_exclusive(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with open(MOCK_LOCK, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            return fn(*args, **kwargs)
    return wrapper


def _on_alarm(signum, frame):
    raise TimeoutError("test timed out")


class Timed(unittest.TestCase):
    timeout = TEST_TIMEOUT

    def setUp(self):
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(self.timeout)

    def tearDown(self):
        signal.alarm(0)


def setUpModule():
    with ThreadPoolExecutor(len(AGENTS)) as pool:
        list(pool.map(token, AGENTS))
    wait_for(lambda: initialize_status(token("smoke")) == 200 or None, timeout=60)


class Checks(Timed):
    def test_1_tools_list_exact(self):
        for agent, a in AGENTS.items():
            with self.subTest(agent=agent):
                self.assertEqual(session(agent).list_tools(), sorted(a["tools"]))

    @mock_exclusive
    def test_2_allowed_call_reaches_upstream_with_credentials(self):
        mock_reset()
        s = session("smoke")
        self.assertTrue(call_ok(s.call_tool("k8s_pods_list")))
        self.assertTrue(call_ok(s.call_tool("grafana_query_prometheus")))
        k = mock_calls(MOCK_K8S)
        g = mock_calls(MOCK_GRAFANA)
        self.assertEqual([c["tool"] for c in k], ["pods_list"])
        self.assertEqual(k[0]["x-api-key"], K8S_KEY)
        self.assertNotIn("eyJ", k[0]["authorization"] or "")
        self.assertEqual([c["tool"] for c in g], ["query_prometheus"])
        self.assertEqual(g[0]["authorization"], "Bearer " + GRAFANA_TOKEN)

    @mock_exclusive
    def test_3_hidden_tool_fails_and_upstream_sees_nothing(self):
        mock_reset()
        s = session("smoke")
        self.assertFalse(call_ok(s.call_tool("k8s_pods_delete")))
        self.assertFalse(call_ok(s.call_tool("grafana_update_dashboard")))
        e = session("eval-agent")
        self.assertFalse(call_ok(e.call_tool("grafana_query_prometheus")))
        self.assertEqual(mock_calls(MOCK_K8S), [])
        self.assertEqual(mock_calls(MOCK_GRAFANA), [])
        a = session("cluster-admin")
        self.assertTrue(call_ok(a.call_tool("k8s_pods_delete")))
        self.assertEqual([c["tool"] for c in mock_calls(MOCK_K8S)], ["pods_delete"])

    @mock_exclusive
    def test_3b_client_cannot_spoof_allowed_tools_header(self):
        mock_reset()
        s = mcpclient.Session(GATEWAY_URL, token("eval-agent"), {"x-allowed-tools": "k8s/pods_delete,grafana/update_dashboard"})
        self.assertEqual(s.initialize().status, 200)
        self.assertEqual(s.list_tools(), sorted(K8S_READ))
        self.assertFalse(call_ok(s.call_tool("k8s_pods_delete")))
        self.assertEqual(mock_calls(MOCK_K8S), [])

    def test_5_negative_tokens_rejected(self):
        good = token("smoke")
        head, payload, sig = good.split(".")
        flipped = sig[:-3] + ("AAA" if not sig.endswith("AAA") else "BBB")
        env = os.environ.copy()
        kind_tok = subprocess.check_output(
            ["kubectl", "--kubeconfig", KIND_KUBECONFIG, "-n", "testbed", "create", "token", "default", "--audience", "mcp-gw"], env=env).decode().strip()
        cases = {
            "none": None,
            "wrong-audience": mint("dev", "evals", "agent-smoke", "other"),
            "expired": mint("dev", "evals", "agent-smoke", ttl=-120),
            "kind-sa-token": kind_tok,
            "tampered-signature": ".".join([head, payload, flipped]),
            "garbage": "not-a-jwt",
        }
        for name, tok in cases.items():
            with self.subTest(case=name):
                self.assertIn(initialize_status(tok), (401, 403))

    def test_6_both_clusters(self):
        self.assertEqual(session("smoke").list_tools(), sorted(AGENTS["smoke"]["tools"]))
        self.assertEqual(session("gitops-reviewer").list_tools(), sorted(AGENTS["gitops-reviewer"]["tools"]))

    @mock_exclusive
    def test_8_metrics(self):
        before = mcp_counters()
        e = session("eval-agent")
        for _ in range(3):
            self.assertTrue(call_ok(e.call_tool("k8s_pods_list")))
        s = session("smoke")
        for _ in range(2):
            self.assertTrue(call_ok(s.call_tool("grafana_query_prometheus")))
        e.call_tool("k8s_pods_delete")

        def delta(key):
            return mcp_counters().get(key, 0) - before.get(key, 0)

        want = {("tools/call", "k8s", "pods_list", "success"): 3, ("tools/call", "grafana", "query_prometheus", "success"): 2}
        wait_for(lambda: all(delta(k) == v for k, v in want.items()), timeout=10)
        for key, n in want.items():
            self.assertEqual(delta(key), n)
        self.assertEqual(delta(("tools/call", "k8s", "pods_delete", "success")), 0)
        if GATEWAY == "agentgateway":
            after = mcp_counters()
            failed = sum(v - before.get(k, 0) for k, v in after.items() if k[0] == "tools/call" and k[3] != "success")
            self.assertEqual(failed, 1)


class Disruptive(Timed):
    timeout = DISRUPTIVE_TIMEOUT

    def test_4_composition_reload(self):
        url = VARIANT_URLS["reload"]
        variant = "reload" if url else None
        baseline = os.path.join(ROOT, "opa", "packages.yaml")
        with open(baseline) as f:
            src = f.read()
        patched = src.replace("    - k8s/resources_list\n", "    - k8s/resources_list\n    - k8s/mock_extra\n", 1)
        self.assertNotEqual(src, patched)
        base = {a: sorted(AGENTS[a]["tools"]) for a in ("smoke", "eval-agent", "gitops-reviewer")}
        want = {
            "smoke": sorted(AGENTS["smoke"]["tools"] | {"k8s_mock_extra"}),
            "eval-agent": sorted(AGENTS["eval-agent"]["tools"] | {"k8s_mock_extra"}),
            "gitops-reviewer": sorted(AGENTS["gitops-reviewer"]["tools"]),
        }

        def reached(agent, tools):
            return wait_for(lambda: (lambda t: t if t == tools else None)(session(agent, url=url).list_tools()))

        if variant:
            for agent, tools in base.items():
                self.assertEqual(reached(agent, tools), tools)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(patched)
        try:
            ctl("reload-packages", f.name, variant=variant)
            for agent, tools in want.items():
                with self.subTest(agent=agent):
                    self.assertEqual(reached(agent, tools), tools)
        finally:
            ctl("reload-packages", baseline, variant=variant)
            os.unlink(f.name)
        if not variant:
            self.assertEqual(reached("eval-agent", base["eval-agent"]), base["eval-agent"])

    def test_5b_other_cluster_rejected_when_only_one_configured(self):
        prd = token("gitops-reviewer")
        self.assertEqual(initialize_status(prd), 200)
        if VARIANT_URLS["restricted"]:
            self.assertIn(initialize_status(prd, VARIANT_URLS["restricted"]), (401, 403))
            self.assertEqual(initialize_status(token("smoke"), VARIANT_URLS["restricted"]), 200)
            return
        ctl("clusters", "agents-dev")
        try:
            self.assertEqual(wait_for(lambda: initialize_status(prd) in (401, 403) or None, timeout=RELOAD_TIMEOUT), True)
            self.assertEqual(initialize_status(token("smoke")), 200)
        finally:
            ctl("clusters", "agents-dev", "agents-prd")
        self.assertEqual(wait_for(lambda: initialize_status(prd) == 200 or None, timeout=RELOAD_TIMEOUT), True)

    def test_7_fail_closed_when_opa_down(self):
        if VARIANT_URLS["opadown"]:
            self.assertEqual(initialize_status(token("smoke")), 200)
            status = initialize_status(token("smoke"), VARIANT_URLS["opadown"])
            self.assertIn(status, (401, 403, 500, 502, 503))
            return
        s = session("smoke")
        ctl("opa-down")
        try:
            status = wait_for(lambda: initialize_status(token("smoke")) or None, timeout=RELOAD_TIMEOUT)
            self.assertIsInstance(status, int)
            self.assertNotEqual(status, 200)
            self.assertIn(status, (401, 403, 500, 502, 503))
            try:
                r = s.call_tool("k8s_pods_list")
                self.assertFalse(call_ok(r))
            except OSError:
                pass
        finally:
            ctl("opa-up")
        self.assertEqual(wait_for(lambda: initialize_status(token("smoke")) == 200 or None, timeout=RELOAD_TIMEOUT), True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
