#!/bin/bash
# Greedy-diverse16 vs Greedy-diverse64 (list order) on the test chronics where their survival differs (E26)
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd ~/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python
C16=../RL2Grid/checkpoint/PPO_bus118-M_T_0_0_H___1796705503_36076_step200000.tar
C64=../RL2Grid/checkpoint/final_final_PPO_bus118-M_T_0_0_H___1796712450_7748.tar
for tag in topo rd2; do
  rd=""; [ $tag = rd2 ] && rd="--redispatch 2"
  for f in ../splits_local/diag_${tag}_bus118-M-*.json; do
    for c in "$C16 945" "$C64 2078"; do set -- $c
      nice -n 10 $PY diag_topology.py --ckpt $1 --split $f --topk $2 --list-order $rd --workers 6 2>&1 | grep -E "^\{|Error" | sed "s|^|$(basename $f) top$2: |"
    done
  done
done
echo QUEUE_DONE
