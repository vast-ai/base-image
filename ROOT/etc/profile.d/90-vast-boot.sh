# Tell an interactive login when this instance ran the slim setup (ADR 0070).
# Prints nothing on a template launch. Never fails a login.
case "$-" in
    *i*) [ -x /usr/local/bin/vast-boot ] && /usr/local/bin/vast-boot login-notice 2>/dev/null || true ;;
esac
