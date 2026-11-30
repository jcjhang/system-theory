"""Evaluate RTE's expert system (l2rpn_baselines.ExpertAgent / ExpertOp4Grid) on a fixed chronic split.

Same protocol as baselines.py (same env parameters, same per-chronic opponent seed, same output format),
so the result is directly comparable with the other baselines. The agent controls the grid at every step
(it has its own safety threshold 0.95 and its own line reconnection logic).

Needs the separate conda env `rl2grid-expert` (ExpertOp4Grid 0.3.0.post1 + graphviz, grid2op pinned to 1.11.0).

Usage:
  ~/miniconda3/envs/rl2grid-expert/bin/python expert_agent_eval.py --split ../splits/bus36-MO-v0.json \
      --subset test --grid IEEE118_R2 --workers 12
"""
import argparse, json, logging, os, time, warnings, zlib
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")
logging.disable(logging.CRITICAL)

from baselines import make_env  # noqa: E402

ARGS = ENV = None


def init_worker(args, env_name):
    global ARGS, ENV
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)
    ARGS, ENV = args, make_env(env_name)


def run_chronic(name):
    from l2rpn_baselines.ExpertAgent import ExpertAgent
    env = ENV
    agent = ExpertAgent(env.action_space, env.observation_space, "expert", gridName=ARGS.grid)
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))  # same opponent seeds as baselines.py / evaluate.py
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    noop = env.action_space({})
    steps = n_actions = n_overload = 0
    reward, done, t0 = 0.0, False, time.perf_counter()
    while not done:
        try:
            act = agent.act(obs, reward, done)
        except Exception:  # the expert system occasionally fails on unusual topologies: fall back to do nothing
            act = noop
        obs, reward, done, _ = env.step(act)
        if not done:
            steps += 1
            n_actions += int(act != noop)
            n_overload += int((obs.rho > 1.0).any())
    return {"chronic": name, "steps": steps, "max_steps": max_steps, "survival": steps / max_steps,
            "n_actions": n_actions, "n_overload_steps": n_overload, "seconds": round(time.perf_counter() - t0, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--grid", default="IEEE118_R2", help="ExpertAgent gridName (IEEE118_R2 = NeurIPS 2020 track 1)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    split = json.load(open(args.split))
    names = split[args.subset][: args.limit or None]
    t0 = time.perf_counter()
    with Pool(args.workers, initializer=init_worker, initargs=(args, split["env"])) as pool:
        results = pool.map(run_chronic, names, chunksize=1)
    surv = np.array([r["survival"] for r in results])
    summary = {
        "agent": "expert_agent", "grid": args.grid, "env": split["env"], "subset": args.subset,
        "n_chronics": len(results), "mean_survival": float(surv.mean()),
        "ci95": float(1.96 * surv.std(ddof=1) / np.sqrt(len(surv))) if len(surv) > 1 else 0.0,
        "full_completion_rate": float((surv >= 0.999).mean()),
        "mean_overload_steps": float(np.mean([r["n_overload_steps"] for r in results])),
        "mean_actions": float(np.mean([r["n_actions"] for r in results])),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }
    print(json.dumps(summary, indent=1))
    out = args.out or f"../results/baseline_expertagent_{split['env']}_{args.subset}.json"
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
