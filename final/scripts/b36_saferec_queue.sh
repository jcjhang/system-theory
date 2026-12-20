#!/bin/bash
# bus36-MO-v0 test: PPO + sequential simulation with --saferec (skip reconnect/revert actions whose simulated max rho
# reaches the threshold), with and without redispatch 2. Args: <checkpoint file> <workers>
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; F=../RL2Grid/checkpoint/$1
G='mean_survival|ci95|simulate_per|redispatch_cost_per'
for opt in '--redispatch 2' ''; do
  echo "$1 [saferec $opt]: $(nice -n 10 $PY evaluate.py --ckpt $F --split ../splits/bus36-MO-v0.json --subset test --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers $2 --saferec $opt 2>&1 | grep -E "$G" | tr -d '\n')"
done
echo QUEUE_DONE
