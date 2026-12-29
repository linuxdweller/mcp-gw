import os
import unittest

import mcpclient
import test_gateway as g

OPS = os.environ.get("OPS") == "1"
URL = os.environ.get("GATEWAY_URL", "https://mcp-agw.ops.linuxdweller.com/mcp")

K8S = {"k8s_" + t for t in (
    "api_resources_list configuration_contexts_list events_list namespaces_list nodes_log nodes_stats_summary "
    "nodes_top pods_get pods_list pods_list_in_namespace pods_log pods_top resources_get resources_list").split()}
GRAFANA = {"grafana_" + t for t in (
    "check_datasources_health describe_sql_table get_datasource list_datasources list_prometheus_label_names "
    "list_prometheus_label_values list_prometheus_metric_metadata list_prometheus_metric_names list_sql_databases "
    "list_sql_tables query_prometheus query_prometheus_histogram search_dashboards search_folders").split()}

EXPECTED = {
    "smoke": K8S | GRAFANA,
    "eval-agent": K8S,
    "cluster-admin": K8S,
    "gitops-reviewer": GRAFANA,
}


def session(agent=None, tok=None):
    s = mcpclient.Session(URL, tok or g.token(agent))
    r = s.initialize()
    assert r.status == 200, "initialize gave %s" % r.status
    return s


def result_text(resp):
    msg = resp.rpc()
    return "".join(c.get("text", "") for c in msg["result"]["content"])


@unittest.skipUnless(OPS, "set OPS=1 to run against the real deployment")
class Ops(unittest.TestCase):
    def test_1_tools_list_exact(self):
        for agent, tools in EXPECTED.items():
            with self.subTest(agent=agent):
                self.assertEqual(session(agent).list_tools(), sorted(tools))

    def test_2_allowed_calls_hit_real_servers(self):
        s = session("smoke")
        r = s.call_tool("k8s_namespaces_list")
        self.assertTrue(g.call_ok(r), r.body[:300])
        self.assertIn("kube-system", result_text(r))
        r = s.call_tool("grafana_list_datasources")
        self.assertTrue(g.call_ok(r), r.body[:300])
        self.assertIn("prometheus", result_text(r).lower())

    def test_3_hidden_tools_fail(self):
        self.assertFalse(g.call_ok(session("gitops-reviewer").call_tool("k8s_namespaces_list")))
        self.assertFalse(g.call_ok(session("eval-agent").call_tool("grafana_list_datasources")))
        self.assertFalse(g.call_ok(session("smoke").call_tool("grafana_query_sql", {"rawSql": "select 1"})))

    def test_3b_spoofed_header_ignored(self):
        s = mcpclient.Session(URL, g.token("eval-agent"), {"x-allowed-tools": "grafana/list_datasources"})
        s.initialize()
        self.assertEqual(s.list_tools(), sorted(K8S))

    def test_5_negative_tokens_rejected(self):
        good = g.token("smoke")
        head, payload, sig = good.split(".")
        cases = {
            "none": None,
            "wrong-audience": g.mint("dev", "evals", "agent-smoke", "other"),
            "tampered-signature": ".".join([head, payload, sig[:-3] + ("AAA" if not sig.endswith("AAA") else "BBB")]),
            "garbage": "not-a-jwt",
        }
        for name, tok in cases.items():
            with self.subTest(case=name):
                self.assertIn(mcpclient.Session(URL, tok).initialize().status, (401, 403))

    def test_6_both_clusters(self):
        self.assertEqual(session("smoke").list_tools(), sorted(EXPECTED["smoke"]))
        self.assertEqual(session("gitops-reviewer").list_tools(), sorted(GRAFANA))

    @unittest.skipUnless(os.environ.get("METRICS_URL"), "needs METRICS_URL")
    def test_8_metrics(self):
        before = g.mcp_counters()
        s = session("smoke")
        for _ in range(3):
            self.assertTrue(g.call_ok(s.call_tool("k8s_namespaces_list")))
        after = g.mcp_counters()
        key = ("tools/call", "k8s", "namespaces_list", "success")
        self.assertEqual(after.get(key, 0) - before.get(key, 0), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
