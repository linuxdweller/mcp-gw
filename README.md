# MCP Gateway

## Repo layout

```
agentgateway/   config template, JWKS sidecar, OPA container, Helm values
litellm/        config, custom auth hook, Helm values
opa/            shared Rego: claims -> tool packages, packages.yaml, *_test.rego
testbed/        kind config, mock k8s and grafana MCP servers, JWKS stub (serves /<cluster>/<cluster>-cluster/openid/v1/jwks for a generated key; tests mint their own tokens)
tests/          one suite, parametrised by gateway URL
hack/           kind-up.sh, test.sh
```

## Running the kind tests

`GATEWAYS="agentgateway litellm" hack/test.sh` deploys both gateways, then runs the suite against each in parallel (about 10 s once the cluster and images exist, a few minutes on a fresh kind cluster).

- The disruptive scenarios (restricted issuers, OPA down, policy reload) run against extra instances of each gateway (`*-restricted`, `*-opadown`, `*-reload`) created by the deploy scripts with `hack/variant.py`, so nothing restarts during the run.
- Every test has a time limit (`TEST_TIMEOUT`, `DISRUPTIVE_TIMEOUT`, `RELOAD_TIMEOUT`).
- The host needs `fs.inotify.max_user_instances` of at least 512 for kind, or kube-proxy crash-loops with "too many open files".

## Initial Design and Requirements

Our goal is to create an MCP gateway which aggregates other MCP servers and proxies traffic to them. We call
it for the rest of the doc "MCP gateway".

First revision features:

1. Auth with the agent's Kubernetes ServiceAccount token (a JWT which contains claims for agent name).
   The MCP gateway will query a list of JWKS endpoint it trusts JWTs signed by those keys.
2. Expose all MCP server tools as a single list of tools. Would be nice if we can group the tools together based on preference / presets.
3. The MCP tools and server proxied to a client are defined as tool packages. A tool package is a list of tools which the client is allowed. A tool package can contain another tool packge, just like AWS Role can subset another Role (want to steal the syntax if possible for role composition).
4. The actual authz logic is derived from an OPA policy which is N-dimensional. It looks at the JWT claims and says whether or not an MCP tool from a given server is avilable to the client.
   I want a the policy to be "if claims match x and y and z" then get tool packages "x, y and z".
5. Expose prometheus metrics an otel collector will scrape.

It would be nice to have these features as second iteration, which we will do after all the above features were implemented and tested:

1. Expose a docs tool, which allows the agent to understand the tools it has access to and when to use them.
2. Log to a relational DB like Postgres an audit log of every tool call with which agent and calling user called it .
3. Code mode.

Possible candidates:

1. Agentgateway.
2. LiteLLM.

MCP servers it should proxy:

1. K8s https://github.com/containers/kubernetes-mcp-server.
2. Grafana https://github.com/grafana/mcp-grafana.

These both are already running and connected at clusters-gitops repo. See ../clusters-gitops/MCP.md for explanation.
