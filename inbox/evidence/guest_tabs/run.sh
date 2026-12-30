#!/bin/bash
set -eu
test -d "$1/inbox"
test -r "$1/inbox/guest_live.js"
test -r "$1/inbox/guest_suggest.js"
test -r "$1/inbox/guest.js"
test -x /usr/bin/python3
test -r /usr/lib/x86_64-linux-gnu/libjavascriptcoregtk-4.1.so.0
bwrap --version
env -i PATH=/usr/bin:/bin bwrap --unshare-all --ro-bind /usr /usr \
  --symlink usr/lib /lib --symlink usr/lib64 /lib64 --dev /dev --tmpfs /tmp \
  --ro-bind /usr/share/zoneinfo/UTC /etc/localtime \
  --ro-bind "$1/inbox" /src --ro-bind "$(dirname "$0")/tests" /tests /usr/bin/python3 -IB /tests/run.py
