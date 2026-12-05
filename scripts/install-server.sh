#!/usr/bin/env bash
# Run on the selected Ubuntu server: sudo bash scripts/install-server.sh
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if [[ "${EUID}" -ne 0 ]]; then
  echo 'Run with sudo: sudo bash scripts/install-server.sh' >&2
  exit 1
fi
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  echo 'Install Docker Engine and its Compose plugin first:' >&2
  echo 'https://docs.docker.com/engine/install/ubuntu/' >&2
  exit 1
fi
if [[ ! -f .env || ! -f data/reader.session || ! -f data/leadjam.sqlite ]]; then
  echo 'Copy .env, data/reader.session and data/leadjam.sqlite from the stopped local bot first.' >&2
  echo 'The database preserves topic IDs and duplicate history. Do not start a second instance.' >&2
  exit 1
fi
mkdir -p data
chown -R 10001:10001 data app/config
chown 10001:10001 .env
chmod 600 .env data/reader.session data/leadjam.sqlite
chmod 700 data

systemctl enable --now docker
docker compose config --quiet
docker compose up -d --build

echo 'Waiting for the container health check...'
for ((attempt=0; attempt<24; attempt++)); do
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' leadjam-bot)"
  if [[ "$health" == 'healthy' ]]; then
    docker compose ps
    echo 'Pando is running on the server. You can disconnect SSH and turn off your PC.'
    echo 'Logs: sudo docker compose logs -f --tail=100'
    exit 0
  fi
  sleep 5
done
docker compose ps
echo 'Not healthy yet. Inspect logs: sudo docker compose logs --tail=100' >&2
exit 1
