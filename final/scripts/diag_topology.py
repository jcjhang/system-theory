"""Where do the chosen topologies take the grid? Replays evaluate.py's control loop (run_chronic, unchanged) and records,
for every topology decision, which list action was played, and at every step how far the grid is from the default
topology (number of elements on bus 2).

Used to compare Greedy (--list-order) on action lists of different sizes (bus118 diverse16 / diverse64, E26): the
"substation rank" of an action is its position among the actions of the same substation in the list, so with the
diverse64 list a rank > 16 is an action that the diverse16 list does not have.

Usage:
  python diag_topology.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits_local/bus118-M-x2.json \
      --topk 2078 --list-order [--redispatch 2] --workers 8
"""
import argparse
import json
import os
import warnings
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")

from evaluate import Policy, run_chronic  # noqa: E402

POLICY, SUB_RANK = None, None


def init_worker(cli, g2o_env):
    global POLICY, SUB_RANK
    warnings.filterwarnings("ignore")
    POLICY = Policy(cli.ckpt, cli.topk, stop_rho=cli.stop_rho, rho_threshold=cli.rho_threshold,
                    redispatch=cli.redispatch, list_order=cli.list_order, g2o_env=g2o_env)
    # substation of every list action and its rank among the actions of that substation (1 = first)
    SUB_RANK, seen = [], {}
    for act in POLICY.actions:
        _, subs = act.get_topological_impact()
        subs = np.flatnonzero(subs)
        if len(subs) != 1:
            SUB_RANK.append(0)
            continue
        s = int(subs[0])
        seen[s] = seen.get(s, 0) + 1
        SUB_RANK.append(seen[s])


def run(name):
    policy, env = POLICY, POLICY.env
    picks, off_bus1 = [], []
    act_fn, step_fn = policy.act, env.step

    def act(obs):
        a, k = act_fn(obs)
        picks.append(int(policy.last_index))
        return a, k

    def step(a):
        out = step_fn(a)
        off_bus1.append(int((out[0].topo_vect == 2).sum()))
        return out

    policy.act, env.step = act, step
    try:
        res = run_chronic(policy, name)
    finally:
        del policy.act, env.step  # back to the class methods
    topo = [i for i in picks if i > 0]  # list actions other than do-nothing (index 0)
    ranks = [SUB_RANK[i] for i in topo]
    return {"chronic": name, "survival": res["survival"], "n_decisions": len(picks), "n_topology": len(topo),
            "picks": topo, "sub_ranks": ranks, "mean_off_bus1": float(np.mean(off_bus1)) if off_bus1 else 0.0,
            "max_off_bus1": int(max(off_bus1)) if off_bus1 else 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--topk", type=int, required=True)
    ap.add_argument("--stop-rho", type=float, default=0.0)
    ap.add_argument("--rho-threshold", type=float, default=0.85)
    ap.add_argument("--list-order", action="store_true")
    ap.add_argument("--redispatch", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    cli = ap.parse_args()
    split = json.load(open(cli.split))
    g2o_env = split["env"] if os.path.isdir(split["env"]) else ""
    with Pool(cli.workers, initializer=init_worker, initargs=(cli, g2o_env)) as pool:
        res = pool.map(run, split[cli.subset], chunksize=1)
    ranks = np.concatenate([r["sub_ranks"] for r in res]) if any(r["sub_ranks"] for r in res) else np.zeros(0)
    summary = {"mean_survival": float(np.mean([r["survival"] for r in res])),
               "topology_actions": int(len(ranks)),
               "frac_sub_rank_gt16": float(np.mean(ranks > 16)) if len(ranks) else 0.0,
               "mean_off_bus1": float(np.mean([r["mean_off_bus1"] for r in res]))}
    print(json.dumps(summary))
    out = cli.out or (f"../results/diag_topology_{os.path.basename(cli.ckpt).removesuffix('.tar')}_top{cli.topk}"
                      + ("_rd%d" % cli.redispatch if cli.redispatch else "") + ("_listorder" if cli.list_order else "")
                      + f"_{os.path.basename(cli.split).removesuffix('.json')}_{cli.subset}.json")
    json.dump({"summary": summary, "per_chronic": res}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
