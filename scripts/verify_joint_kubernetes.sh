#!/usr/bin/env bash
# Exercise recovery using only the disposable kind-joint showcase cluster.
set -euo pipefail

bundle=${1:?Usage: bash scripts/verify_joint_kubernetes.sh BUNDLE}
showcase=charts/joint-deployment/values-showcase.yaml
kube=(kubectl --context kind-joint --namespace joint-demo)
helm=(helm --kube-context kind-joint --namespace joint-demo)
marker="phase6-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
release_label=app.kubernetes.io/instance=joint
api_label="$release_label,app.kubernetes.io/component=api"
dictionary_api="$api_label,app.kubernetes.io/name=data-dictionary"
portal_api="$api_label,app.kubernetes.io/name=platform-app"
workers="$release_label,app.kubernetes.io/component=sync-worker"

check_release() {
    "${kube[@]}" exec deployment/dd-api -- python scripts/check_joint_demo.py \
        --portal http://dd-portal-api:8000 --dictionary-api http://dd-api:8080 "$@"
}

check_replicas() {
    local app=$1 selector=$2 port=$3 addresses ip count=0
    "${kube[@]}" wait --for=condition=Ready pod -l "$selector" --timeout=90s
    addresses=$("${kube[@]}" get pods -l "$selector" -o 'jsonpath={range .items[*]}{.status.podIP}{"\n"}{end}')
    while IFS= read -r ip; do
        if [[ -n "$ip" ]]; then
            count=$((count + 1))
            "${kube[@]}" exec deployment/dd-api -- python scripts/check_joint_recovery.py api "$app" \
                --url "http://$ip:$port" --marker "$marker"
        fi
    done <<< "$addresses"
    if [[ "$count" -ne 2 ]]; then
        printf 'Expected two %s API pods, found %s\n' "$app" "$count" >&2
        return 1
    fi
}

check_snapshots() {
    "${kube[@]}" exec -i deployment/dd-portal-api -- python - snapshot portal \
        --marker "$marker" "$@" < scripts/check_joint_recovery.py
    "${kube[@]}" exec -i deployment/dd-api -- python - snapshot dictionary \
        --marker "$marker" "$@" < scripts/check_joint_recovery.py
}

release_values=(
    -f "$showcase"
    --set-string "data-dictionary.image.tag=${PHASE6_IMAGE_TAG:-local}"
    --set-string "data-portal.platform-app.image.tag=${PHASE6_IMAGE_TAG:-local}"
    --set data-dictionary.api.replicas=2
    --set data-portal.platform-app.replicas=2
)
"${helm[@]}" install joint "$bundle" --create-namespace "${release_values[@]}" \
    --wait --wait-for-jobs --timeout 10m

# The API replicas must serve these writes before the sync workers can publish them.
"${kube[@]}" scale deployment/dd-portal-sync-worker deployment/dd-sync-worker --replicas=0
deadline=$((SECONDS + 90))
worker_pods=$("${kube[@]}" get pods -l "$workers" -o name)
while [[ -n "$worker_pods" ]]; do
    if (( SECONDS >= deadline )); then
        printf 'The sync worker pods did not stop.\n' >&2
        exit 1
    fi
    sleep 2
    worker_pods=$("${kube[@]}" get pods -l "$workers" -o name)
done
check_release --pin-test-table
"${kube[@]}" exec deployment/dd-api -- python scripts/check_joint_recovery.py record-audit dictionary \
    --url http://127.0.0.1:8080 --marker "$marker"
check_replicas portal "$portal_api" 8000
check_replicas dictionary "$dictionary_api" 8080
check_snapshots --absent

# Restart the disposable Redis pod with its AOF volume and the workers still paused.
"${kube[@]}" rollout restart deployment/dd-redis
"${kube[@]}" rollout status deployment/dd-redis --timeout=120s
check_replicas portal "$portal_api" 8000
check_replicas dictionary "$dictionary_api" 8080

"${kube[@]}" scale deployment/dd-portal-sync-worker deployment/dd-sync-worker --replicas=1
"${kube[@]}" rollout status deployment/dd-portal-sync-worker --timeout=120s
"${kube[@]}" rollout status deployment/dd-sync-worker --timeout=120s
check_snapshots
"${kube[@]}" exec deployment/dd-app -- python -m scripts.check_demo_handoff --portal http://dd-portal-api:8000

"${helm[@]}" upgrade joint "$bundle" "${release_values[@]}" \
    --set-string data-dictionary.config.LOG_LEVEL=WARNING \
    --set-string data-portal.platform-app.config.LOG_LEVEL=WARNING \
    --wait --wait-for-jobs --timeout 10m
check_release --expect-test-pin
check_replicas dictionary "$dictionary_api" 8080

"${helm[@]}" rollback joint 1 --wait --wait-for-jobs --timeout 10m
check_release --expect-test-pin
check_replicas portal "$portal_api" 8000
check_replicas dictionary "$dictionary_api" 8080
check_snapshots
printf 'Install, replica consistency, Redis restart, snapshot persistence, upgrade and rollback passed.\n'
