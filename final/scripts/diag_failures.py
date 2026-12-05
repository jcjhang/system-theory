"""Why do episodes end? Run a checkpoint with evaluate.py's control loop and record the circumstances of each game over.

For every chronic that does not survive to the end it reports:
  * the grid2op exception that ended the episode,
  * whether an opponent attack was in progress (and since how many steps),
  * how many of the last 12 steps had max rho >= 1 (slow overload) and how many lines were disconnected,
  * the best simulated max rho of the agent's last decisions (could the agent find a safe action at all?).

Usage:
  python diag_failures.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits/bus36-MO-v0.json \
      --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers 8
"""
import argparse
import json
import os
import warnings
import zlib
from collections import Counter
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")

from evaluate import Policy, reco_and_revert_actions  # noqa: E402

POLICY = None


def init_worker(cli):
    global POLICY
    warnings.filterwarnings("ignore")
    POLICY = Policy(cli.ckpt, cli.topk, cli.stop_rho, cli.rho_threshold, env_id=cli.env_id, action_file=cli.action_file,
                    redispatch=cli.redispatch)


def best_sim_rho(obs, act):
    sim_obs, _, sim_done, _ = obs.simulate(act)
    return np.inf if sim_done else float(sim_obs.rho.max())


def run(name):
    policy, env = POLICY, POLICY.env
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    noop = env.action_space({})
    queue, steps, done, info = [], 0, False, {}
    rho_hist, attack_since, decisions = [], None, []  # decisions: (step, simulated max rho of the chosen action)
    while not done:
        act = noop
        if obs.rho.max() >= policy.rho_threshold:
            queue = []
            act, _ = policy.act(obs)
            decisions.append((steps, best_sim_rho(obs, act)))
        elif policy.args.heuristic_type == "reconnect":
            if not queue:
                queue = reco_and_revert_actions(obs, env)
            if queue:
                act = queue.pop(0)
        prev = obs
        obs, _, done, info = env.step(act)
        if info.get("opponent_attack_line") is not None:
            attack_since = steps if attack_since is None else attack_since
        else:
            attack_since = None
        if not done:
            steps += 1
            rho_hist.append(float(obs.rho.max()))
    if steps >= max_steps - 1:
        return {"chronic": name, "survived": True}
    exc = [type(e).__name__ for e in info.get("exception", [])]
    last = [d for d in decisions if d[0] >= steps - 12]
    return {
        "chronic": name, "survived": False, "steps": steps, "survival": steps / max_steps,
        "exception": exc[0] if exc else "none",
        "attack_in_progress": attack_since is not None,
        "attack_age": None if attack_since is None else steps - attack_since,
        "overload_steps_last12": int(sum(r >= 1.0 for r in rho_hist[-12:])),
        "lines_out": int((~prev.line_status).sum()),
        "decisions_last12": len(last),
        "best_sim_rho_last": None if not last else min(r for _, r in last),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--topk", type=int, default=209)
    ap.add_argument("--stop-rho", type=float, default=0.9)
    ap.add_argument("--rho-threshold", type=float, default=0.85)
    ap.add_argument("--env-id", default="", help="evaluate.py --env-id (another task on the same grid)")
    ap.add_argument("--action-file", default="", help="evaluate.py --action-file (with --env-id)")
    ap.add_argument("--redispatch", type=int, default=0, help="evaluate.py --redispatch")
    ap.add_argument("--workers", type=int, default=8)
    cli = ap.parse_args()
    names = json.load(open(cli.split))[cli.subset]
    with Pool(cli.workers, initializer=init_worker, initargs=(cli,)) as pool:
        res = pool.map(run, names, chunksize=1)
    fails = [r for r in res if not r["survived"]]
    print(f"{len(fails)} / {len(res)} chronics end early")
    print("exceptions:", Counter(r["exception"] for r in fails).most_common())
    print("attack in progress at game over:", sum(r["attack_in_progress"] for r in fails))
    print("attack age (steps):", sorted(r["attack_age"] for r in fails if r["attack_in_progress"]))
    print("no decision in last 12 steps:", sum(r["decisions_last12"] == 0 for r in fails))
    print("last decisions found nothing below rho 1:", sum((r["best_sim_rho_last"] or 0) >= 1.0 for r in fails))
    print("overload steps in last 12:", Counter(r["overload_steps_last12"] for r in fails).most_common())
    print("lines out at game over:", Counter(r["lines_out"] for r in fails).most_common())
    tag = (f"_rd{cli.redispatch}" if cli.redispatch else "") + (f"_on-{cli.env_id}" if cli.env_id else "")
    out = f"../results/diag_failures_{os.path.basename(cli.ckpt).removesuffix('.tar')}{tag}.json"
    json.dump(res, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
