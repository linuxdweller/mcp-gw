#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/lib.sh"
gw=$1; cmd=$2; shift 2

case "$gw" in
  agentgateway) ;;
  litellm) [ -x "$root/litellm/kind/ctl.sh" ] && exec "$root/litellm/kind/ctl.sh" "$cmd" "$@"; echo "no litellm ctl" >&2; exit 1 ;;
  *) echo "unknown gateway $gw" >&2; exit 1 ;;
esac

case "$cmd" in
  reload-packages)
    lbl=policy${VARIANT:+-$VARIANT}
    cm=$(kc -n "$gw" get cm -l mcp-gw/config=$lbl -o jsonpath='{.items[0].metadata.name}')
    kc -n "$gw" create configmap "$cm" --from-file="$root/opa/authz.rego" --from-file=packages.yaml="$1" --dry-run=client -o yaml | kc label --local -f - mcp-gw/config=$lbl -o yaml | kc apply -f - >/dev/null
    ;;
  opa-down)
    kc -n "$gw" set env deploy/"$gw" -c opa OPA_GRPC_ADDR=:9999 >/dev/null
    kc -n "$gw" rollout status deploy/"$gw" --timeout=180s >/dev/null
    ;;
  opa-up)
    kc -n "$gw" set env deploy/"$gw" -c opa OPA_GRPC_ADDR=:9191 >/dev/null
    kc -n "$gw" rollout status deploy/"$gw" --timeout=180s >/dev/null
    ;;
  clusters)
    cm=$(kc -n "$gw" get cm -l mcp-gw/config=gateway -o jsonpath='{.items[0].metadata.name}')
    CLUSTERS="$*" PROFILE=kind "$root/agentgateway/render.sh" > "${TMPDIR:-/tmp}/agw-config-ctl.yaml"
    kc -n "$gw" create configmap "$cm" --from-file=config.yaml="${TMPDIR:-/tmp}/agw-config-ctl.yaml" --dry-run=client -o yaml | kc label --local -f - mcp-gw/config=gateway -o yaml | kc apply -f - >/dev/null
    ;;
  *) echo "unknown command $cmd" >&2; exit 1 ;;
esac
