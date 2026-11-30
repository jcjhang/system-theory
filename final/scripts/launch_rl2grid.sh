#!/usr/bin/env bash
# Launch an RL2Grid training run in the background.
# Usage: launch_rl2grid.sh <log_name> <main.py args...>
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
LOG=$ROOT/logs/$1.log
shift
cd $ROOT/RL2Grid
PYTHONUNBUFFERED=1 nohup ~/miniconda3/envs/rl2grid/bin/python main.py "$@" > "$LOG" 2>&1 < /dev/null &
echo "pid $! -> $LOG"
