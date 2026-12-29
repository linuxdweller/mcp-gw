root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export KUBECONFIG=${MCPGW_KUBECONFIG:-$root/.kubeconfig}
kc() { kubectl --context kind-mcp-gw "$@"; }
gitops=${GITOPS_DIR:-$root/../clusters-gitops}
