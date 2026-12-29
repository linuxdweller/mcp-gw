#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
profile=${PROFILE:-kind}
clusters=${CLUSTERS:-"agents-dev agents-prd"}
providers=""
for c in $clusters; do
  providers+="      - issuer: https://k8s.management.linuxdweller.com/${c}/${c}-cluster
        audiences: [mcp-gw]
        jwks: {file: /jwks/${c}.json}
"
done
export JWT_PROVIDERS=${providers%$'\n'}
case $profile in
  kind)
    export K8S_MCP_URL=http://mock-k8s.testbed:8080/mcp
    export GRAFANA_SSE_HOST=mock-grafana.testbed GRAFANA_SSE_PORT=8080 GRAFANA_SSE_PATH=/sse
    export K8S_POLICIES='    policies:
      backendAuth:
        key:
          value: {file: /secrets/k8s-api-key}
          location: {header: {name: x-api-key}}'
    ;;
  ops)
    export K8S_MCP_URL=http://kubernetes-mcp-server.kubernetes-mcp-server.svc:8080/mcp
    export GRAFANA_SSE_HOST=grafana-mcp.telemetry-system.svc GRAFANA_SSE_PORT=8000 GRAFANA_SSE_PATH=/sse
    export K8S_POLICIES=
    ;;
  *) echo "unknown profile $profile" >&2; exit 1 ;;
esac
envsubst '${JWT_PROVIDERS} ${K8S_MCP_URL} ${K8S_POLICIES} ${GRAFANA_SSE_HOST} ${GRAFANA_SSE_PORT} ${GRAFANA_SSE_PATH}' < "$here/config.yaml.tmpl" | sed '/^$/d'
