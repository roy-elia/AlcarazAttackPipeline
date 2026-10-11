#!/usr/bin/env bash
set -euo pipefail

NODE_VERSION="22.18.0"
SWAP_PATH="/swapfile"
SWAP_SIZE_GB="8"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
SERVICE_USER="${SUDO_USER:-}"
SERVICE_GROUP=""
SERVICE_HOME=""
WITH_IMPERSONATION=0
PYTHON_BIN="python3.11"

for argument in "$@"; do
  case "$argument" in
    --with-impersonation) WITH_IMPERSONATION=1 ;;
    *)
      printf 'Usage: sudo %s [--with-impersonation]\n' "$0" >&2
      exit 2
      ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  printf 'Run with sudo: sudo %s\n' "$0" >&2
  exit 2
fi
if [[ -z "$SERVICE_USER" || "$SERVICE_USER" == "root" ]]; then
  printf 'Run with sudo from the non-root account that will own the service.\n' >&2
  exit 2
fi
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
if [[ "$(uname -s)" != "Linux" || "$(uname -m)" != "aarch64" ]]; then
  printf 'This bootstrap supports only 64-bit ARM Linux (aarch64).\n' >&2
  exit 2
fi
if [[ -z "$SERVICE_HOME" || ! -d "$SERVICE_HOME" ]]; then
  printf 'Could not resolve a home directory for %s.\n' "$SERVICE_USER" >&2
  exit 2
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl ffmpeg fonts-liberation git rsync software-properties-common \
  tesseract-ocr xz-utils \
  libasound2t64 libatk-bridge2.0-0 libatk1.0-0 libcups2 libdbus-1-3 \
  libdrm2 libgbm1 libgtk-3-0 libnspr4 libnss3 libx11-xcb1 \
  libxcomposite1 libxdamage1 libxfixes3 libxkbcommon0 libxrandr2 xdg-utils

# Ubuntu 24.04 ships Python 3.12; the project is developed and tested on 3.11
# (asyncio.timeout, langgraph interrupt() and the bundled SQLite behaviour), so
# install 3.11 from the deadsnakes PPA instead of using the system python3.
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  add-apt-repository -y ppa:deadsnakes/ppa
  apt-get update
  apt-get install -y --no-install-recommends python3.11 python3.11-venv
fi

NODE_ARCHIVE="node-v${NODE_VERSION}-linux-arm64.tar.xz"
NODE_URL="https://nodejs.org/dist/v${NODE_VERSION}"
TEMP_DIR="$(mktemp -d)"
trap 'rm -rf -- "$TEMP_DIR"' EXIT
curl --fail --location --proto '=https' --tlsv1.2 \
  "$NODE_URL/$NODE_ARCHIVE" --output "$TEMP_DIR/$NODE_ARCHIVE"
curl --fail --location --proto '=https' --tlsv1.2 \
  "$NODE_URL/SHASUMS256.txt" --output "$TEMP_DIR/SHASUMS256.txt"
(
  cd "$TEMP_DIR"
  grep "  $NODE_ARCHIVE\$" SHASUMS256.txt | sha256sum --check --strict
)
rm -rf -- "/opt/node-v${NODE_VERSION}-linux-arm64"
tar -xJf "$TEMP_DIR/$NODE_ARCHIVE" -C /opt
ln -sfn "/opt/node-v${NODE_VERSION}-linux-arm64/bin/node" /usr/local/bin/node
ln -sfn "/opt/node-v${NODE_VERSION}-linux-arm64/bin/npm" /usr/local/bin/npm
ln -sfn "/opt/node-v${NODE_VERSION}-linux-arm64/bin/npx" /usr/local/bin/npx

if ! command -v ollama >/dev/null 2>&1; then
  curl --fail --location --proto '=https' --tlsv1.2 \
    https://ollama.com/install.sh --output "$TEMP_DIR/install-ollama.sh"
  sh "$TEMP_DIR/install-ollama.sh"
fi
install -d -m 0755 /etc/systemd/system/ollama.service.d
install -m 0644 "$SCRIPT_DIR/ollama-memory.conf" \
  /etc/systemd/system/ollama.service.d/memory.conf
systemctl daemon-reload
systemctl enable --now ollama.service

if [[ ! -e "$SWAP_PATH" ]]; then
  fallocate -l "${SWAP_SIZE_GB}G" "$SWAP_PATH"
  chmod 0600 "$SWAP_PATH"
  mkswap "$SWAP_PATH"
fi
if ! swapon --show=NAME --noheadings | grep -Fxq "$SWAP_PATH"; then
  swapon "$SWAP_PATH"
fi
if ! grep -Eq "^[[:space:]]*${SWAP_PATH//\//\\/}[[:space:]]" /etc/fstab; then
  printf '%s none swap sw 0 0\n' "$SWAP_PATH" >> /etc/fstab
fi

if [[ "$(stat -c '%U' "$PROJECT_ROOT")" != "$SERVICE_USER" ]]; then
  printf 'The repository must be owned by %s.\n' "$SERVICE_USER" >&2
  exit 2
fi
install -d -o "$SERVICE_USER" -g "$SERVICE_GROUP" -m 0700 \
  /var/tmp/alcaraz-attack-pipeline

runuser -u "$SERVICE_USER" -- "$PYTHON_BIN" -m venv "$PROJECT_ROOT/.venv"
if ! runuser -u "$SERVICE_USER" -- "$PROJECT_ROOT/.venv/bin/python" -c \
  'import sys; sys.exit(0 if sys.version_info[:2] == (3, 11) else 1)'; then
  printf 'The virtual environment is not Python 3.11; delete .venv and rerun.\n' >&2
  exit 2
fi
runuser -u "$SERVICE_USER" -- \
  "$PROJECT_ROOT/.venv/bin/python" -m pip install --upgrade pip
runuser -u "$SERVICE_USER" -- \
  "$PROJECT_ROOT/.venv/bin/python" -m pip install -r "$PROJECT_ROOT/requirements.txt"
if [[ "$WITH_IMPERSONATION" -eq 1 ]]; then
  runuser -u "$SERVICE_USER" -- \
    "$PROJECT_ROOT/.venv/bin/python" -m pip install \
    -r "$PROJECT_ROOT/requirements-impersonation.txt"
fi
runuser -u "$SERVICE_USER" -- \
  env HOME="$SERVICE_HOME" npm --prefix "$PROJECT_ROOT/watermark" ci
runuser -u "$SERVICE_USER" -- \
  env HOME="$SERVICE_HOME" npm --prefix "$PROJECT_ROOT/watermark" \
  exec -- remotion browser ensure

runuser -u "$SERVICE_USER" -- ollama pull qwen2.5:7b
runuser -u "$SERVICE_USER" -- ollama pull qwen2.5vl:3b

printf '\nDependencies are ready. Copy and restore private state before installing the service.\n'
