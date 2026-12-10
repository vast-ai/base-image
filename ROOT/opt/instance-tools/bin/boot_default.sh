#!/bin/bash

umask 002
main() {
    local propagate_user_keys=true
    local export_env=true
    local generate_tls_cert=true
    local activate_python_environment=true
    local sync_environment=false
    local sync_home_to_workspace=false
    local update_portal=true
    local update_vast_cli=true
    local boot_profile=full

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --profile)
                boot_profile="${2:-full}"
                shift; [[ $# -gt 0 ]] && shift
                ;;
            --no-user-keys)
                propagate_user_keys=false
                shift
                ;;
            --no-export-env)
                export_env=false
                shift
                ;;
            --no-cert-gen)
                generate_tls_cert=false
                shift
                ;;
            --no-update-portal)
                update_portal=false
                shift
                ;;
            --no-update-vast)
                update_vast_cli=false
                shift
                ;;
            --no-activate-pyenv)
                activate_python_environment=false
                shift
                ;;
            --no-forward-compat)
                export DISABLE_FORWARD_COMPAT=true
                shift
                ;;
            --sync-environment)
                sync_environment=true
                shift
                ;;
            --sync-home)
                sync_home_to_workspace=true
                shift
                ;;
            --jupyter-override)
                export JUPYTER_OVERRIDE=true
                shift
                ;;
            --no-force-jupyter)
                export FORCE_JUPYTER=false
                shift
                ;;
            --no-agent-banner)
                export ENABLE_AGENT_BANNER=false
                shift
                ;;
            *)
                echo "Warning: Unknown flag: $1" >&2
                shift
                ;;
        esac
    done

    # The serverless update-flag block lives in /etc/vast_boot.d/25-first-boot.sh, beside
    # the first_boot scripts that read these flags (ADR 0038, superseding ADR 0034: the
    # autoscaler-inference bridge that used to own it is gone). Stages are SOURCED below,
    # so that stage sets these same locals through dynamic scope — the mechanism
    # 46-user-propagate-ssh-keys.sh, 10-prep-env.sh and 37-sync-environment.sh already
    # depend on. Changing `.` to execution below silently breaks all four.

    # Test-only switches that load a stage's functions without running it. The boot
    # shell inherits the launch environment, so a template setting one would silently
    # skip that stage; the boot never honours them.
    unset _VAST_PREP_ENV_LIB_ONLY _VAST_THREAD_HOOK_LIB_ONLY

    # Slim profile (ADR 0070): only the stages that declare it, under a lock, with state
    # recorded per stage. The full profile below does none of this: it reads no headers and
    # writes no state, so nothing here can change which stages a template boot runs.
    if [[ "$boot_profile" == "slim" ]]; then
        local state_dir=/run/vast-boot pid1_start
        # Limit for GPU queries on this profile; see _vast_probe in 05-configure-cuda.sh.
        local _vast_probe_limit="${VAST_SLIM_PROBE_LIMIT:-30}"
        pid1_start=$(stat -c %Y /proc/1 2>/dev/null)
        mkdir -p "$state_dir"
        exec 8> "$state_dir/slim.lock"
        if ! flock -n 8; then
            echo "slim boot: another slim boot holds the lock; nothing to do"
            return 0
        fi
        if pgrep -x supervisord > /dev/null 2>&1; then
            echo "slim boot: supervisor is running (a full boot owns this instance); nothing to do"
            return 0
        fi
        _vast_slim_state() { printf 'status=%s\nstage=%s\npid1_start=%s\n' "$1" "$2" "$pid1_start" > "$state_dir/slim.state"; }
        for script in /etc/vast_boot.d/*.sh; do
            [[ -f "$script" ]] && [[ -r "$script" ]] || continue
            head -n 5 "$script" | grep -qE '^# vast-boot-profiles:.*[[:space:]]slim([[:space:]]|$)' || continue
            _vast_slim_state running "$(basename "$script")"
            echo "slim boot: $(basename "$script")"
            . "$script"
        done
        _vast_slim_state done ""
        echo "slim boot: done"
        flock -u 8
        return 0
    fi

    # Source boot scripts
    for script in /etc/vast_boot.d/*.sh; do
        [[ -f "$script" ]] && [[ -r "$script" ]] && . "$script"
    done
}

main "$@"