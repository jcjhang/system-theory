"""Counterfactual data for a long-term safety model: which of the safe candidate actions keeps the grid alive?

headroom.py (experiments.md E21) showed that many failures could be avoided by another safe action 30 min - 6 h
before the game over, and that the right action is usually not the one with the lowest simulated max rho. The
forecasts only cover the next step, so the controller cannot see this; a model learned from rollouts can.

On the TRAIN chronics, the control loop of the deployed system (evaluate.py Policy: policy ranking + search, with
--redispatch) is played once to find where it fails, then replayed (same trajectory). At up to --states-per-chronic
decisions within --window steps of the failure (at least --min-gap steps apart; a chronic that survives only gives
--states-survived random decisions) the environment is copied, and each of the first --n-cand actions in the policy's order whose simulated max rho is below --stop-rho is
played from a copy, followed by the normal control loop for --horizon steps. Each candidate gives one sample:
  x     = observation after the candidate action (obs.simulate), as the policy sees it (gym vector)
  steps = steps survived after it (capped at --horizon), alive = steps >= horizon or the chronic ended
States with fewer than 2 safe candidates are skipped (nothing to choose). The test chronics are never used.
With --attack-seeds K, each candidate is rolled out K times: the first with the attacker's random state of the
original trajectory (the K=1 data), the others with the attacker reseeded. alive_frac (the fraction of rollouts that
survive) is a less noisy label than one rollout, where surviving is often luck (which line is attacked next).
--shard i/n runs every n-th train chronic (to split the work over machines); train_cf_model.py merges the files.
Usage:
  python gen_counterfactual.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits/bus36-MO-v0.json \
      --subset train --redispatch 2 --workers 16 --out ../data/cf_<name>_train.npz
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

from evaluate import Policy  # noqa: E402
from headroom import control_step, sim_rho  # noqa: E402

POLICY, CLI = None, None


def init_worker(cli):
    global POLICY, CLI
    warnings.filterwarnings("ignore")
    POLICY, CLI = Policy(cli.ckpt, cli.topk, stop_rho=cli.stop_rho, rho_threshold=cli.rho_threshold,
                         redispatch=cli.redispatch), cli


def rollout(policy, env, first, max_steps):
    """Play `first`, then the normal control loop; return (steps survived capped at max_steps, chronic ended)."""
    obs, done, queue = control_step(policy, env, env.get_obs(), [], first)
    n = 0
    while not done and n < max_steps:
        n += 1
        obs, done, queue = control_step(policy, env, obs, queue)
    ended = done and env.nb_time_step >= env.chronics_handler.max_timestep()
    return n, ended


def run_chronic(name):
    policy, env = POLICY, POLICY.env

    def reset():
        env.set_id(name)
        env.seed(zlib.crc32(name.encode()) % (2**31))
        return env.reset()

    # pass 1: where does the deployed system fail on this chronic? (the replay in pass 2 is identical)
    obs, queue, fail, done = reset(), [], 0, False
    while not done:
        obs, done, queue = control_step(policy, env, obs, queue)
        if not done:
            fail += 1
    max_steps = env.chronics_handler.max_timestep()
    survived = fail >= max_steps - 1
    # pass 2: sample decisions within --window steps of the failure (where outcomes differ, E21); on a chronic that
    # survives, only --states-survived random decisions
    lo = 0 if survived else fail - CLI.window
    cap = CLI.states_survived if survived else CLI.states_per_chronic
    p_state = CLI.p_state_survived if survived else CLI.p_state
    obs = reset()
    rng = np.random.default_rng(zlib.crc32(name.encode()))
    xs, steps_out, alive, state_id, rank, rho_out = [], [], [], [], [], []
    alive_frac, steps_all = [], []
    queue, steps, done, n_states, last = [], 0, False, 0, -10**9
    while not done:
        if (obs.rho.max() >= policy.rho_threshold and n_states < cap and steps >= lo
                and steps - last >= CLI.min_gap and rng.random() < p_state):
            ranked = [int(i) for i in policy.rank(obs)]
            cands = []
            for r, i in enumerate(ranked):
                sim_obs, _, sim_done, sim_info = obs.simulate(policy.actions[i])
                if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                    continue
                m = float(sim_obs.rho.max())
                if m < policy.stop_rho:
                    cands.append((r, i, m, policy.obs_space.to_gym(sim_obs).astype(np.float32)))
                if len(cands) >= CLI.n_cand or r >= CLI.max_rank:
                    break
            if len(cands) >= 2:
                snap = env.copy()
                for r, i, m, x in cands:
                    runs = []
                    for k in range(CLI.attack_seeds):
                        env_c = snap.copy()
                        if k:
                            env_c._opponent.seed(zlib.crc32(f"{name}/{n_states}/{r}/{k}".encode()) % (2**31))
                        n, ended = rollout(policy, env_c, policy.actions[i], CLI.horizon)
                        env_c.close()
                        runs.append((n, n >= CLI.horizon or ended))
                    xs.append(x); steps_out.append(runs[0][0]); alive.append(runs[0][1])
                    alive_frac.append(np.mean([a for _, a in runs])); steps_all.append([n for n, _ in runs])
                    state_id.append(n_states); rank.append(r); rho_out.append(m)
                snap.close()
                n_states += 1
                last = steps
        obs, done, queue = control_step(policy, env, obs, queue)
        if not done:
            steps += 1
    dim = policy.obs_space.shape[0]
    return (name, np.array(xs, dtype=np.float32).reshape(-1, dim), np.array(steps_out, dtype=np.int32),
            np.array(alive, dtype=bool), np.array(state_id, dtype=np.int32), np.array(rank, dtype=np.int32),
            np.array(rho_out, dtype=np.float32), steps, survived, np.array(alive_frac, dtype=np.float32),
            np.array(steps_all, dtype=np.int32).reshape(-1, CLI.attack_seeds))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="train")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--topk", type=int, default=209)
    ap.add_argument("--stop-rho", type=float, default=0.9)
    ap.add_argument("--rho-threshold", type=float, default=0.85)
    ap.add_argument("--redispatch", type=int, default=2)
    ap.add_argument("--window", type=int, default=144, help="failed chronics: sample decisions this many steps before the failure")
    ap.add_argument("--states-per-chronic", type=int, default=10, help="failed chronics: sampled decisions")
    ap.add_argument("--min-gap", type=int, default=3, help="steps between two sampled decisions")
    ap.add_argument("--p-state", type=float, default=0.7, help="failed chronics: probability to sample an eligible decision")
    ap.add_argument("--states-survived", type=int, default=2, help="surviving chronics: sampled decisions")
    ap.add_argument("--p-state-survived", type=float, default=0.02)
    ap.add_argument("--n-cand", type=int, default=8, help="safe candidates per state (policy order)")
    ap.add_argument("--max-rank", type=int, default=60, help="look at most this far down the policy's ranking")
    ap.add_argument("--horizon", type=int, default=288)
    ap.add_argument("--attack-seeds", type=int, default=1, help="rollouts per candidate with different attacker seeds")
    ap.add_argument("--shard", default="0/1", help="i/n: only every n-th chronic, starting at i")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--out", required=True)
    cli = ap.parse_args()

    i, n = map(int, cli.shard.split("/"))
    names = json.load(open(cli.split))[cli.subset][: cli.limit or None][i::n]
    assert cli.subset != "test", "counterfactual rollouts must not use the test chronics"
    t0 = time.perf_counter()
    with Pool(cli.workers, initializer=init_worker, initargs=(cli,)) as pool:
        results = sorted(pool.imap_unordered(run_chronic, names, chunksize=1), key=lambda r: r[0])
    chronic = np.concatenate([[r[0]] * len(r[2]) for r in results])
    out = dict(x=np.concatenate([r[1] for r in results]), steps=np.concatenate([r[2] for r in results]),
               alive=np.concatenate([r[3] for r in results]), state=np.concatenate([r[4] for r in results]),
               rank=np.concatenate([r[5] for r in results]), rho=np.concatenate([r[6] for r in results]),
               chronic=chronic, horizon=cli.horizon, alive_frac=np.concatenate([r[9] for r in results]),
               steps_all=np.concatenate([r[10] for r in results]))
    os.makedirs(os.path.dirname(cli.out) or ".", exist_ok=True)
    np.savez_compressed(cli.out, **out)
    # states where the candidates disagree are the informative ones
    keys = list(zip(out["chronic"], out["state"]))
    groups = {}
    for k, a in zip(keys, out["alive"]):
        groups.setdefault(k, []).append(a)
    mixed = sum(0 < sum(v) < len(v) for v in groups.values())
    print(json.dumps({"ckpt": os.path.basename(cli.ckpt), "subset": cli.subset, "n_chronics": len(results),
                      "n_states": len(groups), "n_samples": int(len(out["alive"])),
                      "alive_rate": float(out["alive"].mean()) if len(out["alive"]) else None,
                      "alive_frac_mean": float(out["alive_frac"].mean()) if len(out["alive"]) else None,
                      "states_with_mixed_outcomes": int(mixed),
                      "mean_steps_main_run": float(np.mean([r[7] for r in results])),
                      "chronics_survived": int(sum(r[8] for r in results)),
                      "wall_seconds": round(time.perf_counter() - t0, 1)}, indent=1))
    print("saved", cli.out)


if __name__ == "__main__":
    main()
