#!/bin/bash
# Test: on a launch that supplied an on-start, the slim-boot hook stayed inert (ADR 0070).
# This suite runs from a full boot, so a slim boot belonging to this container start
# means the hook fired on a launch it must leave alone.
source "$(dirname "$0")/../lib.sh"

assert_file_exists /etc/rc.local
grep -q 'vast-slim-boot-hook' /etc/rc.local || test_fail "/etc/rc.local is not the slim-boot hook"

status=$(/opt/instance-tools/bin/vast-boot status 2>&1 | head -n 1)
[[ "$status" == "slim boot: none" ]] || test_fail "a slim boot ran on this container start: ${status}"

# The hook logs one line per start in the launch modes that run it; when it did, it must say inert.
if [[ -s /var/log/vast-boot.log ]]; then
    last=$(tail -n 1 /var/log/vast-boot.log)
    [[ "$last" == *"inert:"* ]] || test_fail "the hook's last decision was not inert: ${last}"
    echo "  hook: ${last#* rc.local: }"
fi
test_pass "slim-boot hook inert on this launch"
