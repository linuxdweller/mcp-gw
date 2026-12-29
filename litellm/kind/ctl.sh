#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/../../hack/lib.sh"
cmd=$1; shift

wait_rollout() {
  kc -n litellm rollout status deploy/litellm --timeout=240s >/dev/null
  for _ in $(seq 120); do
    n=$(kc -n litellm get pods -l app.kubernetes.io/name=litellm,!job-name --no-headers | wc -l)
    [ "$n" = 1 ] && curl -sf -o /dev/null "${LITELLM_HEALTH_URL:-http://localhost:14000/health/readiness}" && return 0
    sleep 2
  done
  return 1
}

case "$cmd" in
  reload-packages)
    kc -n litellm create configmap litellm-mcpgw-opa${VARIANT:+-$VARIANT} \
      --from-file=authz.rego="$root/opa/authz.rego" --from-file=packages.yaml="$1" \
      --dry-run=client -o yaml | kc apply -f - >/dev/null
    ;;
  opa-down)
    kc -n litellm set env deploy/litellm MCPGW_OPA_URL=http://127.0.0.1:9/v1/data/opa/authz/result >/dev/null
    wait_rollout
    ;;
  opa-up)
    kc -n litellm set env deploy/litellm MCPGW_OPA_URL=http://127.0.0.1:8181/v1/data/opa/authz/result >/dev/null
    wait_rollout
    ;;
  clusters)
    issuers=$(python3 - "$@" <<'PY'
import json, sys
base = "https://k8s.management.linuxdweller.com"
stub = "http://jwks-stub.testbed.svc:8080"
print(json.dumps({"%s/%s/%s-cluster" % (base, c, c): "%s/%s/%s-cluster/openid/v1/jwks" % (stub, c, c) for c in sys.argv[1:]}, separators=(", ", ":")))
PY
)
    kc -n litellm set env deploy/litellm MCPGW_ISSUERS="$issuers" >/dev/null
    wait_rollout
    ;;
  *) echo "unknown command $cmd" >&2; exit 1 ;;
esac
