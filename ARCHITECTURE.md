# MCP Gateway Architecture

Two candidate proxies front the same two upstream MCP servers (Kubernetes and Grafana) and share one authorization policy (OPA/Rego).

| | agentgateway | LiteLLM |
|---|---|---|
| Namespace | `telemetry-system` | `litellm` |
| Public host | `mcp-agw.ops.linuxdweller.com` | `mcp-litellm.ops.linuxdweller.com` (`/mcp`) |
| Deployed from | Kustomize (`agentgateway/ops`) | Helm chart `litellm-helm` 1.110.4 + raw manifests (`litellm/ops/manifests`) |
| JWT verification | agentgateway `jwtAuth` (strict), JWKS fetched from the auth server URL | `custom_auth.py` (PyJWT + `PyJWKClient`) |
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

    A->>E: MCP request + Bearer SA token<br/>(aud=mcp-gw, iss=auth server)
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

Source of truth is `opa/authz.rego` and `opa/packages.yaml`. Both proxies ship copies of it to an OPA sidecar. agentgateway mounts it as a directory that OPA loads from disk; LiteLLM serves it to OPA as a bundle.

```mermaid
flowchart LR
    subgraph claims["JWT claims"]
        ns["kubernetes.io/namespace"]
        sa["kubernetes.io/serviceaccount/name<br/>strip agent- -> agent"]
    end

    ns --> ident
    sa --> ident
    ident["identity<br/>{namespace, agent, sub, iss}"]

    subgraph data["packages.yaml (OPA data.yaml)"]
        bindings["bindings[]<br/>match: namespace / agent<br/>packages: [...]"]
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

| Binding | namespace | agent | packages |
|---|---|---|---|
| `smoke` | evals | smoke | observer |
| `eval-agent` | evals | eval-agent | k8s-read |
| `gitops-reviewer` | reviewers | gitops-reviewer | grafana-read |
| `cluster-admin` | cluster-admin | cluster-admin | k8s-admin |

Tests live in `opa/authz_test.rego`; the policy ConfigMaps exclude `*_test.rego`.

## agentgateway

Single Deployment (1 replica, `Recreate`) with two containers sharing a pod network, so everything talks over `localhost`.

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
            agw["agentgateway v1.8.1<br/>:3000 MCP, :15020 metrics, :15021 ready<br/>jwtAuth strict, extAuthz, mcpAuthorization"]
            opa["opa 1.23.3-envoy<br/>gRPC ext_authz :9191<br/>API :8181, diag :8282"]
        end

        cmcfg[/"ConfigMap agentgateway-config<br/>config.yaml"/]
        cmpol[/"ConfigMap agentgateway-policy<br/>authz.rego, packages.yaml"/]
        sk[/"ExternalSecret + Password generator<br/>agentgateway-session-key"/]
        gtok[/"Secret grafana-mcp-server-token"/]
    end

    svc --> agw
    sm -.scrapes.-> svc
    pod -.runs as.-> sa

    cmcfg --> agw
    cmpol -->|"mounted at /policy"| opa
    sk -->|SESSION_KEY| agw
    gtok -->|/secrets/grafana-token| agw

    agw -->|ext_authz gRPC localhost:9191| opa

    agw -->|"mcp (streamable HTTP)<br/>target k8s"| k8s["kubernetes-mcp-server<br/>ns kubernetes-mcp-server :8080/mcp"]
    agw -->|"sse + Bearer token<br/>target grafana"| graf["grafana-mcp<br/>ns telemetry-system :8000/sse"]

    agw -->|"GET /.well-known/jwks.json"| auth["auth server"]
```

Containers:

| Container | Image | Role |
|---|---|---|
| `agentgateway` | `agentgateway:v1.8.1` | MCP proxy on `:3000`, prefix mode `always` (tools exposed as `k8s/...`, `grafana/...`) |
| `opa` | `opa:1.23.3-envoy` | Envoy ext_authz gRPC plugin on `:9191`, path `opa/authz/result`; loads `/policy/authz.rego` and `/policy/data.yaml` from disk with `--watch`; ready on `/health` |

Gateway policy chain in `config.yaml` (rendered from `config.yaml.tmpl` by `render.sh`, `PROFILE=ops|kind`):

1. `jwtAuth` strict, one provider for the auth server (`issuer`, `audiences: [mcp-gw]`, `jwks` URL).
2. `extAuthz` to `localhost:9191`, `failureMode: deny`; OPA returns `x-allowed-tools`.
3. `mcpAuthorization` CEL: `x-allowed-tools` must contain `<target>/<tool>`.
4. Per-target `backendAuth`: grafana gets `Authorization: Bearer` from `/secrets/grafana-token`. In the kind profile the k8s target gets `x-api-key` from `/secrets/k8s-api-key`.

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

    llm -->|"GET /.well-known/jwks.json<br/>(PyJWKClient)"| auth["auth server"]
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
4. Split `x-allowed-tools` into `{server: [tools]}` and return `UserAPIKeyAuth` with identity `agent@namespace` and an `object_permission` (`mcp_servers`, `mcp_tool_permissions`). LiteLLM enforces tool visibility from that.
5. Any failure raises a generic `unauthorized`.

Other details:

- `MCP_TOOL_PREFIX_SEPARATOR: _`, so LiteLLM exposes tools as `k8s_<tool>`, not `k8s/<tool>`.
- `migrationJob.enabled: false` in the chart; migrations run from the Sync-hook Job and the proxy runs with `DISABLE_SCHEMA_UPDATE=true`.
- `podAnnotations.mcpgw/auth-hash` is a hash of `custom_auth.py` and `opa-bundle/server.py`, so a change rolls the pod. `render-configmaps.sh --check` runs in CI to catch drift.
- Prometheus callback is enabled; the chart's own metrics server and ServiceMonitor are off in favour of `litellm/ops/manifests/servicemonitor.yaml`.

## Side by side

```mermaid
flowchart LR
    subgraph agw["agentgateway pod"]
        direction TB
        a1["agentgateway<br/>(JWT verify + MCP proxy)"]
        a2["opa (ext_authz gRPC)"]
        a1 -- gRPC --> a2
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

- JWKS: agentgateway fetches the JWKS URL itself, LiteLLM fetches it in-process through `PyJWKClient`.
- Policy delivery: agentgateway mounts the policy ConfigMap into the OPA container, which loads the files from disk and watches them; LiteLLM runs an `opa-bundle` container that serves the policy to OPA over HTTP.
- OPA image: agentgateway uses the `-envoy` build for the gRPC ext_authz plugin, LiteLLM uses the plain image and REST.
- Upstream routing: agentgateway reaches the MCP servers by in-cluster service DNS, LiteLLM by the public `*.ops.linuxdweller.com` hostnames.
- Upstream credentials: agentgateway mounts the Grafana token directly from a Secret in its own namespace; LiteLLM copies it with an External Secrets `SecretStore` and cross-namespace Role.
- Hardening: the agentgateway pod sets `runAsNonRoot`, read-only rootfs and dropped capabilities; the LiteLLM pod uses chart defaults.

## Kind testbed

`hack/kind-up.sh` and `testbed/` run both gateways locally against mock MCP servers (`testbed/mock/mock_mcp.py`, services `mock-k8s` and `mock-grafana` in ns `testbed`) and a mock auth server. `agentgateway/kind` patches the Deployment and Service, `litellm/kind` provides NodePorts and a plain Postgres, and `tests/` runs one suite parametrised by gateway URL (`hack/test.sh`).

The auth server is replaced by `testbed/auth-server/server.py`, a deliberately insecure mock that generates a random RSA key at startup, serves `/.well-known/jwks.json` and mints RS256 tokens with the same claim shape as Kubernetes ServiceAccount tokens from an unauthenticated `POST /token`. `tests/test_gateway.py` requests its tokens from it (port-forwarded to `localhost:18083`), so the kind run needs no real auth server.

## Repo map

```
agentgateway/
  config.yaml.tmpl, render.sh        gateway config template (kind|ops profile)
  ops/                               Kustomize for ops-prd (Deployment, Service, HTTPRoute, ServiceMonitor, session key)
  ops/files/                         rendered config.yaml, copies of rego/packages
  kind/                              local patches
litellm/
  values.yaml, ops/values-ops.yaml   Helm values (base, ops overrides)
  custom_auth.py, opa-bundle/        in-pod auth hook and bundle server
  ops/manifests/                     ConfigMaps, secrets, Postgres, migrations Job, HTTPRoute, ServiceMonitor, ESO access
  render-configmaps.sh               generates ConfigMaps and values-ops.yaml
  kind/                              local testbed
opa/                                 authz.rego, packages.yaml, authz_test.rego
```
