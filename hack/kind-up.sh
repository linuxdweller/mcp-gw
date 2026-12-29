#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/lib.sh"

if ! kind get clusters | grep -qx mcp-gw; then
  kind create cluster --config "$root/testbed/kind.yaml" --kubeconfig "$KUBECONFIG"
else
  kind export kubeconfig --name mcp-gw --kubeconfig "$KUBECONFIG"
fi

for img in python:3.13-alpine openpolicyagent/opa:1.23.3-envoy cr.agentgateway.dev/agentgateway:v1.8.1; do
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img" >/dev/null
  kind load docker-image --name mcp-gw "$img" >/dev/null
done

kc create ns testbed --dry-run=client -o yaml | kc apply -f - >/dev/null
before=$(kc -n testbed get cm mock-mcp -o jsonpath='{.metadata.resourceVersion}' 2>/dev/null || true)
kc -n testbed create configmap mock-mcp --from-file="$root/testbed/mock/mock_mcp.py" --dry-run=client -o yaml | kc apply -f - >/dev/null
after=$(kc -n testbed get cm mock-mcp -o jsonpath='{.metadata.resourceVersion}')
jbefore=$(kc -n testbed get cm auth-server -o jsonpath='{.items[*].metadata.resourceVersion}' 2>/dev/null || true)
kc -n testbed create configmap auth-server --from-file="$root/testbed/auth-server/server.py" --dry-run=client -o yaml | kc apply -f - >/dev/null
kc apply -f "$root/testbed/manifests/testbed.yaml" >/dev/null
jafter=$(kc -n testbed get cm auth-server -o jsonpath='{.items[*].metadata.resourceVersion}')
if [ -n "$jbefore" ] && [ "$jbefore" != "$jafter" ]; then
  kc -n testbed rollout restart deploy/auth-server >/dev/null
fi
if [ -n "$before" ] && [ "$before" != "$after" ]; then
  kc -n testbed rollout restart deploy/mock-k8s deploy/mock-grafana >/dev/null
fi
kc -n testbed rollout status deploy/mock-k8s deploy/mock-grafana deploy/auth-server --timeout=180s
