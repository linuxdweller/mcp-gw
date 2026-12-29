#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/../../hack/lib.sh"

"$root/hack/sync-ops.sh"
kc create ns agentgateway --dry-run=client -o yaml | kc apply -f - >/dev/null
PROFILE=kind "$root/agentgateway/render.sh" > "$root/agentgateway/kind/files/config.yaml"
kc kustomize "$root/agentgateway/kind" | sed -e 's/min_delay_seconds=2/min_delay_seconds=1/' -e 's/max_delay_seconds=5/max_delay_seconds=1/' | kc apply -f - >/dev/null
kc -n agentgateway rollout status deploy/agentgateway --timeout=180s
cm_name() { kc -n agentgateway get cm -l mcp-gw/config=$1 -o jsonpath='{.items[0].metadata.name}'; }
policy=$(cm_name policy)
config=$(cm_name gateway)
kc -n agentgateway get cm "$policy" -o json | python3 "$root/hack/cmcopy.py" agentgateway-policy-reload mcp-gw/config=policy-reload | kc apply -f - >/dev/null
CLUSTERS=agents-dev PROFILE=kind "$root/agentgateway/render.sh" > "${TMPDIR:-/tmp}/agw-config-restricted.yaml"
kc -n agentgateway create configmap agentgateway-config-restricted --from-file=config.yaml="${TMPDIR:-/tmp}/agw-config-restricted.yaml" --dry-run=client -o yaml | kc apply -f - >/dev/null
variant() {
  local name=$1; shift
  kc -n agentgateway get deploy agentgateway -o json | python3 "$root/hack/variant.py" agentgateway agentgateway "$name" 3000 mcp "$@" | kc apply -f - >/dev/null
}
variant opadown opa/OPA_GRPC_ADDR=:9999
variant restricted "cm:$config=agentgateway-config-restricted"
variant reload "cm:$policy=agentgateway-policy-reload"
kc -n agentgateway rollout status deploy/agentgateway-opadown deploy/agentgateway-restricted deploy/agentgateway-reload --timeout=180s
