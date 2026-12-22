#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_DIR="$(cd "${SCRIPT_DIR}/../agent" && pwd)"

if [[ ! -f "${AGENT_DIR}/.env" ]]; then
  cp "${AGENT_DIR}/.env.example" "${AGENT_DIR}/.env"
  echo "[obshub-agent] Created ${AGENT_DIR}/.env from .env.example — please edit OBSHUB_SERVER_URL / OBSHUB_VM_URL / OBSHUB_COLLECTOR_TOKEN and re-run."
  exit 1
fi

set -a
# shellcheck disable=SC1091
source "${AGENT_DIR}/.env"
set +a

if [[ -z "${OBSHUB_COLLECTOR_TOKEN:-}" || "${OBSHUB_COLLECTOR_TOKEN}" == "replace-with-collector-token" ]]; then
  echo "[obshub-agent] ERROR: Please set a valid OBSHUB_COLLECTOR_TOKEN in ${AGENT_DIR}/.env"
  exit 1
fi

cat > "${AGENT_DIR}/categraf.toml" <<EOF
[global]
hostname = "${OBSHUB_NODE_HOST:-app-node-01}"
omit_hostname = false
interval = 15

[writer_opt]
batch = 2000
chan_size = 10000

[[writers]]
url = "${OBSHUB_VM_URL:-http://127.0.0.1:8428}/api/v1/write"
ignore_hostname = false

[heartbeat]
enable = true
url = "${OBSHUB_SERVER_URL:-http://127.0.0.1:18090}/v1/n9e/heartbeat"
interval = 10
EOF

if [[ ! -f "${AGENT_DIR}/vector.toml" ]]; then
  cat > "${AGENT_DIR}/vector.toml" <<'EOF'
# Managed by ObsHub Agent Sync
data_dir = "/var/lib/vector"

[api]
enabled = true
address = "127.0.0.1:8686"
EOF
fi

cd "${AGENT_DIR}"
docker compose -f docker-compose.agent.yaml up -d
echo "[obshub-agent] Started categraf + vector + sync for host=${OBSHUB_NODE_HOST:-app-node-01}"
