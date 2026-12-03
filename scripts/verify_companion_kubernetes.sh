#!/usr/bin/env bash
# Extend the disposable kind-joint rehearsal to the two independent companion releases.
set -euo pipefail

table_chart=${1:?Usage: bash scripts/verify_companion_kubernetes.sh TABLE_CHART CONSOLE_CHART}
console_chart=${2:?Supply the Admin Console chart}
profile=deploy/showcase
table_values=(-f "$profile/table-data-api.yaml" --set-string "platform-app.image.tag=${PHASE6_IMAGE_TAG:-local}")
console_values=(-f "$profile/admin-console.yaml" --set-string "image.tag=${PHASE6_IMAGE_TAG:-local}")
kube=(kubectl --context kind-joint --namespace joint-demo)
helm=(helm --kube-context kind-joint --namespace joint-demo)
marker="phase6-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"

check_api() {
    "${kube[@]}" exec -i deployment/admin-console-ui -- python - "$@" --marker "$marker" \
        < scripts/check_companion_recovery.py
}

check_snapshots() {
    local service
    for service in table-data-api admin-console; do
        "${kube[@]}" exec -i "deployment/$service-api" -- python - snapshot \
            --app "$service" --marker "$marker" < scripts/check_companion_recovery.py
    done
}

for chart in "$table_chart" "$console_chart"; do
    "${helm[@]}" dependency build "$chart"
done

"${kube[@]}" create configmap phase6-console-environments --from-file="environments.yaml=$profile/environments.yaml"
"${helm[@]}" install table-data-api "$table_chart" "${table_values[@]}" --wait --timeout 5m
"${helm[@]}" install admin-console "$console_chart" "${console_values[@]}" --wait --timeout 5m

job_id=$(check_api record)
check_api verify --job-id "$job_id"
check_snapshots

# Restart each sync Deployment to exercise publication from its durable demo sink.
for worker in table-data-api-sync-worker admin-console-sync-worker; do
    "${kube[@]}" rollout restart "deployment/$worker"
    "${kube[@]}" rollout status "deployment/$worker" --timeout=120s
done

"${helm[@]}" upgrade table-data-api "$table_chart" "${table_values[@]}" \
    --set-string platform-app.config.LOG_LEVEL=WARNING --wait --timeout 5m
"${helm[@]}" upgrade admin-console "$console_chart" "${console_values[@]}" \
    --set-string config.LOG_LEVEL=WARNING --wait --timeout 5m
check_api verify --job-id "$job_id"

"${helm[@]}" rollback table-data-api 1 --wait --timeout 5m
"${helm[@]}" rollback admin-console 1 --wait --timeout 5m
check_api verify --job-id "$job_id"
check_snapshots
printf 'Companion install, worker restart, upgrade, rollback, audit recovery, and masked export passed.\n'
