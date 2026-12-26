#!/usr/bin/env sh
set -eu

E3_SDK_REPO="${E3_SDK_REPO:-https://github.com/ericshen19555/e3-sdk.git}"
E3_SDK_REF="${E3_SDK_REF:-}"

if ! command -v uv >/dev/null 2>&1; then
    if ! command -v curl >/dev/null 2>&1; then
        echo "Error: neither 'uv' nor 'curl' was found. Please install uv from https://docs.astral.sh/uv/." >&2
        exit 1
    fi
    echo "[e3-sdk] Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

if ! command -v git >/dev/null 2>&1; then
    echo "[e3-sdk] Warning: 'git' was not found on PATH. Install git to enable Git-versioned course archives." >&2
fi

REF_SUFFIX=""
if [ -n "$E3_SDK_REF" ]; then
    case "$E3_SDK_REF" in
        @*) REF_SUFFIX="$E3_SDK_REF" ;;
        *) REF_SUFFIX="@$E3_SDK_REF" ;;
    esac
fi

PACKAGE_SPEC="e3-sdk[cli] @ git+${E3_SDK_REPO}${REF_SUFFIX}"
echo "[e3-sdk] Installing ${PACKAGE_SPEC}..."
uv tool install --upgrade "$PACKAGE_SPEC"

echo ""
echo "[e3-sdk] Installed successfully! Next steps:"
echo "  1. e3 archive init                 # sign in and configure archive settings"
echo "  2. e3 schedule install --every 30m # optional: enable automatic background sync"
