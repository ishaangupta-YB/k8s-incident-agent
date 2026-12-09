#!/usr/bin/env bash
# make down: delete the kind cluster and the kubeconfigs make up wrote.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/kind-env.sh
need kind
kind delete cluster --name "$KIND_CLUSTER"
rm -f "$ADMIN_KUBECONFIG" "$AGENT_KUBECONFIG"
