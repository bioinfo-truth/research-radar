#!/usr/bin/env bash
set -euo pipefail

runtime=$(realpath -- "$1")
output=$(realpath -- "$2")
shift 2
test -d "$runtime" && test -d "$output"
test "$runtime" != "$output"
entry=$(cd "$(dirname "$0")" && pwd)
host_network=$(stat -Lc %i /proc/self/ns/net)
exec bwrap --unshare-user --unshare-net --unshare-pid --unshare-ipc --unshare-uts --hostname rr-m2-native \
    --die-with-parent --new-session \
    --cap-drop ALL --ro-bind / / --dev /dev --proc /proc --tmpfs /run --tmpfs /tmp \
    --ro-bind "$runtime" "$runtime" --bind "$output" "$output" \
    --clearenv --setenv PATH /usr/bin:/bin --setenv HOME "$output" --setenv TMPDIR "$output" \
    --setenv PYTHONDONTWRITEBYTECODE 1 --setenv LC_ALL C.UTF-8 \
    -- "$runtime/venv/bin/python" "$entry/native.py" \
    --host-network "$host_network" --runtime "$runtime" --output "$output" "$@"
