#!/usr/bin/env bash
# make up: create the kind cluster, load the images, deploy the demo app, metrics-server and
# the agent RBAC, and write the agent kubeconfig (PHASES P3 task 3, ADR-022). Safe to run
# again. METRICS_SERVER=0 skips metrics-server (memory_usage_mb then reports "not available").
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/kind-env.sh
need docker kind kubectl

mkdir -p "$KUBE_DIR" && chmod 700 "$KUBE_DIR"
if kind get clusters 2>/dev/null | grep -qx "$KIND_CLUSTER"; then
  echo "cluster $KIND_CLUSTER exists"
  kind export kubeconfig --name "$KIND_CLUSTER" --kubeconfig "$ADMIN_KUBECONFIG" >/dev/null
else
  kind create cluster --config kind/cluster.yaml --name "$KIND_CLUSTER" \
    --kubeconfig "$ADMIN_KUBECONFIG" --wait 120s
fi
chmod 600 "$ADMIN_KUBECONFIG"

for v in $DEMO_VERSIONS; do
  docker build -q -t "$DEMO_IMAGE:$v" --build-arg "APP_VERSION=$v" kind/demo-app >/dev/null
  echo "built $DEMO_IMAGE:$v"
done
pulled=("$REDIS_IMAGE")
[[ "$METRICS_SERVER" == 0 ]] || pulled+=("$METRICS_IMAGE")
for img in "${pulled[@]}"; do
  docker image inspect "$img" >/dev/null 2>&1 || docker pull -q "$img"
done
# Load through a single-platform archive: with Docker's containerd image store, a pulled
# multi-arch image (redis, metrics-server) fails "kind load docker-image" with "content digest
# ... not found".
arch=$(docker version -f '{{.Server.Arch}}')
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
load_image() {
  docker save --platform "linux/$arch" -o "$archive" "$1" 2>/dev/null || docker save -o "$archive" "$1"
  kind load image-archive --name "$KIND_CLUSTER" "$archive"
  echo "loaded $1"
}
for img in "${pulled[@]}"; do load_image "$img"; done
for v in $DEMO_VERSIONS; do load_image "$DEMO_IMAGE:$v"; done

kadmin apply -f kind/app.yaml
kadmin apply -f kind/rbac.yaml
for d in redis api loadgen; do
  kadmin -n "$NS" rollout status "deployment/$d" --timeout=180s
done
if [[ "$METRICS_SERVER" != 0 ]]; then
  # Two stages. Register the APIService only once its Service routes to a ready pod: the API
  # server opens one long-lived connection to the Service IP as soon as the APIService
  # exists, and if kube-proxy has not programmed that IP yet the connection leaves the node
  # and stays broken (FailedDiscoveryCheck) until the API server restarts. ADR-022.
  kadmin apply -k kind/metrics-server -l 'incident-agent.dev/apply-stage!=register'
  kadmin -n kube-system rollout status deployment/metrics-server --timeout=180s
  kadmin -n kube-system wait endpointslice -l kubernetes.io/service-name=metrics-server \
    --for=jsonpath='{.endpoints[0].conditions.ready}'=true --timeout=60s
  sleep 5 # kube-proxy applies new endpoints within about a second
  kadmin apply -k kind/metrics-server
  kadmin wait --for=condition=Available apiservice/v1beta1.metrics.k8s.io --timeout=120s
fi

scripts/kind-kubeconfig.sh
echo "ready: BACKEND=kind uses $AGENT_KUBECONFIG; admin kubeconfig at $ADMIN_KUBECONFIG"
