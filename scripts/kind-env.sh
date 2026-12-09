# Shared settings for the kind scripts (sourced, not run). Override any of them from the env.
KIND_CLUSTER="${KIND_CLUSTER:-incident-agent}"
KUBE_DIR="${KUBE_DIR:-.kube}"
ADMIN_KUBECONFIG="${ADMIN_KUBECONFIG:-$KUBE_DIR/admin.kubeconfig}"
AGENT_KUBECONFIG="${AGENT_KUBECONFIG:-$KUBE_DIR/agent.kubeconfig}"
DEMO_IMAGE="${DEMO_IMAGE:-registry.local/demo-api}"
DEMO_VERSIONS="${DEMO_VERSIONS:-1.4.2 1.4.3 2.0.0}"
REDIS_IMAGE="${REDIS_IMAGE:-redis:7.2-alpine}"
# Must match the image in kind/metrics-server/components.yaml. METRICS_SERVER=0 skips it.
METRICS_IMAGE="${METRICS_IMAGE:-registry.k8s.io/metrics-server/metrics-server:v0.9.1}"
METRICS_SERVER="${METRICS_SERVER:-1}"
NS="${NS:-demo}"

# kubectl as the cluster admin (setup, chaos). The agent never uses this file.
kadmin() { kubectl --kubeconfig "$ADMIN_KUBECONFIG" "$@"; }
# kubectl as the agent ServiceAccount.
kagent() { kubectl --kubeconfig "$AGENT_KUBECONFIG" "$@"; }

need() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null || { echo "missing tool: $tool (see README, kind tier)" >&2; exit 2; }
  done
}
