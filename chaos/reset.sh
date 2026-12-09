#!/usr/bin/env bash
# Back to healthy: apply the original manifests again (api 1.4.2 with REDIS_URL, redis at 1).
# The api rollout history keeps the fault revisions; the reset is one more revision.
set -euo pipefail
source "$(dirname "$0")/common.sh"
kadmin apply -f kind/app.yaml
for d in redis api loadgen; do kadmin -n "$NS" rollout status "deployment/$d" --timeout=180s; done
