package opa.authz_test

import data.opa.authz

_claims(ns, agent) := {
	"iss": "https://auth.example.com",
	"sub": sprintf("system:serviceaccount:%s:agent-%s", [ns, agent]),
	"kubernetes.io": {"namespace": ns, "serviceaccount": {"name": sprintf("agent-%s", [agent])}},
}

_input(ns, agent) := {"attributes": {"metadataContext": {"filterMetadata": {
	"envoy.filters.http.jwt_authn": {"jwt_payload": _claims(ns, agent)},
}}}}

_packages := {
	"a": {"tools": ["k8s/x"]},
	"b": {"includes": ["a"], "tools": ["k8s/y"]},
	"c": {"includes": ["b", "d"], "tools": ["grafana/z"]},
	"d": {"includes": ["c"], "tools": ["grafana/w"]},
	"e": {"includes": ["missing"], "tools": ["k8s/e"]},
}

_bindings := [
	{"name": "one", "match": {"namespace": "ns1", "agent": "bob"}, "packages": ["b"]},
	{"name": "any-ns", "match": {"agent": ["bob", "eve"]}, "packages": ["e"]},
	{"name": "cyc", "match": {"namespace": "ns2", "agent": "cy"}, "packages": ["c"]},
	{"name": "empty", "match": {}, "packages": ["a"]},
]

_result(i) := r if {
	r := authz.result with input as i with data.packages as _packages with data.bindings as _bindings
}

_matched(i) := m if {
	m := authz.matched_bindings with input as i with data.packages as _packages with data.bindings as _bindings
}

test_nested_include if {
	r := _result(_input("ns1", "bob"))
	r.allowed
	r.headers["x-tool-packages"] == "a,b,e"
	r.headers["x-allowed-tools"] == "k8s/e,k8s/x,k8s/y"
}

test_include_cycle_terminates if {
	r := _result(_input("ns2", "cy"))
	r.allowed
	r.headers["x-tool-packages"] == "a,b,c,d"
	r.headers["x-allowed-tools"] == "grafana/w,grafana/z,k8s/x,k8s/y"
}

test_unknown_identity_denied if {
	r := _result(_input("ns1", "nobody"))
	not r.allowed
	r.http_status == 403
}

test_empty_match_never_matches if {
	count(_matched(_input("ns1", "nobody"))) == 0
}

test_list_match_other_namespace if {
	r := _result(_input("ns2", "bob"))
	r.headers["x-tool-packages"] == "e"
}

test_missing_token_denied if {
	r := _result({"attributes": {}})
	not r.allowed
}

_tools(r) := split(r.headers["x-allowed-tools"], ",")

test_real_observer if {
	r := authz.result with input as _input("evals", "smoke")
	r.headers["x-tool-packages"] == "grafana-read,k8s-read,observer"
	"k8s/pods_list" in _tools(r)
	"grafana/query_prometheus" in _tools(r)
	not "k8s/pods_delete" in _tools(r)
	not "grafana/query_sql" in _tools(r)
}

test_real_admin if {
	r := authz.result with input as _input("cluster-admin", "cluster-admin")
	r.headers["x-tool-packages"] == "k8s-admin,k8s-read"
	"k8s/pods_delete" in _tools(r)
	"k8s/pods_list" in _tools(r)
}

test_real_reviewer_only_grafana if {
	r := authz.result with input as _input("reviewers", "gitops-reviewer")
	r.headers["x-tool-packages"] == "grafana-read"
	"grafana/search_dashboards" in _tools(r)
	every t in _tools(r) {
		startswith(t, "grafana/")
	}
}

test_same_agent_other_namespace_denied if {
	r := authz.result with input as _input("reviewers", "smoke")
	not r.allowed
}
