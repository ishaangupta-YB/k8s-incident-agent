#!/usr/bin/env bash
# make verify-rbac (PHASES P3 task 6): check what the agent ServiceAccount may do, from its
# own kubeconfig, against kind/rbac.yaml. Then a real pod metrics read (ADR-022) and one real
# "kubectl rollout undo" as the agent on a throwaway deployment, so the demo app's history
# stays clean. Exits 1 on any mismatch.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/kind-env.sh
need kubectl
[[ -f "$AGENT_KUBECONFIG" ]] || { echo "no $AGENT_KUBECONFIG: run make up first" >&2; exit 2; }

fail=0
check() {  # expect verb resource [extra can-i args...]
  local expect="$1"; shift
  local got
  got=$(kagent auth can-i "$@" 2>/dev/null || true)
  [[ -z "$got" ]] && got=no
  if [[ "$got" == "$expect" ]]; then
    printf '  ok    %-3s  %s\n' "$got" "$*"
  else
    printf '  FAIL  %-3s  %s (want %s)\n' "$got" "$*" "$expect"; fail=1
  fi
}

echo "allowed (namespace $NS):"
for verb in get list watch; do
  check yes "$verb" pods -n "$NS"
  check yes "$verb" events -n "$NS"
  check yes "$verb" deployments.apps -n "$NS"
  check yes "$verb" replicasets.apps -n "$NS"
done
check yes get pods --subresource=log -n "$NS"
check yes patch deployments.apps -n "$NS"
check yes get pods.metrics.k8s.io -n "$NS"
check yes list pods.metrics.k8s.io -n "$NS"

echo "denied:"
for verb in create update delete deletecollection; do check no "$verb" deployments.apps -n "$NS"; done
for verb in create delete patch update; do check no "$verb" pods -n "$NS"; done
check no patch replicasets.apps -n "$NS"
check no delete replicasets.apps -n "$NS"
check no get deployments.apps --subresource=scale -n "$NS"
check no patch deployments.apps --subresource=scale -n "$NS"
check no update deployments.apps --subresource=scale -n "$NS"
check no create pods --subresource=exec -n "$NS"
check no create pods --subresource=portforward -n "$NS"
check no create pods --subresource=eviction -n "$NS"
check no get secrets -n "$NS"
check no list secrets -n "$NS"
check no get configmaps -n "$NS"
check no create serviceaccounts --subresource=token -n incident-agent
check no list pods -n kube-system
check no patch deployments.apps -n kube-system
check no list pods -n incident-agent
check no get nodes
check no list nodes.metrics.k8s.io
check no list pods.metrics.k8s.io -n kube-system
check no list namespaces
check no create roles.rbac.authorization.k8s.io -n "$NS"
check no create rolebindings.rbac.authorization.k8s.io -n "$NS"
check no impersonate users
check no '*' '*' -n "$NS"

echo "real pod metrics read as the agent (what get_metrics memory_usage_mb sends):"
metrics_path="/apis/metrics.k8s.io/v1beta1/namespaces/$NS/pods?labelSelector=app%3Dapi"
if ! kadmin get apiservice v1beta1.metrics.k8s.io >/dev/null 2>&1; then
  echo "  skip  metrics-server is not installed (METRICS_SERVER=0)"
elif out=$(kagent get --raw "$metrics_path" 2>&1) && [[ "$out" == *'"PodMetricsList"'* ]]; then
  echo "  ok    $metrics_path"
else
  echo "  FAIL  $metrics_path: ${out:0:200}"; fail=1
fi

echo "real rollout undo as the agent (throwaway deployment rbac-check):"
cleanup() { kadmin -n "$NS" delete deployment rbac-check --ignore-not-found --wait=false >/dev/null; }
trap cleanup EXIT
cleanup
kadmin -n "$NS" create deployment rbac-check --image="$REDIS_IMAGE" >/dev/null
kadmin -n "$NS" rollout status deployment/rbac-check --timeout=120s >/dev/null
kadmin -n "$NS" set env deployment/rbac-check RBAC_CHECK=throwaway >/dev/null
kadmin -n "$NS" rollout status deployment/rbac-check --timeout=120s >/dev/null
kagent -n "$NS" rollout undo deployment/rbac-check
kagent -n "$NS" rollout status deployment/rbac-check --timeout=120s >/dev/null
env_after=$(kagent -n "$NS" get deployment rbac-check -o jsonpath='{.spec.template.spec.containers[0].env}')
rev=$(kagent -n "$NS" get deployment rbac-check -o jsonpath='{.metadata.annotations.deployment\.kubernetes\.io/revision}')
if [[ -z "$env_after" && "$rev" == 3 ]]; then
  echo "  ok    rolled back: revision 3 has the template of revision 1"
else
  echo "  FAIL  after undo: revision=$rev env=$env_after"; fail=1
fi
if kagent -n "$NS" delete deployment rbac-check >/dev/null 2>&1; then
  echo "  FAIL  the agent could delete a deployment"; fail=1
else
  echo "  ok    the agent cannot delete it (admin cleans up)"
fi

if ((fail)); then echo "RBAC check FAILED"; exit 1; fi
echo "RBAC check passed"
