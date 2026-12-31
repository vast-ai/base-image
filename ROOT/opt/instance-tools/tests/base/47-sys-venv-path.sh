#!/bin/bash
# Test: the platform's launch script finds /opt/sys-venv's pip on every start, and
# everything started after boot finds the image's own pip and python (L131).
source "$(dirname "$0")/../lib.sh"

[[ -n "${VAST_ENGINE_PYTHON:-}" ]] || test_skip "no VAST_ENGINE_PYTHON: not an external image"
[[ -d /opt/sys-venv ]] || test_fail "/opt/sys-venv is missing"

for cmd in pip python python3; do
    [[ -x "/opt/sys-venv/shim/$cmd" ]] || fail_later "shim" "/opt/sys-venv/shim/$cmd is missing"
    [[ ! -e "/opt/sys-venv/tools/$cmd" ]] || fail_later "tools" "/opt/sys-venv/tools has $cmd"
done
for cmd in jupyter supervisorctl; do
    [[ -x "/opt/sys-venv/tools/$cmd" ]] || fail_later "tools" "/opt/sys-venv/tools/$cmd is missing"
done
/opt/sys-venv/bin/python -c 'import bash_kernel' 2>/dev/null \
    || fail_later "bash_kernel" "not installed in /opt/sys-venv"

env_path=$(PATH=; . /etc/environment 2>/dev/null; echo "$PATH")
[[ -n "$env_path" ]] || fail_later "path" "/etc/environment sets no PATH"
[[ ":$env_path:" == *":/opt/sys-venv/tools:"* ]] || fail_later "path" "/etc/environment PATH lacks /opt/sys-venv/tools"
[[ ":$env_path:" != *":/opt/sys-venv/shim:"* ]] || fail_later "path" "/etc/environment PATH has /opt/sys-venv/shim"
report_failures
test_pass "launch pip is /opt/sys-venv's; PATH after boot uses the image's own"
