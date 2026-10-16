#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="alcaraz-attack-pipeline.service"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SERVICE_USER="${SUDO_USER:-}"
SERVICE_GROUP=""
SERVICE_HOME=""

# This installer never enables or starts the unit. Enabling alone would start
# it on the next reboot, and the cloud copy must not run until the operator has
# confirmed the laptop is stopped and this VM is the recorded publisher.
if [[ $# -ne 0 ]]; then
  printf 'Usage: sudo %s\n' "$0" >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  printf 'Run with sudo: sudo %s\n' "$0" >&2
  exit 2
fi
cd "$PROJECT_ROOT"
if [[ -z "$SERVICE_USER" || "$SERVICE_USER" == "root" ]]; then
  printf 'Run with sudo from the non-root account that will own the service.\n' >&2
  exit 2
fi
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
if [[ ! -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  printf 'Run bootstrap.sh before installing the service.\n' >&2
  exit 2
fi
if [[ ! -f "$PROJECT_ROOT/.env" || -L "$PROJECT_ROOT/.env" ]]; then
  printf '.env must be a regular file restored from the encrypted backup.\n' >&2
  exit 2
fi
if [[ "$(stat -c '%U' "$PROJECT_ROOT/.env")" != "$SERVICE_USER" ]]; then
  printf '.env must be owned by %s.\n' "$SERVICE_USER" >&2
  exit 2
fi
if [[ "$(stat -c '%a' "$PROJECT_ROOT/.env")" != "600" ]]; then
  printf '.env permissions must be exactly 0600.\n' >&2
  exit 2
fi
if systemctl is-active --quiet "$SERVICE_NAME"; then
  printf '%s is already running; refusing to replace its unit.\n' "$SERVICE_NAME" >&2
  exit 2
fi

install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 \
  /var/tmp/alcaraz-attack-pipeline

# The restored publisher-host record names the laptop (released) until the
# operator claims this VM. Refuse before verification, because live preflight
# would otherwise claim a record that is missing because it was not restored.
if ! host_status="$(runuser -u "$SERVICE_USER" -- env \
  HOME="$SERVICE_HOME" \
  "$PROJECT_ROOT/.venv/bin/python" "$PROJECT_ROOT/manage_publisher_host.py" status)"; then
  printf 'No readable publisher-host record. Restore the backup written by\n' >&2
  printf '  manage_publisher_host.py handoff\n' >&2
  printf 'on the laptop, then run manage_publisher_host.py claim here.\n' >&2
  exit 2
fi
if ! printf '%s' "$host_status" | "$PROJECT_ROOT/.venv/bin/python" -c \
  'import json, sys; sys.exit(0 if json.load(sys.stdin).get("this_machine_publishes") is True else 1)'; then
  printf 'This VM is not the recorded publisher. After the laptop handoff, run\n' >&2
  printf '  .venv/bin/python manage_publisher_host.py claim\n' >&2
  exit 2
fi

runuser -u "$SERVICE_USER" -- env \
  HOME="$SERVICE_HOME" \
  PATH="$PROJECT_ROOT/.venv/bin:/usr/local/bin:/usr/bin:/bin" \
  SOURCE_CREATOR_TEXT_OCR_ENGINE=tesseract \
  FFMPEG_BIN=/usr/bin/ffmpeg \
  FFPROBE_BIN=/usr/bin/ffprobe \
  REMOTION_NODE_BIN=/usr/local/bin/node \
  REMOTION_RENDER_TIMEOUT_SECONDS=3600 \
  CLEAN_PLATE_TIMEOUT_SECONDS=2400 \
  CLEAN_PLATE_WORKERS=1 \
  SOURCE_VISION_TIMEOUT_SECONDS=900 \
  SOURCE_VISION_CANDIDATE_LIMIT=2 \
  TMPDIR=/var/tmp/alcaraz-attack-pipeline \
  "$PROJECT_ROOT/.venv/bin/python" "$PROJECT_ROOT/manage_launch_agent.py" \
  --label com.alcarazattack.pipeline.tiktok-to-youtube verify \
  --route tiktok_to_youtube --discovery-mode profiles \
  --accounts example_creator_d example_creator_b_0 --backup-accounts example_creator_c

escape_sed_replacement() {
  printf '%s' "$1" | sed 's/[&|\\]/\\&/g'
}

sed \
  -e "s|@@PROJECT_ROOT@@|$(escape_sed_replacement "$PROJECT_ROOT")|g" \
  -e "s|@@SERVICE_USER@@|$(escape_sed_replacement "$SERVICE_USER")|g" \
  -e "s|@@SERVICE_GROUP@@|$(escape_sed_replacement "$SERVICE_GROUP")|g" \
  -e "s|@@SERVICE_HOME@@|$(escape_sed_replacement "$SERVICE_HOME")|g" \
  "$SCRIPT_DIR/alcaraz-attack-pipeline.service.in" \
  > "/etc/systemd/system/$SERVICE_NAME"
chmod 0644 "/etc/systemd/system/$SERVICE_NAME"
systemctl daemon-reload

printf '\nService installed, not enabled and not started.\n'
printf 'Confirm the laptop supervisor is stopped, then run:\n'
printf '  sudo systemctl enable --now %s\n' "$SERVICE_NAME"
