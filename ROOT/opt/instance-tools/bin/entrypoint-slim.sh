#!/bin/bash
# Slim boot (ADR 0070): the stages a launch with no on-start needs, and no services.
exec /opt/instance-tools/bin/boot_default.sh --profile slim "$@"
