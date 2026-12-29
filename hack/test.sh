#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/lib.sh"

gateways=${GATEWAYS:-agentgateway}
stage() { echo "[${SECONDS}s] $*" >&2; }
logs=$(mktemp -d)
trap 'kill $(jobs -p) 2>/dev/null || true' EXIT

opa_test() {
  if command -v opa >/dev/null; then opa test "$root/opa"; else docker run --rm -v "$root/opa:/policy:ro" openpolicyagent/opa:1.23.3-envoy test /policy; fi
}
opa_test >"$logs/opa.log" 2>&1 &
opa_pid=$!
export TOKEN_CACHE="$logs/tokens.json"

"$root/hack/sync-ops.sh"
git -C "$root" diff --quiet -- agentgateway/ops/files || echo "warning: agentgateway/ops/files differ from opa/ or the template, commit them" >&2
stage kind-up
"$root/hack/kind-up.sh"
stage deploy

pids=()
for gw in $gateways; do
  case $gw in
    agentgateway) "$root/agentgateway/kind/deploy.sh" >"$logs/deploy-$gw.log" 2>&1 & ;;
    litellm) "$root/litellm/kind/deploy.sh" >"$logs/deploy-$gw.log" 2>&1 & ;;
  esac
  pids+=($!)
done

kc -n testbed port-forward svc/mock-k8s 18081:8080 >/dev/null 2>&1 &
kc -n testbed port-forward svc/mock-grafana 18082:8080 >/dev/null 2>&1 &
kc -n testbed port-forward svc/auth-server 18083:8080 >/dev/null 2>&1 &
for port in 18081 18082 18083; do
  for _ in $(seq 30); do curl -sf "localhost:$port/healthz" >/dev/null && break; sleep 1; done
done

(cd "$root/tests" && python3 mint_tokens.py "$TOKEN_CACHE") >"$logs/mint.log" 2>&1 &
mint_pid=$!

rc=0
i=0
for gw in $gateways; do
  wait "${pids[$i]}" || { echo "deploy $gw failed"; cat "$logs/deploy-$gw.log"; rc=1; }
  i=$((i + 1))
done
[ $rc = 0 ] || exit $rc
ports=()
case " $gateways " in
  *" litellm "*)
    kc -n litellm port-forward svc/litellm-restricted 14001:4000 >/dev/null 2>&1 &
    kc -n litellm port-forward svc/litellm-opadown 14002:4000 >/dev/null 2>&1 &
    kc -n litellm port-forward svc/litellm-reload 14003:4000 >/dev/null 2>&1 &
    ports+=(14001 14002 14003)
    ;;
esac
case " $gateways " in
  *" agentgateway "*)
    kc -n agentgateway port-forward svc/agentgateway-opadown 13001:3000 >/dev/null 2>&1 &
    kc -n agentgateway port-forward svc/agentgateway-restricted 13002:3000 >/dev/null 2>&1 &
    kc -n agentgateway port-forward svc/agentgateway-reload 13003:3000 >/dev/null 2>&1 &
    ports+=(13001 13002 13003)
    ;;
esac
for port in "${ports[@]}"; do
  for _ in $(seq 60); do (exec 3<>/dev/tcp/localhost/$port) 2>/dev/null && break; sleep 0.25; done
done

stage deployed
run_tests() {
  local gw=$1 url murl
  case $gw in
    agentgateway)
      url=http://localhost:13000/mcp; murl=http://localhost:13020/metrics
      export OPADOWN_URL=http://localhost:13001/mcp RESTRICTED_URL=http://localhost:13002/mcp RELOAD_URL=http://localhost:13003/mcp ;;
    litellm)
      url=${LITELLM_URL:-http://localhost:14000/mcp}; murl=${LITELLM_METRICS_URL:-http://localhost:14020/metrics}
      export RESTRICTED_URL=http://localhost:14001/mcp OPADOWN_URL=http://localhost:14002/mcp RELOAD_URL=http://localhost:14003/mcp ;;
  esac
  export GATEWAY=$gw GATEWAY_URL=$url METRICS_URL=$murl
  (cd "$root/tests" && python3 -m unittest --durations 4 -v test_gateway.Disruptive >"$logs/disruptive-$gw.log" 2>&1) &
  local dpid=$!
  (cd "$root/tests" && python3 -m unittest --durations 4 -v test_gateway.Checks) || local crc=$?
  wait $dpid || local drc=$?
  cat "$logs/disruptive-$gw.log"
  return $(( ${crc:-0} + ${drc:-0} ))
}

wait "$mint_pid" || { cat "$logs/mint.log"; exit 1; }
tpids=()
for gw in $gateways; do
  run_tests "$gw" >"$logs/test-$gw.log" 2>&1 &
  tpids+=($!)
done
i=0
for gw in $gateways; do
  wait "${tpids[$i]}" || rc=1
  echo "=== $gw"
  cat "$logs/test-$gw.log"
  i=$((i + 1))
done
wait "$opa_pid" || { echo "=== opa test"; cat "$logs/opa.log"; rc=1; }
stage done
exit $rc
