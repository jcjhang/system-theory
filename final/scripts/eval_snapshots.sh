#!/usr/bin/env bash
# Evaluate every snapshot of a run on a split subset (learning curve); skips snapshots already evaluated.
# Usage: eval_snapshots.sh <run name prefix, e.g. PPO_bus36-MO-v0_T_0_0_H_I__1795664705_47017> <split json> [subset] [extra evaluate.py args]
# Prints "global_step mean_survival ci95" per snapshot; per-snapshot JSONs go to ../results/.
set -e
cd "$(dirname "$0")"
PY=~/miniconda3/envs/rl2grid/bin/python
RUN=$1; SPLIT=$2; SUBSET=${3:-test}; shift 2; [ $# -gt 0 ] && shift
for f in $(ls ../RL2Grid/checkpoint/${RUN}_step*.tar | sort -V); do
    out=../results/ppo_$(basename $f .tar)_${SUBSET}.json
    [ -f $out ] || $PY evaluate.py --ckpt $f --split $SPLIT --subset $SUBSET --workers 6 --out $out "$@" > /dev/null 2>&1
    $PY -c "import json; s=json.load(open('$out'))['summary']; print(s['global_step'], round(s['mean_survival'], 4), round(s['ci95'], 3))"
done
