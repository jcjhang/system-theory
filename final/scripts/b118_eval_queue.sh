#!/bin/bash
# bus118 snapshot on the 5 mixes (test). Args: <checkpoint file> <topk = n_actions + 1> <workers> [listorder]
# without listorder: pure policy / PPO search / search + redispatch; with listorder: fair Greedy (list order) / + redispatch
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python; F=../RL2Grid/checkpoint/$1; B=$(basename $1 .tar); K=$2; W=$3
if [ "$4" = listorder ]; then
  opts=("--topk $K --list-order" "--topk $K --redispatch 2 --list-order"); tags=("_top${K}_listorder" "_top${K}_rd2_listorder")
else
  opts=("" "--topk $K --stop-rho 0.9" "--topk $K --stop-rho 0.9 --redispatch 2"); tags=("" "_top${K}_stop0.9" "_top${K}_stop0.9_rd2")
fi
for i in "${!opts[@]}"; do
  for m in x1 x1.5 x2 x2.5 x3; do
    nice -n 10 $PY evaluate.py --ckpt $F --split ../splits_local/bus118-M-$m.json --subset test --workers $W ${opts[$i]} > /dev/null 2>&1
  done
  echo "[${opts[$i]}] $($PY pool_results.py ../results/ppo_${B}${tags[$i]}_bus118-M-x*_test.json)"
done
echo QUEUE_DONE
