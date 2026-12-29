# MCP Gateway Architecture

Two candidate proxies front the same two upstream MCP servers (Kubernetes and Grafana) and share one authorization policy (OPA/Rego).

| | agentgateway | LiteLLM |
|---|---|---|
| Namespace | `telemetry-system` | `litellm` |
| Public host | `mcp-agw.ops.linuxdweller.com` | `mcp-litellm.ops.linuxdweller.com` (`/mcp`) |
| Deployed from | Kustomize (`agentgateway/ops`) | Helm chart `litellm-helm` 1.110.4 + raw manifests (`litellm/ops/manifests`) |
| JWT verification | agentgateway `jwtAuth` (strict), JWKS files from a sidecar | `custom_auth.py` (PyJWT + `PyJWKClient`) |
| Policy enforcement | ext_authz gRPC to OPA, then `mcpAuthorization` CEL rule on `x-allowed-tools` | `custom_auth` calls OPA over HTTP, builds per-request `object_permission` |
| State | none | Postgres StatefulSet |

## Request flow (shared by both)

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant E as Envoy Gateway<br/>(envoy/external)
    participant P as Proxy<br/>(agentgateway or LiteLLM)
    participant O as OPA
    participant U as Upstream MCP<br/>(k8s / grafana)

    A->>E: MCP request + Bearer SA token<br/>(aud=mcp-gw, iss=agents-dev|agents-prd)
    E->>P: HTTPRoute forward
    P->>P: verify signature, iss, aud, exp via JWKS
    P->>O: claims (envoy jwt_authn metadata shape)
    O->>O: identity -> matched bindings -> granted packages<br/>-> graph.reachable includes -> allowed tools
    O-->>P: x-tool-packages, x-allowed-tools (or 403)
    P->>P: filter tools/list, authorize tools/call
    P->>U: call with backend credential
    U-->>P: result
    P-->>A: result
```

## Policy model (shared)

Source of truth is `opa/authz.rego` and `opa/packages.yaml`. Both proxies ship copies of it to an OPA sidecar that loads it as a bundle.

```mermaid
flowchart LR
    subgraph claims["JWT claims"]
        iss["iss -> cluster<br/>(agents-dev, agents-prd)"]
        ns["kubernetes.io/namespace"]
        sa["kubernetes.io/serviceaccount/name<br/>strip agent- -> agent"]
    end

    iss --> ident
    ns --> ident
    sa --> ident
    ident["identity<br/>{cluster, namespace, agent, sub, iss}"]

    subgraph data["packages.yaml (OPA data.yaml)"]
        bindings["bindings[]<br/>match: cluster / namespace / agent<br/>packages: [...]"]
        packages["packages{}<br/>tools: [server/tool]<br/>includes: [package]"]
    end

    ident -->|every match key holds| matched["matched_bindings"]
    bindings --> matched
    matched --> granted["granted_packages"]
    granted -->|graph.reachable over includes| resolved["resolved_packages"]
    packages --> resolved
    resolved --> allowed["allowed_tools"]
    resolved --> result
    allowed --> result{{"result<br/>allowed + headers<br/>x-tool-packages, x-allowed-tools<br/>else 403"}}
```

Package composition (current `packages.yaml`):

```mermaid
flowchart TD
    observer --> k8s-read
    observer --> grafana-read
    k8s-admin --> k8s-read
    grafana-sql --> grafana-read
    k8s-read --- t1["14 k8s read tools"]
    grafana-read --- t2["14 grafana read tools"]
    k8s-admin --- t3["+ k8s/pods_delete"]
    grafana-sql --- t4["+ grafana/query_sql"]
```

Bindings:

| Binding | cluster | namespace | agent | packages |
|---|---|---|---|---|
| `smoke-dev` | agents-dev | evals | smoke | observer |
| `eval-agent-dev` | agents-dev | evals | eval-agent | k8s-read |
| `gitops-reviewer-prd` | agents-prd | reviewers | gitops-reviewer | grafana-read |
| `cluster-admin-dev` | agents-dev | cluster-admin | cluster-admin | k8s-admin |

Tests live in `opa/authz_test.rego`; the bundle servers exclude `*_test.rego`.

## agentgateway

Single Deployment (1 replica, `Recreate`) with one init container and four containers sharing a pod network, so everything talks over `localhost`.

```mermaid
flowchart TB
    client["Agent"] -->|HTTPS| envoy

    subgraph envoyns["ns: envoy"]
        envoy["Gateway external"]
    end

    envoy -->|HTTPRoute agentgateway<br/>mcp-agw.ops.linuxdweller.com| svc

    subgraph ns["ns: telemetry-system  (Application: agentgateway, path agentgateway/ops)"]
        svc["Service agentgateway<br/>3000 mcp, 15020 metrics"]
        sm["ServiceMonitor<br/>/metrics every 30s"]
        sa["ServiceAccount agentgateway<br/>automount token off"]

        subgraph pod["Pod agentgateway (runAsNonRoot 65532, RO rootfs, drop ALL)"]
            direction TB
            init["initContainer jwks-init<br/>sidecar.py ONCE=1<br/>python:3.13-alpine"]
            agw["agentgateway v1.8.1<br/>:3000 MCP, :15020 metrics, :15021 ready<br/>jwtAuth strict, extAuthz, mcpAuthorization"]
            opa["opa 1.23.3-envoy<br/>gRPC ext_authz :9191<br/>API :8181, diag :8282"]
            bundle["opa-bundle<br/>server.py :8080<br/>serves /bundle.tar.gz (ETag)"]
            jwks["jwks-sidecar<br/>sidecar.py, every 300s"]

            jwksvol[("emptyDir jwks<br/>agents-dev.json<br/>agents-prd.json")]
            seal[("projected SA token<br/>aud: ops-cluster URL, 1h")]
        end

        cmcfg[/"ConfigMap agentgateway-config<br/>config.yaml"/]
        cmpol[/"ConfigMap agentgateway-policy<br/>authz.rego, packages.yaml"/]
        cmscr[/"ConfigMap agentgateway-scripts<br/>sidecar.py, server.py"/]
        sk[/"ExternalSecret + Password generator<br/>agentgateway-session-key"/]
        gtok[/"Secret grafana-mcp-server-token"/]
    end

    svc --> agw
    sm -.scrapes.-> svc
    pod -.runs as.-> sa

    cmcfg --> agw
    cmpol --> bundle
    cmscr --> init
    cmscr --> jwks
    cmscr --> bundle
    sk -->|SESSION_KEY| agw
    gtok -->|/secrets/grafana-token| agw

    seal --> init
    seal --> jwks
    init -->|writes| jwksvol
    jwks -->|refreshes| jwksvol
    jwksvol -->|jwks file| agw

    agw -->|ext_authz gRPC localhost:9191| opa
    opa -->|poll 2-5s http://localhost:8080| bundle

    agw -->|"mcp (streamable HTTP)<br/>target k8s"| k8s["kubernetes-mcp-server<br/>ns kubernetes-mcp-server :8080/mcp"]
    agw -->|"sse + Bearer token<br/>target grafana"| graf["grafana-mcp<br/>ns telemetry-system :8000/sse"]

    jwks -->|"GET /openid/v1/jwks<br/>Bearer projected token"| mgmt["management cluster proxy<br/>k8s.management.linuxdweller.com"]
    init --> mgmt
    mgmt --> clusterapi["agents-dev / agents-prd<br/>API servers"]
```

Containers:

| Container | Image | Role |
|---|---|---|
| `jwks-init` (init) | `python:3.13-alpine` | One-shot fetch of both clusters' JWKS so the gateway starts with keys |
| `agentgateway` | `agentgateway:v1.8.1` | MCP proxy on `:3000`, prefix mode `always` (tools exposed as `k8s/...`, `grafana/...`) |
| `opa` | `opa:1.23.3-envoy` | Envoy ext_authz gRPC plugin on `:9191`, path `opa/authz/result`; ready only after bundle loads (`/health?bundles`) |
| `opa-bundle` | `python:3.13-alpine` | Builds a tar.gz from the policy ConfigMap (`*.rego`, `packages.yaml` renamed to `data.yaml`); ETag for 304 |
| `jwks-sidecar` | `python:3.13-alpine` | Refreshes JWKS every 300s; keeps last good file or writes `{"keys": []}` on first failure |

Gateway policy chain in `config.yaml` (rendered from `config.yaml.tmpl` by `render.sh`, `PROFILE=ops|kind`):

1. `jwtAuth` strict, one provider per agent cluster (`issuer`, `audiences: [mcp-gw]`, `jwks` file).
2. `extAuthz` to `localhost:9191`, `failureMode: deny`; OPA returns `x-allowed-tools`.
3. `mcpAuthorization` CEL: `x-allowed-tools` must contain `<target>/<tool>`.
4. Per-target `backendAuth`: grafana gets `Authorization: Bearer` from `/secrets/grafana-token`. In the kind profile the k8s target gets `x-api-key` from `/secrets/k8s-api-key`.

RBAC on the agent clusters (`agentgateway/jwks-discovery.yaml`): a ClusterRoleBinding on each agent cluster grants `system:service-account-issuer-discovery` to the gateway's SPIFFE identity, so the sidecar can read the JWKS.

## LiteLLM

Helm chart for the proxy, plus a plain-manifest directory for everything around it. Auth and policy live inside the LiteLLM pod via a Python hook and an OPA sidecar.

```mermaid
flowchart TB
    client["Agent"] -->|HTTPS| envoy

    subgraph envoyns["ns: envoy"]
        envoy["Gateway external"]
    end

    envoy -->|"HTTPRoute litellm-mcp<br/>mcp-litellm.ops.linuxdweller.com /mcp"| svc

    subgraph ns["ns: litellm  (Application: litellm, 3 sources)"]
        direction TB
        svc["Service litellm :4000"]
        sm["ServiceMonitor litellm<br/>/metrics every 30s"]
        sa["ServiceAccount litellm<br/>wave -3"]

        subgraph pod["Pod litellm (Helm chart)"]
            direction TB
            llm["litellm v1.110.4<br/>MCP aggregator :4000<br/>custom_auth.user_api_key_auth<br/>PYTHONPATH=/etc/mcpgw"]
            opa["extra container opa 1.9.0<br/>API 127.0.0.1:8181<br/>bundle poll 2-5s"]
            bundle["extra container opa-bundle<br/>server.py :8080"]
            jtok[("projected SA token<br/>aud: ops-cluster URL, 1h<br/>/var/run/mcpgw-jwks")]
        end

        subgraph cms["ConfigMaps (render-configmaps.sh --ops)"]
            cmauth[/"litellm-mcpgw-auth<br/>custom_auth.py"/]
            cmopa[/"litellm-mcpgw-opa<br/>authz.rego (tabs expanded), packages.yaml"/]
            cmb[/"litellm-mcpgw-opa-bundle<br/>server.py"/]
        end

        subgraph pg["Postgres"]
            pgsvc["Service litellm-postgres :5432"]
            pgss["StatefulSet postgres:17-alpine<br/>PVC 5Gi ceph-block"]
        end

        mig["Job litellm-migrations<br/>Sync hook, wave -1<br/>prisma migrate"]

        subgraph eso["External Secrets (wave -3/-2)"]
            gen["Password generator litellm-generated<br/>master, db, salt"]
            s1["litellm-master-key"]
            s2["litellm-db"]
            s3["litellm-salt"]
            s4["litellm-mcp-credentials<br/>K8S_MCP_API_KEY, GRAFANA_MCP_TOKEN"]
            ss["SecretStore telemetry-system-secrets<br/>SA litellm-eso"]
        end
    end

    subgraph tsns["ns: telemetry-system"]
        role["Role + RoleBinding<br/>get grafana-mcp-server-token"]
        gsec["Secret grafana-mcp-server-token"]
    end

    svc --> llm
    sm -.scrapes.-> svc
    pod -.runs as.-> sa

    cmauth --> llm
    cmopa --> bundle
    cmb --> bundle
    jtok --> llm

    llm -->|"POST /v1/data/opa/authz/result"| opa
    opa -->|poll| bundle

    gen --> s1
    gen --> s2
    gen --> s3
    s1 -->|masterkey| llm
    s3 -->|LITELLM_SALT_KEY| llm
    s4 -->|env| llm
    s2 --> pgss
    s2 --> llm
    s2 --> mig
    ss --> role
    role --> gsec
    gsec --> s4
    ss -.uses.-> s4

    llm -->|prisma, DISABLE_SCHEMA_UPDATE=true| pgsvc
    pgsvc --> pgss
    mig -->|schema| pgsvc

    llm -->|"http, x-api-key<br/>server k8s"| k8s["mcp-k8s.ops.linuxdweller.com/mcp"]
    llm -->|"sse, bearer<br/>server grafana"| graf["mcp-grafana.ops.linuxdweller.com/sse"]

    llm -->|"GET /openid/v1/jwks<br/>Bearer projected token (PyJWKClient)"| mgmt["management cluster proxy"]
    mgmt --> clusterapi["agents-dev / agents-prd<br/>API servers"]
```

Sync ordering (Argo CD waves):

```mermaid
flowchart LR
    w3["wave -3<br/>ServiceAccount<br/>Password generator"] --> w2["wave -2<br/>ExternalSecrets, SecretStore<br/>Postgres, grafana-token Role"]
    w2 --> w1["wave -1<br/>Sync hook: litellm-migrations Job<br/>(after Postgres)"]
    w1 --> w0["wave 0<br/>Helm release: litellm Deployment,<br/>Service, ConfigMaps, HTTPRoute, ServiceMonitor"]
```

Per-request logic in `custom_auth.py`:

1. Strip `Bearer`, read unverified `iss`, reject if not in `MCPGW_ISSUERS`.
2. Fetch the signing key through `PyJWKClient` (5 min cache, Bearer projected token, falls back to last good keys), verify RS256, `aud=mcp-gw`, require `exp, iss, sub, aud`.
3. POST claims to OPA wrapped in the Envoy `jwt_authn` metadata shape, so the same Rego works unchanged.
4. Split `x-allowed-tools` into `{server: [tools]}` and return `UserAPIKeyAuth` with identity `agent@cluster` and an `object_permission` (`mcp_servers`, `mcp_tool_permissions`). LiteLLM enforces tool visibility from that.
5. Any failure raises a generic `unauthorized`.

Other details:

- `MCP_TOOL_PREFIX_SEPARATOR: _`, so LiteLLM exposes tools as `k8s_<tool>`, not `k8s/<tool>`.
- `migrationJob.enabled: false` in the chart; migrations run from the Sync-hook Job and the proxy runs with `DISABLE_SCHEMA_UPDATE=true`.
- `podAnnotations.mcpgw/auth-hash` is a hash of `custom_auth.py` and `opa-bundle/server.py`, so a change rolls the pod. `render-configmaps.sh --check` runs in CI to catch drift.
- Prometheus callback is enabled; the chart's own metrics server and ServiceMonitor are off in favour of `litellm/ops/manifests/servicemonitor.yaml`.
- Agent-cluster RBAC (`litellm/clusters/litellm-jwks-discovery.yaml`) grants JWKS discovery to the SPIFFE identity of `ns/litellm/sa/litellm`.

## Side by side

```mermaid
flowchart LR
    subgraph agw["agentgateway pod"]
        direction TB
        a1["agentgateway<br/>(JWT verify + MCP proxy)"]
        a2["opa (ext_authz gRPC)"]
        a3["opa-bundle"]
        a4["jwks-sidecar + jwks-init"]
        a1 -- gRPC --> a2
        a2 -- bundle --> a3
        a4 -- jwks files --> a1
    end

    subgraph ll["litellm pod"]
        direction TB
        l1["litellm<br/>(proxy + custom_auth.py<br/>JWT verify in-process)"]
        l2["opa (REST)"]
        l3["opa-bundle"]
        l1 -- HTTP --> l2
        l2 -- bundle --> l3
    end

    pol[("opa/authz.rego<br/>opa/packages.yaml")]
    pol -->|hack/sync-ops.sh copies to agentgateway/ops/files| agw
    pol -->|render-configmaps.sh --ops| ll

    agw --> up1["k8s MCP + Grafana MCP<br/>(in-cluster services)"]
    ll --> up2["k8s MCP + Grafana MCP<br/>(via public ops hostnames)"]
```

Differences worth noting:

- JWKS: agentgateway needs a sidecar and init container to materialise JWKS files, LiteLLM fetches them in-process.
- OPA image: agentgateway uses the `-envoy` build for the gRPC ext_authz plugin, LiteLLM uses the plain image and REST.
- Upstream routing: agentgateway reaches the MCP servers by in-cluster service DNS, LiteLLM by the public `*.ops.linuxdweller.com` hostnames.
- Upstream credentials: agentgateway mounts the Grafana token directly from a Secret in its own namespace; LiteLLM copies it with an External Secrets `SecretStore` and cross-namespace Role.
- Hardening: the agentgateway pod sets `runAsNonRoot`, read-only rootfs and dropped capabilities; the LiteLLM pod uses chart defaults.

## Kind testbed

`hack/kind-up.sh` and `testbed/` run both gateways locally against mock MCP servers (`testbed/mock/mock_mcp.py`, services `mock-k8s` and `mock-grafana` in ns `testbed`) and a JWKS stub. `agentgateway/kind` patches the Deployment and Service, `litellm/kind` provides NodePorts and a plain Postgres, and `tests/` runs one suite parametrised by gateway URL (`hack/test.sh`).

The agent clusters are replaced by `testbed/genkeys.py` (RSA key under `testbed/jwks/`, gitignored) and the `jwks-stub` deployment, which serves `/<cluster>/<cluster>-cluster/openid/v1/jwks` for `agents-dev` and `agents-prd`. `tests/test_gateway.py` mints RS256 tokens locally with the same claim shape as Kubernetes service-account tokens, so the kind run needs no access to the agent clusters. `OPS=1` switches minting back to `kubectl create token` against the real clusters.

## Repo map

```
agentgateway/
  config.yaml.tmpl, render.sh        gateway config template (kind|ops profile)
  ops/                               Kustomize for ops-prd (Deployment, Service, HTTPRoute, ServiceMonitor, session key)
  ops/files/                         rendered config.yaml, copies of rego/packages, sidecar.py, server.py
  kind/                              local patches
  jwks-discovery.yaml                RBAC applied on the agent clusters
litellm/
  values.yaml, ops/values-ops.yaml   Helm values (base, ops overrides)
  custom_auth.py, opa-bundle/        in-pod auth hook and bundle server
  ops/manifests/                     ConfigMaps, secrets, Postgres, migrations Job, HTTPRoute, ServiceMonitor, ESO access
  render-configmaps.sh               generates ConfigMaps and values-ops.yaml
  kind/, clusters/                   local testbed, agent-cluster RBAC
opa/                                 authz.rego, packages.yaml, authz_test.rego
```
