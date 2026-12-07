#!/bin/bash
# Render or explicitly submit a Kubernetes build without touching local Docker.
exec python3 "${MYDOCK_ROOT}/scripts/kube-build.py" "$@"
