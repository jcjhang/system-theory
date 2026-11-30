"""Generate imitation data for direction B: run a greedy expert inside RL2Grid's control loop and log its choices.

The expert only acts where the RL agent would (max rho >= 0.95, or --threshold). There it simulates every action of RL2Grid's
discrete topology action list and plays the one with the lowest max rho. In safe states it follows the same
heuristic as the RL agent (--heuristic idle: do nothing; reconnect: reconnect lines / revert substations).
Each decision is logged as (RL2Grid gym observation, action index), so a PPO actor can be pretrained on it.

Output: an .npz with obs (N, obs_dim) float32, act (N,) int64, chronic (N,) and per-chronic survival.
Usage:
  python gen_bc_data.py --env-id bus14 --split ../splits/bus14.json --subset train --workers 8 \
      --out ../data/bc_bus14_d0_train.npz [--heuristic reconnect]
"""
import argparse
import json
import os
import sys
import time
import warnings
import zlib
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid"))

from evaluate import reco_and_revert_actions  # noqa: E402

RHO_SAFETY_THRESHOLD = 0.95  # same as RL2Grid's idle heuristic

ARGS = None
THRESHOLD = RHO_SAFETY_THRESHOLD
GYM_ENV = None  # keep a reference: GymEnv closes its grid2op env on GC
ENV = OBS_SPACE = ACTIONS = None
RECO = False


def init_worker(cli):
    global ARGS, GYM_ENV, ENV, OBS_SPACE, ACTIONS, RECO, THRESHOLD
    THRESHOLD = cli.threshold
    warnings.filterwarnings("ignore")
    from baselines import make_env
    from env.config import get_env_args
    from env.utils import auxiliary_make_env, load_config
    sys.argv = [sys.argv[0], "--env-id", cli.env_id, "--action-type", "topology", "--difficulty", str(cli.difficulty),
                "--use-heuristic", "True", "--heuristic-type", cli.heuristic] + (["--action-file", cli.action_file] if cli.action_file else [])
    ARGS = get_env_args()
    ARGS.seed = 0
    GYM_ENV, _ = auxiliary_make_env(ARGS)
    genv = GYM_ENV.unwrapped
    OBS_SPACE = genv.observation_space
    # RL2Grid's GymEnv drops forecasts, so obs.simulate() fails there: the expert runs on a plain grid2op env
    # (same RL2Grid parameters) and RL2Grid's env is only used to convert observations and index actions
    ENV = make_env(load_config(ARGS.env_config_path)["environments"][cli.env_id]["grid2op_id"])
    ACTIONS = [ENV.action_space.from_vect(a.to_vect()) for a in genv.action_space.converter.all_actions]
    RECO = cli.heuristic == "reconnect"


def expert_action(obs):
    """Index of the action (in RL2Grid's discrete list) with the lowest simulated max rho; noop if all fail."""
    noop_idx = 0  # DiscreteActSpace puts do-nothing first
    best, best_rho = noop_idx, np.inf
    for i, act in enumerate(ACTIONS):
        sim_obs, _, sim_done, sim_info = obs.simulate(act)
        if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
            continue
        m = float(sim_obs.rho.max())
        if m < best_rho:
            best, best_rho = i, m
    return best


def run_chronic(name):
    env = ENV
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))  # same opponent seeds as baselines.py / evaluate.py
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    xs, ys = [], []
    queue = []  # pending heuristic actions, as in evaluate.py
    steps, done = 0, False
    while not done:
        act = ACTIONS[0]
        if obs.rho.max() >= THRESHOLD:
            queue = []
            idx = expert_action(obs)
            xs.append(OBS_SPACE.to_gym(obs).astype(np.float32))
            ys.append(idx)
            act = ACTIONS[idx]
        elif RECO:
            if not queue:
                queue = reco_and_revert_actions(obs, env)
            if queue:
                act = queue.pop(0)
        obs, _, done, _ = env.step(act)
        if not done:
            steps += 1
    obs_dim = OBS_SPACE.shape[0]
    return name, np.array(xs, dtype=np.float32).reshape(-1, obs_dim), np.array(ys, dtype=np.int64), steps / max_steps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-id", required=True)
    ap.add_argument("--difficulty", type=int, default=0)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="train")
    ap.add_argument("--limit", type=int, default=0, help="use only the first N chronics (0 = all)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--heuristic", default="idle", choices=["idle", "reconnect"], help="what to do in safe states")
    ap.add_argument("--threshold", type=float, default=RHO_SAFETY_THRESHOLD, help="the expert acts when max rho >= this")
    ap.add_argument("--action-file", default="", help="custom RL2Grid action list (.npy, row 0 = do nothing)")
    ap.add_argument("--out", required=True)
    cli = ap.parse_args()

    names = json.load(open(cli.split))[cli.subset][: cli.limit or None]
    t0 = time.perf_counter()
    with Pool(cli.workers, initializer=init_worker, initargs=(cli,)) as pool:
        results = []
        for i, r in enumerate(pool.imap_unordered(run_chronic, names, chunksize=1)):
            results.append(r)
            if (i + 1) % 50 == 0:
                print(f"{i + 1}/{len(names)} chronics, {time.perf_counter() - t0:.0f}s", flush=True)

    results.sort(key=lambda r: r[0])
    obs = np.concatenate([r[1] for r in results])
    act = np.concatenate([r[2] for r in results])
    chronic = np.concatenate([[r[0]] * len(r[2]) for r in results])
    survival = {r[0]: r[3] for r in results}
    os.makedirs(os.path.dirname(cli.out) or ".", exist_ok=True)
    np.savez_compressed(cli.out, obs=obs, act=act, chronic=chronic,
                        survival_chronic=np.array(list(survival)), survival=np.array(list(survival.values())))
    counts = np.bincount(act)
    print(json.dumps({
        "env_id": cli.env_id, "difficulty": cli.difficulty, "heuristic": cli.heuristic, "threshold": cli.threshold, "action_file": cli.action_file, "subset": cli.subset, "n_chronics": len(results),
        "n_samples": int(len(act)), "obs_dim": int(obs.shape[1]) if len(obs) else 0,
        "expert_mean_survival": float(np.mean(list(survival.values()))),
        "noop_fraction": float((act == 0).mean()) if len(act) else 0.0,
        "n_distinct_actions": int((counts > 0).sum()),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }, indent=1))
    print("saved", cli.out)


if __name__ == "__main__":
    main()
