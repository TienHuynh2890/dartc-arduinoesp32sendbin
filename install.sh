#!/usr/bin/env bash
# Cài dartc-arduinoesp32sendbin vào ~/.local/bin (không cần sudo).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"

chmod +x "$HERE/dartc_arduinoesp32sendbin.py"
ln -sf "$HERE/dartc_arduinoesp32sendbin.py" "$BIN_DIR/dartc-arduinoesp32sendbin"

# Bash autocomplete
COMP_DIR="${BASH_COMPLETION_USER_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion}/completions"
mkdir -p "$COMP_DIR"
install -m644 "$HERE/completions/dartc-arduinoesp32sendbin" "$COMP_DIR/dartc-arduinoesp32sendbin"

echo "Đã cài: $BIN_DIR/dartc-arduinoesp32sendbin"
echo "Đã cài autocomplete: $COMP_DIR/dartc-arduinoesp32sendbin"
echo "Mở terminal mới (hoặc chạy: source $COMP_DIR/dartc-arduinoesp32sendbin)"
echo "Thử:    dartc-arduinoesp32sendbin doctor"
