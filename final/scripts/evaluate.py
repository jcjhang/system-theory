"""Evaluate a trained RL2Grid PPO / BC checkpoint (topology, idle heuristic) on a fixed chronic split.

Why not RL2Grid's Evaluator:
  * its idle wrapper silently resets to another chronic when the grid collapses during the idle
    phase of a reset, so per-chronic results would be attributed to the wrong scenario;
  * it runs only 3 episodes per eval, its obs statistics keep drifting, and (before our sampling fix)
    it only ever drew 9 of the 100 val chronics.

This script re-implements the same control loop:
  max(rho) < 0.95 (--rho-threshold) -> do nothing (heuristic 'idle'), or reconnect lines / revert substations to bus 1 when
  possible (heuristic 'reconnect', taken from the checkpoint's args); otherwise the policy acts (argmax, as in
  RL2Grid's eval).
With --topk k > 0 (novelty direction N1 prototype) the policy instead proposes its k highest-scoring actions,
each is checked with obs.simulate(), and the one with the lowest simulated max(rho) is played
(k = 0: pure policy, no simulation; k = size of the action list: greedy restricted to the policy's ranking).

The episode runs on a plain grid2op env with RL2Grid's parameters (RL2Grid's GymEnv drops forecasts, so
simulate() would fail there); RL2Grid's env is only used to convert observations and index actions.

Observation normalization: if the checkpoint stores the training envs' NormalizeObservation stats
(our --snapshot-freq patch, or bc_pretrain.py), they are merged and frozen and chronics can run in parallel;
otherwise they are re-estimated online, first warmed up on a few val chronics, and chronics run sequentially.

Usage:
  python evaluate.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits/bus14.json --subset test [--topk 5]
"""
import argparse
import json
import os
import sys
import time
import warnings
import zlib
from multiprocessing import Pool
from types import SimpleNamespace

import numpy as np

warnings.filterwarnings("ignore")
RL2GRID = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid")
sys.path.insert(0, RL2GRID)

import torch as th  # noqa: E402
from gymnasium.wrappers.normalize import RunningMeanStd  # noqa: E402

from alg.ppo.agent import Agent  # noqa: E402
from baselines import make_env  # noqa: E402
from env.utils import auxiliary_make_env, load_config  # noqa: E402

RHO_SAFETY_THRESHOLD = 0.95  # same as RL2Grid's idle heuristic
NORM_EPS = 1e-8  # gymnasium 0.29 NormalizeObservation epsilon

POLICY = None  # one per worker process


class Policy:
    def __init__(self, ckpt_path, topk, stop_rho=0.0, rho_threshold=None):
        th.set_num_threads(1)
        ckpt = th.load(ckpt_path, map_location="cpu", weights_only=False)
        self.args = ckpt["args"]
        self.global_step = ckpt["global_step"]
        self.topk = topk
        self.stop_rho = stop_rho
        self.rho_threshold = rho_threshold or getattr(self.args, "heuristic_threshold", RHO_SAFETY_THRESHOLD)
        assert self.args.action_type == "topology", "only discrete topology checkpoints are supported"
        self.args.split_file = ""  # we pick chronics ourselves
        action_file = getattr(self.args, "action_file", "")
        if action_file and not os.path.exists(action_file):  # checkpoint trained on another machine
            self.args.action_file = os.path.join(os.path.dirname(RL2GRID), "data", os.path.basename(action_file))
        self.gym_env, _ = auxiliary_make_env(self.args)  # keep a reference: GymEnv closes its env on GC
        genv = self.gym_env.unwrapped
        self.obs_space, act_space = genv.observation_space, genv.action_space
        self.env = make_env(load_config(self.args.env_config_path)["environments"][self.args.env_id]["grid2op_id"])
        self.actions = [self.env.action_space.from_vect(a.to_vect()) for a in act_space.converter.all_actions]
        spaces = SimpleNamespace(single_observation_space=self.obs_space, single_action_space=act_space)
        self.agent = Agent(spaces, self.args, continuous_actions=False)
        self.agent.actor.load_state_dict(ckpt["actor"])
        self.agent.eval()
        self.rms = RunningMeanStd(shape=self.obs_space.shape)
        self.frozen = bool(ckpt.get("obs_rms"))
        if self.frozen:
            merge_rms(self.rms, ckpt["obs_rms"])

    def act(self, obs):
        """Return (grid2op action, number of simulate() calls)."""
        x = self.obs_space.to_gym(obs).astype(np.float64)
        if not self.frozen:
            self.rms.update(x[None])
        x = (x - self.rms.mean) / np.sqrt(self.rms.var + NORM_EPS)
        with th.no_grad():
            logits = self.agent.actor(th.as_tensor(x, dtype=th.float32)).numpy()
        ranked = np.argsort(-logits)
        if self.topk == 0:
            return self.actions[ranked[0]], 0
        best, best_rho, n_sim = ranked[0], np.inf, 0
        for i in ranked[: self.topk]:
            sim_obs, _, sim_done, sim_info = obs.simulate(self.actions[i])
            n_sim += 1
            if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                continue
            m = float(sim_obs.rho.max())
            if m < best_rho:
                best, best_rho = i, m
            if m < self.stop_rho:  # early stop: first action in policy order that is safe enough
                break
        return self.actions[best], n_sim


def merge_rms(rms, stats):
    """Pool the (mean, var, count) of several NormalizeObservation wrappers into rms."""
    counts = np.array([c for _, _, c in stats], dtype=np.float64)
    means = np.stack([m for m, _, _ in stats])
    variances = np.stack([v for _, v, _ in stats])
    w = (counts / counts.sum())[:, None]
    rms.mean = (w * means).sum(0)
    rms.var = (w * (variances + (means - rms.mean) ** 2)).sum(0)
    rms.count = counts.sum()


def reco_and_revert_actions(obs, env):
    """Same action list as RL2Grid's GridOpRecoAndRevertBus (heuristic_type 'reconnect') in a safe state:
    reconnect every line out of cooldown, then reset to bus 1 every changed substation out of cooldown."""
    actions = [env.action_space({"set_line_status": [(int(i), 1)]})
               for i in np.where(~obs.line_status & (obs.time_before_cooldown_line == 0))[0]]
    changed = np.array([np.count_nonzero(b > 1) for b in np.split(obs.topo_vect, np.cumsum(obs.sub_info[:-1]))])
    revertable = changed[(obs.time_before_cooldown_sub == 0) & (changed > 0)]
    if revertable.size > 0:  # replicates RL2Grid's (odd) ordering exactly
        unique_subs, counts = np.unique(revertable, return_counts=True)
        order = dict(zip(unique_subs, np.argsort(counts)[::-1]))
        idxs = np.where(np.in1d(changed, unique_subs))[0]
        idxs = idxs[np.argsort([order[c] for c in changed[idxs]])]
        actions += [env.action_space({"set_bus": {"substations_id": [(int(s), np.ones(obs.sub_info[s], dtype=int))]}})
                    for s in idxs]
    return actions


def run_chronic(policy, name):
    env = policy.env
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))  # same opponent seeds as baselines.py
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    noop = env.action_space({})
    reco = policy.args.heuristic_type == "reconnect"
    queue = []  # pending heuristic actions (RL2Grid plays a whole list before recomputing it)
    steps = n_decisions = n_actions = n_overload = n_sim = 0
    t0 = time.perf_counter()
    done = False
    while not done:
        act = noop
        if obs.rho.max() >= policy.rho_threshold:
            queue = []
            act, k = policy.act(obs)
            n_sim += k
            n_decisions += 1
            n_actions += int(act != noop)
        elif reco:
            if not queue:
                queue = reco_and_revert_actions(obs, env)
            if queue:
                act = queue.pop(0)
        obs, _, done, _ = env.step(act)
        if not done:
            steps += 1
            n_overload += int((obs.rho > 1.0).any())
    return {"chronic": name, "steps": steps, "max_steps": max_steps, "survival": steps / max_steps,
            "n_decisions": n_decisions, "n_actions": n_actions, "n_overload_steps": n_overload,
            "n_simulate": n_sim, "seconds": round(time.perf_counter() - t0, 2)}


def init_worker(ckpt, topk, stop_rho, rho_threshold):
    global POLICY
    warnings.filterwarnings("ignore")
    POLICY = Policy(ckpt, topk, stop_rho, rho_threshold)


def run_in_worker(name):
    return run_chronic(POLICY, name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--limit", type=int, default=0, help="evaluate only the first N chronics (0 = all)")
    ap.add_argument("--topk", type=int, default=0, help="simulate the policy's top-k actions and play the safest (0 = pure policy)")
    ap.add_argument("--stop-rho", type=float, default=0.0,
                    help="with --topk: stop simulating at the first action (in policy order) whose simulated max rho is below this")
    ap.add_argument("--rho-threshold", type=float, default=None,
                    help="the policy acts when max rho >= this (default: the checkpoint's --heuristic-threshold, else 0.95)")
    ap.add_argument("--warmup", type=int, default=5, help="val chronics used to warm up obs normalization")
    ap.add_argument("--workers", type=int, default=8, help="parallel chronics (only with stored obs statistics)")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    policy = Policy(args.ckpt, args.topk, args.stop_rho, args.rho_threshold)
    split = json.load(open(args.split))
    names = split[args.subset][: args.limit or None]
    t0 = time.perf_counter()
    if policy.frozen and args.workers > 1:
        with Pool(args.workers, initializer=init_worker, initargs=(args.ckpt, args.topk, args.stop_rho, args.rho_threshold)) as pool:
            results = pool.map(run_in_worker, names, chunksize=1)
    else:
        for name in split["val"][: args.warmup]:
            run_chronic(policy, name)
        results = []
        for i, name in enumerate(names):
            results.append(run_chronic(policy, name))
            print(f"[{i + 1}/{len(names)}] {name}: survival {results[-1]['survival']:.3f}", flush=True)

    surv = np.array([r["survival"] for r in results])
    summary = {
        "agent": "ppo",
        "ckpt": os.path.basename(args.ckpt),
        "global_step": policy.global_step,
        "heuristic": policy.args.heuristic_type,
        "obs_norm": "checkpoint" if policy.frozen else f"online (warmup {args.warmup})",
        "topk": args.topk,
        "stop_rho": args.stop_rho,
        "rho_threshold": policy.rho_threshold,
        "env": split["env"],
        "subset": args.subset,
        "n_chronics": len(results),
        "mean_survival": float(surv.mean()),
        "ci95": float(1.96 * surv.std(ddof=1) / np.sqrt(len(surv))) if len(surv) > 1 else 0.0,
        "full_completion_rate": float((surv >= 0.999).mean()),
        "mean_overload_steps": float(np.mean([r["n_overload_steps"] for r in results])),
        "mean_actions": float(np.mean([r["n_actions"] for r in results])),
        "mean_decisions": float(np.mean([r["n_decisions"] for r in results])),
        "mean_simulate_per_step": float(sum(r["n_simulate"] for r in results) / max(1, sum(r["steps"] for r in results))),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }
    print(json.dumps(summary, indent=1))
    suffix = (f"_top{args.topk}" if args.topk else "") + (f"_stop{args.stop_rho:g}" if args.stop_rho else "") \
        + (f"_thr{args.rho_threshold:g}" if args.rho_threshold else "")
    out = args.out or f"../results/ppo_{os.path.basename(args.ckpt).removesuffix('.tar')}{suffix}_{args.subset}.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
