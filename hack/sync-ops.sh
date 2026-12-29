#!/usr/bin/env bash
set -euo pipefail
. "$(dirname "$0")/lib.sh"
out=$root/agentgateway/ops/files
cp "$root/opa/authz.rego" "$root/opa/packages.yaml" "$out/"
PROFILE=ops "$root/agentgateway/render.sh" > "$out/config.yaml"
