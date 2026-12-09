#!/usr/bin/env bash
# make up: create the kind cluster, load the demo images, deploy the demo app and the agent
# RBAC, and write the agent kubeconfig (PHASES P3 task 3). Safe to run again.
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
docker image inspect "$REDIS_IMAGE" >/dev/null 2>&1 || docker pull -q "$REDIS_IMAGE"
# Load through a single-platform archive: with Docker's containerd image store, a pulled
# multi-arch image (redis) fails "kind load docker-image" with "content digest ... not found".
arch=$(docker version -f '{{.Server.Arch}}')
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
load_image() {
  docker save --platform "linux/$arch" -o "$archive" "$1" 2>/dev/null || docker save -o "$archive" "$1"
  kind load image-archive --name "$KIND_CLUSTER" "$archive"
  echo "loaded $1"
}
load_image "$REDIS_IMAGE"
for v in $DEMO_VERSIONS; do load_image "$DEMO_IMAGE:$v"; done

kadmin apply -f kind/app.yaml
kadmin apply -f kind/rbac.yaml
for d in redis api loadgen; do
  kadmin -n "$NS" rollout status "deployment/$d" --timeout=180s
done

scripts/kind-kubeconfig.sh
echo "ready: BACKEND=kind uses $AGENT_KUBECONFIG; admin kubeconfig at $ADMIN_KUBECONFIG"
