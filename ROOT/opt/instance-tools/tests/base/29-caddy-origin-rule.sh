#!/bin/bash
# Test: Caddy's origin rule (ADR 0075). On a port that asks for sign-in, a WebSocket or
# a request that is not a read, signed in by the cookie, passes from the port's own
# origin and is refused from any other origin with 403 and X-Vast-Refused: origin.
# Checked on the Instance Portal's port: its log stream is a WebSocket.
source "$(dirname "$0")/../lib.sh"

is_serverless && test_skip "serverless (no caddy)"
[[ -f /etc/Caddyfile ]] || test_skip "no Caddyfile"
[[ ${ENABLE_AUTH:-true} != "false" ]] || test_skip "ENABLE_AUTH=false: no port asks for sign-in"
[[ -n "${OPEN_BUTTON_TOKEN:-}" ]] || test_fail "OPEN_BUTTON_TOKEN is not set"

wait_for_caddy_ports || test_fail "caddy never bound its declared site ports"

port=1111
find_caddy_ports
[[ " ${REPLY[*]} " == *" ${port} "* ]] || test_skip "Caddy does not serve the portal port ${port}"
[[ ",${AUTH_EXCLUDE// /}," != *",${port},"* ]] || test_skip "port ${port} is in AUTH_EXCLUDE"

# CADDY_CORS_ALLOWED_ORIGINS, comma-separated and trimmed as the config writer reads it.
# A '*' turns the rule off for the instance; a listed origin passes like the own one.
allowed=()
IFS=',' read -ra _entries <<< "${CADDY_CORS_ALLOWED_ORIGINS:-}"
for _e in "${_entries[@]}"; do
    _e="${_e#"${_e%%[![:space:]]*}"}"; _e="${_e%"${_e##*[![:space:]]}"}"
    [[ -n "$_e" ]] && allowed+=("$_e")
done
[[ " ${allowed[*]} " != *" * "* ]] || test_skip "CADDY_CORS_ALLOWED_ORIGINS contains '*': the rule is off"

proto=$(caddy_port_proto "$port")
tls_flag=()
[[ "$proto" == "https" ]] && tls_flag=(-k)
base_url="${proto}://127.0.0.1:${port}"
own_origin="${proto}://127.0.0.1:${port}"
# The same address on another port, and not a listed origin.
other_origin=""
for ((p = port + 1; p <= port + 50; p++)); do
    [[ " ${allowed[*]} " == *" ${proto}://127.0.0.1:${p} "* ]] && continue
    other_origin="${proto}://127.0.0.1:${p}"
    break
done
[[ -n "$other_origin" ]] || test_fail "every nearby origin is listed in CADDY_CORS_ALLOWED_ORIGINS"

cookie_name="${VAST_CONTAINERLABEL:-C.unknown}_auth_token"
cookie_val=$(curl -s --max-time "$HTTP_CHECK_MAX_TIME" "${tls_flag[@]}" -D- -o /dev/null \
    "${base_url}/?token=${OPEN_BUTTON_TOKEN}" 2>/dev/null \
    | grep -oP "${cookie_name}=\K[^;]+")
[[ -n "$cookie_val" ]] || test_fail "no sign-in cookie from ${base_url}/?token=<token>"
cookie="${cookie_name}=${cookie_val}"

# Print "<status> <refused>" for one request; <refused> is the X-Vast-Refused value
# or "-". A WebSocket that is accepted stays open until --max-time, which is expected:
# the status line has arrived by then.
probe() {
    local headers status refused
    headers=$(curl -s --max-time 5 "${tls_flag[@]}" -D- -o /dev/null -b "$cookie" "$@" 2>/dev/null)
    status=$(awk 'NR==1 {print $2}' <<< "${headers//$'\r'/}")
    refused=$(grep -i '^x-vast-refused:' <<< "${headers//$'\r'/}" | awk '{print $2}')
    echo "${status:-000} ${refused:--}"
}

ws_headers=(--http1.1 -H "Connection: Upgrade" -H "Upgrade: websocket"
            -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==")

expect_passes() {
    local label="$1" got
    shift
    got=$(probe "$@")
    if [[ ${got%% *} == 403 || ${got%% *} == 5?? || ${got##* } != "-" || ${got%% *} == 000 ]]; then
        fail_later "$label" "expected to pass the origin rule, got ${got}"
    else
        echo "  ${label} → ${got%% *} ok"
    fi
}

expect_refused() {
    local label="$1" got
    shift
    got=$(probe "$@")
    if [[ "$got" == "403 origin" ]]; then
        echo "  ${label} → 403 refused ok"
    else
        fail_later "$label" "expected 403 with X-Vast-Refused: origin, got ${got}"
    fi
}

expect_passes  "WebSocket /ws-logs from own origin" "${ws_headers[@]}" -H "Origin: ${own_origin}" "${base_url}/ws-logs"
expect_refused "WebSocket /ws-logs from another port" "${ws_headers[@]}" -H "Origin: ${other_origin}" "${base_url}/ws-logs"
expect_passes  "POST from own origin" -X POST -H "Origin: ${own_origin}" "${base_url}/origin-rule-check"
expect_refused "POST from another port" -X POST -H "Origin: ${other_origin}" "${base_url}/origin-rule-check"

report_failures
test_pass "origin rule holds on port ${port}"
