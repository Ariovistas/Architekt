#!/bin/sh
# Container entrypoint. Architekt has no user accounts, so it only listens beyond loopback
# inside a container, where compose publishes the port on 127.0.0.1 of the host only.
set -eu
if [ "${ARCHITEKT_SEED:-1}" = "1" ]; then
  architekt seed --data /data >/dev/null
fi
exec architekt serve --data /data --host 0.0.0.0 --port 8750 --i-understand-no-auth "$@"
