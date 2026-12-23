#!/bin/bash
# bus36-M evaluation queue. Args: <workers> then one job per arg: "<checkpoint file>|<subset>|<extra evaluate.py opts>"
# e.g. ./b36M_eval_queue.sh 7 "final_final_PPO_bus36-MO-v0_T_0_0_H___1795869322_45222.tar|test|--redispatch 2"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; W=$1; shift
G='mean_survival|ci95|simulate_per|redispatch_cost_per'
for job in "$@"; do
  IFS='|' read -r ck sub opts <<< "$job"
  echo "$ck $sub [$opts]: $(nice -n 10 $PY evaluate.py --ckpt ../RL2Grid/checkpoint/$ck --env-id bus36-M --split ../splits/bus36-M.json \
    --subset $sub --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers $W $opts 2>&1 | grep -E "$G" | tr -d '\n')"
done
echo QUEUE_DONE
