"""Self-imitation (expert iteration) data: log the decisions of a policy + simulation search.

The teacher is evaluate.py's Policy with --topk / --stop-rho / --rho-threshold: the policy ranks the action list,
the actions are simulated in that order and the first one that is safe enough is played. This search agent is much
stronger than the policy alone (bus36: about 0.41 vs 0.2), so cloning its choices should give a better ranking,
which in turn makes the search cheaper or better, and the loop can be repeated.

Output: same .npz format as gen_bc_data.py (obs, act, chronic, survival_chronic, survival), so bc_pretrain.py can
train on it directly. With --label-k K --label-random R, every decision also simulates the policy's top K actions
and R random others and stores which of them are safe (simulated max rho < --stop-rho) in `safe` / `simulated`
(N x n_actions booleans), for bc_pretrain.py --loss safe-set: learn to rank all safe actions first instead of
only the one the teacher happened to play (round 1 cloned mostly do-nothing, see experiments.md E15).
Usage:
  python gen_selfimit_data.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits/bus36-MO-v0.json \
      --subset train --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers 8 --out ../data/selfimit_<name>.npz
"""
import argparse
import json
import os
import time
import warnings
import zlib
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")

from evaluate import Policy, reco_and_revert_actions  # noqa: E402

POLICY = None


CLI = None


def init_worker(cli):
    global POLICY, CLI
    warnings.filterwarnings("ignore")
    POLICY, CLI = Policy(cli.ckpt, cli.topk, stop_rho=cli.stop_rho, rho_threshold=cli.rho_threshold), cli


def label(obs, rng):
    """Simulate the policy's top-k and some random actions; return (simulated, safe) boolean masks."""
    policy = POLICY
    n = len(policy.actions)
    rho = np.full(n, np.nan)
    for i, m in policy.last_sims:
        rho[i] = m
    todo = [int(i) for i in policy.last_ranked[: CLI.label_k] if np.isnan(rho[i])]
    rest = np.flatnonzero(np.isnan(rho))
    todo += [int(i) for i in rng.choice(rest, size=min(CLI.label_random, rest.size), replace=False) if i not in todo]
    for i in todo:
        sim_obs, _, sim_done, sim_info = obs.simulate(policy.actions[i])
        bad = sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception")
        rho[i] = np.inf if bad else float(sim_obs.rho.max())
    simulated = ~np.isnan(rho)
    return simulated, simulated & (np.nan_to_num(rho, nan=np.inf) < CLI.stop_rho)


def run_chronic(name):
    policy, env = POLICY, POLICY.env
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))  # same opponent seeds as evaluate.py
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    noop = env.action_space({})
    xs, ys, sims, safes, queue, steps, done = [], [], [], [], [], 0, False
    rng = np.random.default_rng(zlib.crc32(name.encode()))
    while not done:
        act = noop
        if obs.rho.max() >= policy.rho_threshold:
            queue = []
            act, _ = policy.act(obs)
            if policy.last_index >= 0:
                xs.append(policy.obs_space.to_gym(obs).astype(np.float32))
                ys.append(policy.last_index)
                if CLI.label_k or CLI.label_random:
                    simulated, safe = label(obs, rng)
                    sims.append(simulated); safes.append(safe)
        elif policy.args.heuristic_type == "reconnect":
            if not queue:
                queue = reco_and_revert_actions(obs, env)
            if queue:
                act = queue.pop(0)
        obs, _, done, _ = env.step(act)
        if not done:
            steps += 1
    dim, n = policy.obs_space.shape[0], len(policy.actions)
    return (name, np.array(xs, dtype=np.float32).reshape(-1, dim), np.array(ys, dtype=np.int64), steps / max_steps,
            np.array(sims, dtype=bool).reshape(-1, n), np.array(safes, dtype=bool).reshape(-1, n))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="train")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--topk", type=int, default=209)
    ap.add_argument("--stop-rho", type=float, default=0.9)
    ap.add_argument("--rho-threshold", type=float, default=0.85)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--label-k", type=int, default=0, help="also simulate the policy's top k actions at every decision")
    ap.add_argument("--label-random", type=int, default=0, help="and this many random other actions")
    ap.add_argument("--out", required=True)
    cli = ap.parse_args()

    names = json.load(open(cli.split))[cli.subset][: cli.limit or None]
    t0 = time.perf_counter()
    with Pool(cli.workers, initializer=init_worker, initargs=(cli,)) as pool:
        results = sorted(pool.imap_unordered(run_chronic, names, chunksize=1), key=lambda r: r[0])
    obs = np.concatenate([r[1] for r in results])
    act = np.concatenate([r[2] for r in results])
    chronic = np.concatenate([[r[0]] * len(r[2]) for r in results])
    os.makedirs(os.path.dirname(cli.out) or ".", exist_ok=True)
    extra = {}
    if cli.label_k or cli.label_random:
        extra = dict(simulated=np.concatenate([r[4] for r in results]), safe=np.concatenate([r[5] for r in results]))
    np.savez_compressed(cli.out, obs=obs, act=act, chronic=chronic,
                        survival_chronic=np.array([r[0] for r in results]), survival=np.array([r[3] for r in results]),
                        **extra)
    print(json.dumps({
        "teacher": os.path.basename(cli.ckpt), "topk": cli.topk, "stop_rho": cli.stop_rho,
        "rho_threshold": cli.rho_threshold, "subset": cli.subset, "n_chronics": len(results),
        "n_samples": int(len(act)), "teacher_mean_survival": float(np.mean([r[3] for r in results])),
        "noop_fraction": float((act == 0).mean()) if len(act) else 0.0,
        "n_distinct_actions": int((np.bincount(act) > 0).sum()) if len(act) else 0,
        "mean_safe_per_decision": float(extra["safe"].sum(1).mean()) if extra else None,
        "mean_simulated_per_decision": float(extra["simulated"].sum(1).mean()) if extra else None,
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }, indent=1))
    print("saved", cli.out)


if __name__ == "__main__":
    main()
