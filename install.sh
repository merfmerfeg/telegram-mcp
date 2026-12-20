#!/usr/bin/env bash
# One-line installer and updater for telegram-mcp on macOS and Linux.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/merfmerfeg/telegram-mcp/main/install.sh | bash
#
# Optional environment overrides:
#   TELEGRAM_MCP_DIR="$HOME/.telegram-mcp"
#   TELEGRAM_MCP_REPO="https://github.com/merfmerfeg/telegram-mcp.git"
#   TELEGRAM_MCP_BRANCH="main"
#   TELEGRAM_MCP_NO_CONNECT=1   # skip registering in MCP clients
#   TELEGRAM_MCP_NO_UI=1        # do not launch the local Setup UI at the end

set -euo pipefail

REPO_URL="${TELEGRAM_MCP_REPO:-https://github.com/merfmerfeg/telegram-mcp.git}"
BRANCH="${TELEGRAM_MCP_BRANCH:-main}"
INSTALL_DIR="${TELEGRAM_MCP_DIR:-$HOME/.telegram-mcp}"

step() {
  printf '\n==> %s\n' "$1"
}

echo "telegram-mcp installer (macOS / Linux)"

step "Checking prerequisites (git, uv)"
if ! command -v git >/dev/null 2>&1; then
  echo "Error: git is required. Install git and re-run this script." >&2
  exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (official Astral installer)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv was installed but is not on PATH yet. Restart your shell and re-run." >&2
    exit 1
  fi
fi

step "Cloning or updating telegram-mcp in $INSTALL_DIR"
if [ -d "$INSTALL_DIR/.git" ]; then
  git -C "$INSTALL_DIR" fetch origin "$BRANCH"
  git -C "$INSTALL_DIR" checkout "$BRANCH"
  git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH"
elif [ -e "$INSTALL_DIR" ]; then
  echo "Error: '$INSTALL_DIR' already exists and is not a git repository." >&2
  echo "Set TELEGRAM_MCP_DIR to a different path and re-run." >&2
  exit 1
else
  git clone --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

step "Installing Python environment and dependencies via uv"
uv sync

step "Initializing local config.yaml and .env (preserving existing files)"
uv run telegram-mcp init

if [ "${TELEGRAM_MCP_NO_CONNECT:-0}" != "1" ]; then
  step "Registering telegram-mcp in detected MCP clients"
  uv run telegram-mcp connect
fi

printf '\nInstallation complete!\n'
printf 'Install directory: %s\n' "$INSTALL_DIR"
printf 'Re-open Setup UI anytime with: cd "%s" && uv run telegram-mcp ui\n' "$INSTALL_DIR"

if [ "${TELEGRAM_MCP_NO_UI:-0}" != "1" ]; then
  step "Launching local Setup UI (http://127.0.0.1:8765/) — press Ctrl+C when finished"
  uv run telegram-mcp ui
fi
