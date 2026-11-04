#!/bin/sh
# Refresh the adjacent scripts and open their generated board.
set -eu
BOARD_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BOARD_PYTHON='/opt/homebrew/bin/python3'
if [ ! -x "$BOARD_PYTHON" ]; then
  BOARD_PYTHON=$(command -v python3)
fi
printf '正在更新本机 Agent 看板，请稍候…\n'
"$BOARD_PYTHON" -B "$BOARD_DIR/board"
/usr/bin/open "$BOARD_DIR/board.html"
printf '看板已打开。需要更新数据时，再双击此文件。\n'
