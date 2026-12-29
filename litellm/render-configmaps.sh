#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)

render() {
  local rego
  rego=$(mktemp -d)
  trap 'rm -rf "$rego"' RETURN
  expand -t4 "$here/../opa/authz.rego" > "$rego/authz.rego"
  kubectl create configmap litellm-mcpgw-auth -n "$1" --from-file=custom_auth.py="$here/custom_auth.py" --dry-run=client -o yaml
  echo ---
  kubectl create configmap litellm-mcpgw-opa -n "$1" --from-file=authz.rego="$rego/authz.rego" --from-file=packages.yaml="$here/../opa/packages.yaml" --dry-run=client -o yaml
  echo ---
  kubectl create configmap litellm-mcpgw-opa-bundle -n "$1" --from-file=server.py="$here/opa-bundle/server.py" --dry-run=client -o yaml
}

values_ops() {
  local sum
  sum=$(cat "$here/custom_auth.py" "$here/opa-bundle/server.py" | sha256sum | cut -c1-16)
  cat <<YAML
environmentSecrets:
  - litellm-mcp-credentials
  - litellm-salt
migrationJob:
  enabled: false
serviceAccount:
  create: false
  name: litellm
envVars:
  DISABLE_SCHEMA_UPDATE: "true"
podAnnotations:
  mcpgw/auth-hash: "$sum"
YAML
}

case "${1:-}" in
  --ops)
    render litellm > "$here/ops/manifests/configmaps.yaml"
    values_ops > "$here/ops/values-ops.yaml"
    ;;
  --check)
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    render litellm > "$tmp/configmaps.yaml"
    values_ops > "$tmp/values-ops.yaml"
    diff -q "$tmp/configmaps.yaml" "$here/ops/manifests/configmaps.yaml"
    diff -q "$tmp/values-ops.yaml" "$here/ops/values-ops.yaml"
    ;;
  *)
    render "${1:-litellm}"
    ;;
esac
