#!/usr/bin/env bash
# Fault: a release of api 2.0.0 that warms a 256 MB cache under a 128Mi limit. Pods are
# OOMKilled and crash loop (sim fault bad_deploy_oom). One patch, so one new revision.
set -euo pipefail
source "$(dirname "$0")/common.sh"
kadmin -n "$NS" patch deployment api --type=strategic -p "$(cat <<JSON
{"metadata": {"annotations": {"kubernetes.io/change-cause": "image 2.0.0, env ALLOC_MB=256"}},
 "spec": {"template": {"spec": {"containers": [
   {"name": "api", "image": "$DEMO_IMAGE:2.0.0", "env": [{"name": "ALLOC_MB", "value": "256"}]}
 ]}}}}
JSON
)"
post_alert KubePodCrashLooping critical "Pods of deployment demo/api are crash looping after the 2.0.0 rollout"
