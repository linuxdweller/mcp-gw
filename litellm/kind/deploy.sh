#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
root=$(cd "$here/.." && pwd)
. "$root/hack/lib.sh"
ctx=${KUBE_CONTEXT:-kind-mcp-gw}
cluster=${KIND_CLUSTER:-mcp-gw}
chart=${LITELLM_CHART:-oci://ghcr.io/berriai/litellm-helm}
chart_version=${LITELLM_CHART_VERSION:-1.110.4}
image=ghcr.io/berriai/litellm:v1.110.4
k="kubectl --context $ctx"

for i in $image openpolicyagent/opa:1.9.0 postgres:16-alpine python:3.13-alpine; do
  kind load docker-image "$i" --name "$cluster"
done

$k create namespace litellm --dry-run=client -o yaml | $k apply -f -
$k -n litellm create secret generic litellm-master-key --from-literal=masterkey="sk-$(openssl rand -hex 12)" --dry-run=client -o yaml | $k apply -f - >/dev/null
$k -n litellm create secret generic litellm-db --from-literal=username=litellm --from-literal=password=litellm --dry-run=client -o yaml | $k apply -f - >/dev/null
$k -n litellm create secret generic litellm-mcp-credentials \
  --from-literal=K8S_MCP_API_KEY=kind-k8s-api-key \
  --from-literal=GRAFANA_MCP_TOKEN=kind-grafana-token --dry-run=client -o yaml | $k apply -f - >/dev/null
"$here/render-configmaps.sh" litellm | $k apply -f -
$k -n litellm apply -f "$here/kind/postgres.yaml"
$k -n litellm rollout status deploy/litellm-postgres --timeout=180s

sum=$(cat "$here/values.yaml" "$here/values-kind.yaml" "$here/custom_auth.py" "$here/opa-bundle/server.py" "$root/opa/authz.rego" "$root/opa/packages.yaml" | sha256sum | cut -c1-16)-$chart_version
have=$($k get ns litellm -o jsonpath='{.metadata.annotations.mcpgw/deploy-hash}' 2>/dev/null || true)
if [ "$have" != "$sum" ] || ! $k -n litellm rollout status deploy/litellm --timeout=5s >/dev/null 2>&1; then
  $k -n litellm delete job litellm-migrations --ignore-not-found >/dev/null
  helm --kube-context "$ctx" upgrade --install litellm "$chart" --version "$chart_version" -n litellm \
    -f "$here/values.yaml" -f "$here/values-kind.yaml" --force-conflicts --wait --timeout 10m
  $k -n litellm rollout restart deploy/litellm >/dev/null
  $k -n litellm rollout status deploy/litellm --timeout=300s >/dev/null
  $k annotate ns litellm mcpgw/deploy-hash="$sum" --overwrite >/dev/null
fi
if $k -n litellm get deploy litellm -o json | grep -q 'min_delay_seconds=2'; then
  $k -n litellm get deploy litellm -o json | sed -e 's/min_delay_seconds=2/min_delay_seconds=1/' -e 's/max_delay_seconds=5/max_delay_seconds=1/' | $k replace -f - >/dev/null
  $k -n litellm rollout status deploy/litellm --timeout=300s >/dev/null
fi
$k -n litellm apply -f "$here/kind/nodeports.yaml"

variant() {
  local name=$1; shift
  $k -n litellm get deploy litellm -o json | python3 "$root/hack/variant.py" litellm litellm "$name" 4000 http "$@" | $k apply -f - >/dev/null
}

issuers=$($k -n litellm get deploy litellm -o json | python3 -c '
import json, sys
d = json.load(sys.stdin)
env = {e["name"]: e.get("value") for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
iss = json.loads(env["MCPGW_ISSUERS"])
print(json.dumps({k: v for k, v in iss.items() if "agents-dev" in k}))
')
variant restricted "litellm/MCPGW_ISSUERS=$issuers"
variant opadown "litellm/MCPGW_OPA_URL=http://127.0.0.1:9/v1/data/opa/authz/result"
$k -n litellm get cm litellm-mcpgw-opa -o json | python3 "$root/hack/cmcopy.py" litellm-mcpgw-opa-reload | $k apply -f - >/dev/null
variant reload "cm:litellm-mcpgw-opa=litellm-mcpgw-opa-reload"
$k -n litellm rollout status deploy/litellm-restricted deploy/litellm-opadown deploy/litellm-reload --timeout=300s >/dev/null
