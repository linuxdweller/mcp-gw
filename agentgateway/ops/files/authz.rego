# METADATA
# title: MCP gateway tool authorization
# description: >-
#   Maps the claims of a verified ServiceAccount token to the tool packages
#   it is bound to, resolves package includes, and returns the allowed tools.
package opa.authz

# METADATA
# title: JWT claims
# description: Payload of the token verified by the Envoy jwt_authn filter.
claims := input.attributes.metadataContext.filterMetadata["envoy.filters.http.jwt_authn"].jwt_payload

# METADATA
# title: Caller identity
# description: Cluster, namespace, agent and ServiceAccount derived from the token claims.
identity := {
	"cluster": cluster,
	"namespace": object.get(claims, ["kubernetes.io", "namespace"], ""),
	"agent": agent,
	"serviceaccount": sa,
	"sub": object.get(claims, "sub", ""),
	"iss": object.get(claims, "iss", ""),
} if {
	sa := object.get(claims, ["kubernetes.io", "serviceaccount", "name"], "")
	agent := trim_prefix(sa, "agent-")
	cluster := _cluster(object.get(claims, "iss", ""))
}

_cluster(iss) := c if {
	parts := split(trim_suffix(iss, "/"), "/")
	count(parts) >= 2
	c := parts[count(parts) - 2]
} else := ""

_matches(m) if {
	every k, v in m {
		_one_of(identity[k], v)
	}
}

_one_of(actual, expected) if {
	is_array(expected)
	actual in expected
}

_one_of(actual, expected) if {
	is_string(expected)
	actual == expected
}

# METADATA
# title: Matched bindings
# description: Bindings whose non-empty match selectors all hold for the caller identity.
matched_bindings contains b if {
	some b in data.bindings
	count(b.match) > 0
	_matches(b.match)
}

# METADATA
# title: Granted packages
# description: Packages named directly by the matched bindings.
granted_packages contains p if {
	some b in matched_bindings
	some p in b.packages
}

# METADATA
# title: Package graph
# description: Include edges between packages, as input to graph.reachable.
package_graph[name] := object.get(pkg, "includes", []) if {
	some name, pkg in data.packages
}

# METADATA
# title: Resolved packages
# description: Granted packages plus everything they include transitively, limited to defined packages.
resolved_packages := {p |
	some p in graph.reachable(package_graph, granted_packages)
	p in object.keys(data.packages)
}

# METADATA
# title: Allowed tools
# description: Tools exposed by the resolved packages.
allowed_tools := {t |
	some p in resolved_packages
	some t in object.get(data.packages[p], "tools", [])
}

# METADATA
# title: Authorization result
# description: Allowed with the resolved package and tool headers, or a 403 when the caller has no packages.
# scope: document
default result := {"allowed": false, "http_status": 403, "body": "no tool packages for this identity"}

result := {
	"allowed": true,
	"headers": {
		"x-tool-packages": concat(",", sort(resolved_packages)),
		"x-allowed-tools": concat(",", sort(allowed_tools)),
	},
} if {
	count(resolved_packages) > 0
}
