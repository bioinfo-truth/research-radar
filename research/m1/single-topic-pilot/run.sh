#!/usr/bin/env bash
set -euo pipefail

output=${1:-$(mktemp -d "${TMPDIR:-/tmp}/rr-m1-receipts.XXXXXXXX")}
mkdir -p "$output"
output=$(cd "$output" && pwd)
if [[ -n $(ls -A "$output") ]]; then
    printf 'Use an empty evidence directory.\n' >&2
    exit 2
fi
cd "$(dirname "$0")"

project="rr-m1-$(python3 -c 'from secrets import token_hex; print(token_hex(6))')"
export RR_M1_IMAGE="$project:pilot"
compose=(docker compose -p "$project" -f compose.yaml)
selector="label=com.docker.compose.project=$project"

if [[ -n $(docker ps -aq --filter "$selector") ]]; then
    printf 'The generated Compose project is already in use.\n' >&2
    exit 2
fi

cleanup() {
    rc=$?
    trap - EXIT
    if (( rc != 0 )); then
        "${compose[@]}" logs --no-color > "$output/local-diagnostic.log" 2>&1 || true
    fi
    cleaned=true
    "${compose[@]}" down --volumes >&2 || cleaned=false
    if docker image inspect "$RR_M1_IMAGE" >/dev/null 2>&1; then
        docker image rm "$RR_M1_IMAGE" >&2 || cleaned=false
    fi
    containers=$(docker ps -aq --filter "$selector") || cleaned=false
    networks=$(docker network ls -q --filter "$selector") || cleaned=false
    volumes=$(docker volume ls -q --filter "$selector") || cleaned=false
    leftovers=false
    if [[ -n "$containers$networks$volumes" ]] || docker image inspect "$RR_M1_IMAGE" >/dev/null 2>&1; then
        leftovers=true
        cleaned=false
    fi
    printf '{"cleaned":%s,"leftovers":%s,"verification_exit":%s}\n' "$cleaned" "$leftovers" "$rc" > "$output/cleanup.json"
    if [[ $cleaned != true ]]; then
        exit 1
    fi
    exit "$rc"
}
trap cleanup EXIT

"${compose[@]}" config --quiet
"${compose[@]}" build driver >&2
"${compose[@]}" up -d postgres temporal driver >&2
"${compose[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < ../../m0/data-model/schema.sql >&2
"${compose[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < pilot.sql >&2

ready=false
for attempt in {1..55}; do
    if "${compose[@]}" exec -T driver python pilot.py health > /dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 1
done
if [[ $ready != true ]]; then
    printf 'Temporal default namespace did not become ready.\n' >&2
    exit 1
fi

"${compose[@]}" up -d worker >&2
ready=false
for attempt in {1..6}; do
    if "${compose[@]}" exec -T driver python pilot.py ready-check "$attempt" >> "$output/readiness.log" 2>&1; then
        ready=true
        break
    fi
    "${compose[@]}" restart -t 2 worker >&2
    sleep 2
done
if [[ $ready != true ]]; then
    printf 'The pilot worker did not complete a readiness workflow.\n' >&2
    exit 1
fi
network=$(docker network inspect "${project}_default" --format '{{.Internal}}')
test "$network" = true
for container in $(docker ps -q --filter "$selector"); do
    case $(docker inspect "$container" --format '{{json .HostConfig.PortBindings}}') in
        null|'{}') ;;
        *) printf 'Pilot container has a published host port.\n' >&2; exit 1 ;;
    esac
done
printf '{"internal_network":true,"published_host_ports":0,"readiness_workflow_completed":true,"readiness_attempts":%s}\n' "$attempt" > "$output/isolation.json"

if ! "${compose[@]}" exec -T driver python pilot.py verify > "$output/result.json" 2> "$output/verification.stderr"; then
    cat "$output/verification.stderr" >&2
    exit 1
fi
printf 'Evidence saved in %s\n' "$output"
