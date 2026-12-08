#!/usr/bin/env bash
set -euo pipefail

output_dir=${1:-$(mktemp -d "${TMPDIR:-/tmp}/rr-m0-receipts.XXXXXXXX")}
mkdir -p "$output_dir"
output_dir=$(cd "$output_dir" && pwd)
if [[ -e "$output_dir/temporal.jsonl" || -e "$output_dir/prefect.jsonl" ]]; then
    printf 'Select a new output directory to preserve previous receipts.\n' >&2
    exit 2
fi
cd "$(dirname "$0")"

export RR_BENCH_PROJECT="rr-m0-bench-$(python3 -c 'from secrets import token_hex; print(token_hex(6))')"
export RR_BENCH_SDK_IMAGE="$RR_BENCH_PROJECT:sdk"
compose=(docker compose -p "$RR_BENCH_PROJECT" -f compose.yaml -f bench.yaml)

if [[ -n $(docker ps -aq --filter "label=com.docker.compose.project=$RR_BENCH_PROJECT") ]]; then
    printf 'The generated Compose project is already in use.\n' >&2
    exit 2
fi

cleanup() {
    "${compose[@]}" down --volumes >&2
    if docker image inspect "$RR_BENCH_SDK_IMAGE" >/dev/null 2>&1; then
        docker image rm "$RR_BENCH_SDK_IMAGE" >&2
    fi
}
trap cleanup EXIT

"${compose[@]}" config --quiet
"${compose[@]}" build prefect >&2
status=0
for engine in temporal prefect; do
    if ! python3 bench.py "$engine" | tee "$output_dir/$engine.jsonl"; then
        status=1
    fi
    if ! "${compose[@]}" stop "$engine-worker" "$engine" >&2; then
        status=1
    fi
done
printf 'Receipts saved in %s\n' "$output_dir"
exit "$status"
