#!/bin/bash
# Test: the desktop's VNC server answers on loopback and on no address a port can be mapped to.
# TEST_TIMEOUT=900
source "$(dirname "$0")/../lib.sh"

VNC_WAIT=600

wait_for_supervisor 60 || test_fail "supervisord did not become reachable"
# The desktop is autostart=false; with it stopped there is no VNC server to hold to
# anything. The base QA cell starts it and lists this test as required, so a skip there
# fails the cell.
for _ in $(seq 1 120); do
    [[ $(_service_status desktop) == RUNNING ]] && break
    sleep 1
done
[[ $(_service_status desktop) == RUNNING ]] || test_skip "the desktop program is not running (SUPERVISOR_AUTOSTART=desktop)"

# Services in the image listen on loopback and are reached through Caddy or over SSH.
# x11vnc listens on every interface unless it is told otherwise, so it is launched with
# -localhost (L139), and this test holds it there on a running instance.
#
# Two questions, asked separately. The socket table says what the server bound to. The
# connection attempts say what a peer can reach: a mapped host port is forwarded to the
# container's own non-loopback address, so a connection to that address from in here is
# refused exactly when one from outside would be.

wait_for_port 5900 "$VNC_WAIT" || test_fail "nothing listened on 5900 within ${VNC_WAIT}s; the VNC server did not start, so there is nothing to check"

echo "  bind: $(listener_local_addr 5900 | tr "\n" " ")"
while IFS= read -r addr; do
    [[ -z $addr || $addr == 127.* || $addr == "[::1]"* ]] && continue
    fail_later "vnc-bind" "the VNC server listens on ${addr}; it must be bound to loopback"
done < <(listener_local_addr 5900)

banner=$(timeout 5 bash -c 'exec 3<>/dev/tcp/127.0.0.1/5900 && head -c 4 <&3' 2>/dev/null)
if [[ $banner == "RFB " ]]; then
    echo "  127.0.0.1:5900 answers as a VNC server"
else
    fail_later "vnc-loopback" "127.0.0.1:5900 did not answer with a VNC greeting (got \"${banner}\"); Guacamole and SSH tunnels reach the display here"
fi

checked=0
while IFS= read -r ip; do
    [[ -z $ip ]] && continue
    checked=$((checked + 1))
    if timeout 5 bash -c "exec 3<>/dev/tcp/${ip}/5900" 2>/dev/null; then
        fail_later "vnc-reachable" "${ip}:5900 accepted a connection; the VNC server is meant to answer on loopback only"
    else
        echo "  ${ip}:5900 refuses connections"
    fi
done < <(ip -4 -o addr show scope global 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4}')
(( checked > 0 )) || fail_later "vnc-reachable" "found no non-loopback IPv4 address to connect to, so reachability from outside the container was not tested"

report_failures
test_pass "the VNC server is on loopback only"
