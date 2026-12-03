#!/usr/bin/env bash
# Build the four local applications and rehearse recovery on a disposable node.
set -euo pipefail

cd "$(dirname "$0")/.."
for cli in docker kind helm kubectl python3 git; do
    if ! command -v "$cli" >/dev/null; then
        printf 'Phase 6 requires %s on PATH.\n' "$cli" >&2
        exit 1
    fi
done
if [[ $(docker info --format '{{.OSType}}') != linux ]]; then
    printf 'Phase 6 requires a running Linux Docker engine.\n' >&2
    exit 1
fi
docker buildx version > /dev/null

common=${PLATFORM_COMMON_SOURCE:-../data-platform-common}
portal=${PORTAL_SOURCE:-../dataportal}
table=${TABLE_DATA_API_SOURCE:-../table-data-api}
console=${ADMIN_CONSOLE_SOURCE:-../admin-console}
for source in . "$portal" "$table" "$console"; do
    if [[ ! -f "$source/Dockerfile" ]]; then
        printf 'Missing application Dockerfile in %s.\n' "$source" >&2
        exit 1
    fi
done
if [[ ! -f "$common/charts/platform-app/Chart.yaml" || ! -d "$common/packages/platform-core" ]]; then
    printf 'Missing shared platform checkout in %s.\n' "$common" >&2
    exit 1
fi

clusters=$(kind get clusters)
if grep -Fxq joint <<< "$clusters"; then
    printf 'A kind cluster named joint already exists. Use a Docker engine without that cluster for this rehearsal.\n' >&2
    exit 1
fi

evidence=$(mktemp -d "${TMPDIR:-/tmp}/phase6-evidence.XXXXXX")
work=$(mktemp -d "${TMPDIR:-/tmp}/phase6-work.XXXXXX")
export KUBECONFIG="$work/kubeconfig"
export PHASE6_IMAGE_TAG="phase6-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
images=()
cluster_created=false
cleanup() {
    local code=$?
    if [[ "$cluster_created" == true ]]; then
        if (( code != 0 )); then
            local kube=(kubectl --context kind-joint --namespace joint-demo --request-timeout=10s)
            {
                "${kube[@]}" get pods,pvc,jobs -o wide || true
                "${kube[@]}" get events --sort-by=.lastTimestamp || true
            } > "$evidence/kubernetes-diagnostics.txt" 2>&1
        fi
        kind delete cluster --name joint >> "$evidence/rehearsal.log" 2>&1 || {
            printf 'Cleanup failed for the disposable kind cluster joint.\n' >&2
            code=1
        }
    fi
    for image in "${images[@]}"; do
        docker image rm "$image" >> "$evidence/rehearsal.log" 2>&1 || true
    done
    rm -rf -- "$work"
    printf 'Phase 6 evidence: %s\n' "$evidence"
    exit "$code"
}
trap cleanup EXIT

build() {
    local name=$1 source=$2
    printf '%s %s\n' "$name" "$(git -C "$source" rev-parse HEAD)" >> "$evidence/source-revisions.txt"
    if [[ -n $(git -C "$source" status --porcelain) ]]; then
        printf '%s includes local changes.\n' "$name" >> "$evidence/source-revisions.txt"
    fi
    docker buildx build --load --build-context "platform_common=$common" --tag "$name:$PHASE6_IMAGE_TAG" "$source"
    printf '%s %s\n' "$name:$PHASE6_IMAGE_TAG" "$(docker image inspect --format '{{.Id}}' "$name:$PHASE6_IMAGE_TAG")" >> "$evidence/image-ids.txt"
}

printf 'data-platform-common %s\n' "$(git -C "$common" rev-parse HEAD)" > "$evidence/source-revisions.txt"
if [[ -n $(git -C "$common" status --porcelain) ]]; then
    printf 'data-platform-common includes local changes.\n' >> "$evidence/source-revisions.txt"
fi
for name in joint-demo-dictionary joint-demo-portal table-data-api admin-console; do
    images+=("$name:$PHASE6_IMAGE_TAG")
done
build joint-demo-dictionary . 2>&1 | tee "$evidence/rehearsal.log"
build joint-demo-portal "$portal" 2>&1 | tee -a "$evidence/rehearsal.log"
build table-data-api "$table" 2>&1 | tee -a "$evidence/rehearsal.log"
build admin-console "$console" 2>&1 | tee -a "$evidence/rehearsal.log"

mkdir -p "$work"/{data-platform-common,table-data-api,admin-console}
cp -R "$common/charts" "$work/data-platform-common/"
cp -R "$table/charts" "$work/table-data-api/"
cp -R "$console/charts" "$work/admin-console/"
python3 scripts/package_joint_chart.py --portal-path "$portal" --platform-common-path "$common" --destination "$work"
kind create cluster --name joint --kubeconfig "$KUBECONFIG" --wait 3m
cluster_created=true
kind load docker-image --name joint "${images[@]}"
bash scripts/verify_joint_kubernetes.sh "$work/joint-deployment-0.1.0.tgz" 2>&1 | tee "$evidence/kubernetes-recovery.log"
bash scripts/verify_companion_kubernetes.sh "$work/table-data-api/charts/table-data-api" "$work/admin-console/charts/admin-console" \
    2>&1 | tee "$evidence/companions-recovery.log"
