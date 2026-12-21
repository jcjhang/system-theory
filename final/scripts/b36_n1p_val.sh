#!/bin/bash
# bus36-MO-v0 val, PPO seed 0 + saferec + redispatch 2, preventive N-1 variants. Args: <checkpoint file> <workers> "<opts>"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; F=../RL2Grid/checkpoint/$1
G='mean_survival|ci95|simulate_per|redispatch_cost_per'
echo "[$3]: $(nice -n 10 $PY evaluate.py --ckpt $F --split ../splits/bus36-MO-v0.json --subset ${SUBSET:-val} --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers $2 --saferec --redispatch 2 $3 2>&1 | grep -E "$G" | tr -d '\n')"
echo QUEUE_DONE
