#!/usr/bin/env bash
# Write the agent kubeconfig: the kind API server, its CA, and a bound token for the
# incident-agent ServiceAccount (expires after TOKEN_TTL, default 24h; run this again, or
# make up, to renew). The token is never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/kind-env.sh
need kubectl

umask 077
mkdir -p "$KUBE_DIR"
server=$(kadmin config view --minify --raw -o jsonpath='{.clusters[0].cluster.server}')
ca_file=$(mktemp)
trap 'rm -f "$ca_file"' EXIT
kadmin config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' \
  | python3 -c 'import base64, sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.read()))' \
  > "$ca_file"  # python3: base64 flags differ between GNU and macOS
token=$(kadmin -n incident-agent create token incident-agent --duration="${TOKEN_TTL:-24h}")

rm -f "$AGENT_KUBECONFIG"
k() { kubectl --kubeconfig "$AGENT_KUBECONFIG" config "$@" >/dev/null; }
k set-cluster "$KIND_CLUSTER" --server="$server" --certificate-authority="$ca_file" --embed-certs=true
k set-credentials incident-agent --token="$token"
k set-context incident-agent --cluster="$KIND_CLUSTER" --user=incident-agent --namespace="$NS"
k use-context incident-agent
chmod 600 "$AGENT_KUBECONFIG"
echo "wrote $AGENT_KUBECONFIG (ServiceAccount incident-agent/incident-agent, namespace $NS)"
