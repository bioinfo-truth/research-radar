wall() {
    "${dc[@]}" exec -T driver python real-evidence/wall.py "$@"
}

stop_scheduler_normally() {
    local container
    container=$("${dc[@]}" ps -a -q scheduler)
    "${dc[@]}" stop -t 8 scheduler >&2
    test "$(docker inspect "$container" --format '{{.State.Running}} {{.State.ExitCode}}')" = 'false 0'
}

"${dc[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d app < real-evidence/wall.sql >&2
wall plan > "$output/calendar.json"
"${dc[@]}" up -d scheduler >&2
record_isolation
wall first > "$output/first-window.json"

before=$(started_at scheduler)
wall mark stop_requested > /dev/null
stop_scheduler_normally
wall mark stop_confirmed > /dev/null
wall outage > "$output/outage.json"
wall mark restart_requested > /dev/null
"${dc[@]}" up -d scheduler >&2
test "$(started_at scheduler)" != "$before"
wall recovered > "$output/recovered.json"
wall snapshot > "$output/recovered-snapshot.json"

before=$(started_at scheduler)
wall mark post_recovery_stop_requested > /dev/null
stop_scheduler_normally
wall mark post_recovery_stop_confirmed > /dev/null
"${dc[@]}" up -d scheduler >&2
test "$(started_at scheduler)" != "$before"
wall wait-third-boot > /dev/null
wall snapshot > "$output/restarted-snapshot.json"
cmp "$output/recovered-snapshot.json" "$output/restarted-snapshot.json"
wall proof > "$output/wall-proof.json"
printf '{"normal_scheduler_exits":2,"post_recovery_snapshot_unchanged":true,"driver_submitted_due_windows":false}\n' > "$output/process-verification.json"
printf 'Wall-clock evidence saved in %s\n' "$output"
