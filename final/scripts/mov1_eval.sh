#!/bin/bash
# bus36-MO-v1 PPO (trained on MO-v1) snapshot on val and test, with and without redispatch; transfer from MO-v0 (3-seed mean): test 0.431, + rd2 0.442
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; F=../RL2Grid/checkpoint/$1
G='mean_survival|ci95|simulate_per|redispatch_cost_per'
for sub in val test; do for opt in '' '--redispatch 2'; do
  echo "$1 $sub [$opt]: $(nice -n 10 $PY evaluate.py --ckpt $F --split ../splits/bus36-MO-v1.json --subset $sub --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers 8 $opt 2>&1 | grep -E "$G" | tr -d '\n')"
done; done
echo QUEUE_DONE
