# Load PTY wrapper for progress bar support
. "$(dirname "${BASH_SOURCE[0]}")/pty.sh"
logpath=$1
logfile="${logpath:-/var/log/portal/${PROC_NAME}.log}"
[[ -f "$logfile" ]] && mv "${logfile}" "${logfile}.old"
# Rotate the clean log alongside the portal log (log-tee auto-derives
# /var/log/<name>.log from /var/log/portal/<name>.log)
if [[ -z "$logpath" ]]; then
    cleanlog="/var/log/${PROC_NAME}.log"
    [[ -f "$cleanlog" ]] && mv "${cleanlog}" "${cleanlog}.old"
fi
# A script that sets keep_console=1 before sourcing this file gets the container's own
# stdout (the console) kept aside as VAST_CONSOLE_FD, before it goes through log-tee: a
# line written there reaches the console only and is in no log file (ADR 0074). It is
# not exported, and the script hands it to one command and then closes it, so no
# service holds a channel past the redactors.
if [[ ${keep_console:-} == 1 ]]; then
    exec {VAST_CONSOLE_FD}>&1
fi
if command -v log-tee &>/dev/null; then
    tee_cmd=(log-tee "${logfile}")
else
    tee_cmd=(tee -a "${logfile}")
fi
if [[ -n ${VAST_CONSOLE_FD:-} ]]; then
    exec > >(exec "${tee_cmd[@]}" {VAST_CONSOLE_FD}>&-)  # the tee needs no console channel
else
    exec > >(exec "${tee_cmd[@]}")
fi
exec 2>&1