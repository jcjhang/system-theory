"""Headroom of the action choice: could a different decision shortly before game over have saved the episode?

For every chronic that a result file (evaluate.py) reports as failed, the run is replayed with the same control loop
(same opponent seed, so the same trajectory) and the environment is copied at the agent's last decision at least
o steps before the game over, for each o in --offsets (default: 5 min, 30 min, 1 h, 3 h, 6 h, 12 h, 1 day). From each copy, the decision is replaced by an alternative and the
episode continues with the normal control loop (policy + search) for up to --horizon steps. Alternatives:
  * the action actually played (sanity check: should reproduce the original game over),
  * the policy's top --top-policy actions,
  * the --top-sim actions of the whole list with the lowest simulated max rho,
  * with --redispatch n: the best of these plus greedy redispatch (evaluate.py --redispatch).
A chronic counts as rescued if some alternative survives --horizon steps past the original game over (or to the end).

This separates "the right action was in the list but the policy/search did not pick it" (better ranking or lookahead
would help) from "nothing in the list helps" (new action types or earlier preparation are needed).
Usage:
  python headroom.py --ckpt ../RL2Grid/checkpoint/<run>.tar --result ../results/ppo_<run>_top209_stop0.9_thr0.85_test.json \
      --split ../splits/bus36-MO-v0.json --topk 209 --stop-rho 0.9 --rho-threshold 0.85 --workers 10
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

POLICY, CLI = None, None


def init_worker(cli):
    global POLICY, CLI
    warnings.filterwarnings("ignore")
    # the control loop must match the result file's configuration (no redispatch); --redispatch only adds a candidate
    POLICY, CLI = Policy(cli.ckpt, cli.topk, stop_rho=cli.stop_rho, rho_threshold=cli.rho_threshold), cli


def control_step(policy, env, obs, queue, first=None):
    """One step of evaluate.run_chronic's control loop; `first` overrides the agent's decision. Returns (obs, done, queue)."""
    act = env.action_space({})
    if first is not None:
        act, queue = first, []
    elif obs.rho.max() >= policy.rho_threshold:
        queue = []
        act, _ = policy.act(obs)
    elif policy.args.heuristic_type == "reconnect":
        if not queue:
            queue = reco_and_revert_actions(obs, env)
        if queue:
            act = queue.pop(0)
    obs, _, done, _ = env.step(act)
    return obs, done, queue


def rollout(policy, env, first, max_steps):
    """Play `first`, then the normal control loop; return the number of steps survived (capped at max_steps)."""
    obs, done, queue = control_step(policy, env, env.get_obs(), [], first)
    n = 0
    while not done and n < max_steps:
        n += 1
        obs, done, queue = control_step(policy, env, obs, queue)
    return n


def sim_rho(obs, act):
    sim_obs, _, sim_done, sim_info = obs.simulate(act)
    bad = sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception")
    return np.inf if bad else float(sim_obs.rho.max())


def run_chronic(job):
    name, fail_step = job
    policy, env = POLICY, POLICY.env
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    offsets = sorted(CLI.offsets, reverse=True)
    snaps, queue, steps, done = {}, [], 0, False  # offset -> (step, env copy) of the last decision before it
    while not done:
        if obs.rho.max() >= policy.rho_threshold:
            later = [o for o in offsets if fail_step - o - CLI.offsets_span < steps <= fail_step - o]
            if later:
                snap = env.copy()
                for o in later:
                    if o in snaps and all(snaps[o][1] is not snaps[p][1] for p in snaps if p != o):
                        snaps[o][1].close()
                    snaps[o] = (steps, snap)
        obs, done, queue = control_step(policy, env, obs, queue)
        if not done:
            steps += 1
    out = {"chronic": name, "fail_step": fail_step, "replayed_fail_step": steps, "decisions": []}
    target = CLI.horizon
    saved = sorted({id(v[1]): v for v in snaps.values()}.values(), key=lambda v: v[0])
    for t, snap in saved:
        obs = snap.get_obs()
        played, _ = policy.act(obs)
        ranked = [int(i) for i in policy.last_ranked]
        rhos = np.array([sim_rho(obs, a) for a in policy.actions])
        cands = [("played", played)] + [(f"policy{r}", policy.actions[i]) for r, i in enumerate(ranked[: CLI.top_policy])]
        cands += [(f"sim{r}", policy.actions[i]) for r, i in enumerate(np.argsort(rhos)[: CLI.top_sim])]
        if CLI.redispatch:
            i = int(np.argmin(rhos))
            policy.redispatch = CLI.redispatch
            act, m, _ = policy.add_redispatch(obs, policy.actions[i], rhos[i], policy.stop_rho or policy.rho_threshold)
            policy.redispatch = 0
            cands.append(("sim0+redispatch", act))
        # survive until fail_step + horizon (or the end of the chronic)
        need = min(fail_step + target, max_steps) - t
        res = {}
        for label, act in cands:
            env_c = snap.copy()
            res[label] = rollout(policy, env_c, act, need)
            env_c.close()
        out["decisions"].append({"step": t, "before_fail": fail_step - t, "min_sim_rho": float(rhos.min()), "n_safe": int((rhos < 1.0).sum()),
                                 "need": need, "survived": res})
        snap.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--result", required=True, help="evaluate.py result file of the same configuration")
    ap.add_argument("--split", required=True)
    ap.add_argument("--topk", type=int, default=209)
    ap.add_argument("--stop-rho", type=float, default=0.9)
    ap.add_argument("--rho-threshold", type=float, default=0.85)
    ap.add_argument("--offsets", type=lambda x: [int(v) for v in x.split(",")], default=[1, 6, 12, 36, 72, 144, 288],
                    help="steps before the game over at which the last decision is replaced")
    ap.add_argument("--offsets-span", type=int, default=288, help="ignore decisions more than this many steps before an offset")
    ap.add_argument("--top-policy", type=int, default=10)
    ap.add_argument("--top-sim", type=int, default=10)
    ap.add_argument("--redispatch", type=int, default=0)
    ap.add_argument("--horizon", type=int, default=288, help="steps past the original game over that count as rescued")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--out", default="")
    cli = ap.parse_args()

    per = json.load(open(cli.result))["per_chronic"]
    jobs = [(r["chronic"], r["steps"]) for r in per if r["survival"] < 0.999][: cli.limit or None]
    t0 = time.perf_counter()
    with Pool(cli.workers, initializer=init_worker, initargs=(cli,)) as pool:
        results = list(pool.imap_unordered(run_chronic, jobs, chunksize=1))
    reproduced = sum(r["replayed_fail_step"] == r["fail_step"] for r in results)

    def rescued(r, keys):
        return any(d["need"] > 0 and d["survived"].get(k, 0) >= d["need"] for d in r["decisions"] for k in keys)

    labels = sorted({k for r in results for d in r["decisions"] for k in d["survived"]})
    groups = {"played": ["played"], "policy": [k for k in labels if k.startswith("policy")],
              "sim": [k for k in labels if k.startswith("sim") and "+" not in k],
              "redispatch": [k for k in labels if "+" in k], "any": labels}
    summary = {"ckpt": os.path.basename(cli.ckpt), "n_failed": len(results), "replay_reproduced": reproduced,
               "offsets": cli.offsets, "horizon": cli.horizon,
               "rescued": {g: int(sum(rescued(r, ks) for r in results)) for g, ks in groups.items() if ks},
               "no_safe_action_at_any_decision": int(sum(all(d["n_safe"] == 0 for d in r["decisions"])
                                                          for r in results if r["decisions"])),
               "wall_seconds": round(time.perf_counter() - t0, 1)}
    print(json.dumps(summary, indent=1))
    out = cli.out or f"../results/headroom_{os.path.basename(cli.ckpt).removesuffix('.tar')}_h{cli.horizon}.json"
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
