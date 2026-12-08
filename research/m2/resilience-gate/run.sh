#!/usr/bin/env bash
set -euo pipefail

output=${1:-$(mktemp -d "${TMPDIR:-/tmp}/rr-m2-receipts.XXXXXXXX")}
mkdir -p "$output"
output=$(cd "$output" && pwd)
if [[ -n $(ls -A "$output") ]]; then
    printf 'Use an empty evidence directory.\n' >&2
    exit 2
fi
cd "$(dirname "$0")"

project="rr-m2-$(python3 -c 'from secrets import token_hex; print(token_hex(6))')"
export RR_M2_IMAGE="$project:gate"
dc=(docker compose -p "$project" -f compose.yaml)
if [[ ${RR_M2_WALL_CLOCK:-0} == 1 ]]; then
    dc+=(-f real-evidence/wall-compose.yaml)
fi
selector="label=com.docker.compose.project=$project"
test -z "$(docker ps -aq --filter "$selector")"

cleanup() {
    rc=$?
    trap - EXIT
    if (( rc != 0 )); then
        "${dc[@]}" logs --no-color > "$output/local-diagnostic.log" 2>&1 || true
    fi
    cleaned=true
    "${dc[@]}" down --volumes >&2 || cleaned=false
    if docker image inspect "$RR_M2_IMAGE" >/dev/null 2>&1; then
        docker image rm "$RR_M2_IMAGE" >&2 || cleaned=false
    fi
    containers=$(docker ps -aq --filter "$selector") || cleaned=false
    volumes=$(docker volume ls -q --filter "$selector") || cleaned=false
    networks=$(docker network ls -q --filter "$selector") || cleaned=false
    remains=false
    if [[ -n "$containers$volumes$networks" ]] || docker image inspect "$RR_M2_IMAGE" >/dev/null 2>&1; then
        cleaned=false
        remains=true
    fi
    printf '{"cleaned":%s,"leftovers":%s,"verification_exit":%s}\n' "$cleaned" "$remains" "$rc" > "$output/cleanup.json"
    if [[ $cleaned != true ]]; then exit 1; fi
    exit "$rc"
}
trap cleanup EXIT

driver() {
    "${dc[@]}" exec -T driver python gate.py "$@"
}

started_at() {
    local container
    container=$("${dc[@]}" ps -a -q "$1")
    docker inspect "$container" --format '{{.State.StartedAt}}'
}

stop_service() {
    local container
    container=$("${dc[@]}" ps -a -q "$1")
    "${dc[@]}" stop -t 2 "$1" >&2
    test "$(docker inspect "$container" --format '{{.State.Running}}')" = false
}

ready_for() {
    local attempt
    for attempt in {1..45}; do
        if "$@" >> "$output/readiness.log" 2>&1; then return 0; fi
        sleep 1
    done
    printf 'Service never became ready.\n' >&2
    return 1
}

record_isolation() {
    test "$(docker network inspect "${project}_default" --format '{{.Internal}}')" = true
    local container
    for container in $(docker ps -q --filter "$selector"); do
        case $(docker inspect "$container" --format '{{json .HostConfig.PortBindings}}') in
            null|'{}') ;;
            *) printf 'Gate project published a host port.\n' >&2; exit 1 ;;
        esac
    done
    printf '{"internal_network":true,"published_host_ports":0,"readiness_workflow_completed":true,"readiness_attempts":%s}\n' "$attempt" > "$output/isolation.json"
}

"${dc[@]}" config --quiet
"${dc[@]}" build driver >&2
"${dc[@]}" up -d postgres temporal driver >&2
"${dc[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < ../../m0/data-model/schema.sql >&2
"${dc[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < ../../m1/single-topic-pilot/pilot.sql >&2
"${dc[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < gate.sql >&2
ready_for "${dc[@]}" exec -T driver python -m pilot health
"${dc[@]}" up -d worker >&2
ready=false
for attempt in {1..6}; do
    if "${dc[@]}" exec -T driver python -m pilot ready-check "$attempt" >> "$output/readiness.log" 2>&1; then
        ready=true
        break
    fi
    "${dc[@]}" restart -t 2 worker >&2
    sleep 2
done
test "$ready" = true

driver history
if [[ ${RR_M2_WALL_CLOCK:-0} == 1 ]]; then
    source real-evidence/wall-runner.sh
    exit 0
fi
"${dc[@]}" up -d scheduler notification >&2
ready_for driver notice-health
record_isolation

driver first-window > "$output/first-window.json"
driver interrupt-clock
driver interrupted > "$output/interrupted.json"
before=$(started_at scheduler)
stop_service scheduler
driver outage > "$output/outage.json"
"${dc[@]}" up -d scheduler >&2
test "$(started_at scheduler)" != "$before"
driver recover > "$output/recovery.json"
baseline=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["stable_snapshot_sha256"])' "$output/recovery.json")
for boots in 3 4; do
    before=$(started_at scheduler)
    stop_service scheduler
    "${dc[@]}" up -d scheduler >&2
    test "$(started_at scheduler)" != "$before"
    driver restart-check "$boots" "$baseline" > "$output/restart-$boots.json"
done
printf '{"stopped_during_gap":true,"recovery_process_changed":true,"post_recovery_restarts":2}\n' > "$output/scheduler-process.json"

driver pubmed > "$output/pubmed.json"
driver notice-first > "$output/notification-first.json"
before=$(started_at notification)
stop_service notification
"${dc[@]}" up -d notification >&2
test "$(started_at notification)" != "$before"
ready_for driver notice-health
driver notice-final > "$output/notification-final.json"
printf '{"receiver_restarted_between_attempts":true,"real_notifications":0}\n' > "$output/notification-process.json"
driver guards > "$output/guards.json"
printf 'Evidence saved in %s\n' "$output"
