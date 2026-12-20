#!/bin/bash
# bus118 snapshot on the 5 mixes (test) with given evaluate.py options. Args: <checkpoint file> <workers> "<opts>" ["<opts>" ...]
# e.g. PPO + redispatch, lowest simulated rho among the first 5 safe actions: "--topk 945 --stop-rho 0.9 --value-select 5 --select-rho --redispatch 2"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; F=../RL2Grid/checkpoint/$1; W=$2; shift 2
for opt in "$@"; do
  for m in x1 x1.5 x2 x2.5 x3; do
    nice -n 10 $PY evaluate.py --ckpt $F --split ../splits_local/bus118-M-$m.json --subset test --workers $W $opt 2>&1 | grep -E "mean_survival" | sed "s/^/$m /"
  done
  echo "[$opt] done"
done
echo QUEUE_DONE
