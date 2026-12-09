#!/usr/bin/env bash
# Fault: redis scaled to zero. api stays Running but fails readiness, so it has 0 of 3
# replicas available (sim fault redis_zero). The fix is on redis, not on the alerting api.
set -euo pipefail
source "$(dirname "$0")/common.sh"
kadmin -n "$NS" scale deployment/redis --replicas=0
post_alert KubeDeploymentReplicasMismatch critical "Deployment demo/api has 0 of 3 replicas available"
