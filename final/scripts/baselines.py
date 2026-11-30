"""Evaluate non-learning baselines on a fixed chronic split.

Agents
  donothing : never acts
  reconnect : reconnects a disconnected line as soon as its cooldown allows
  greedy    : reconnect when safe; when max(rho) >= threshold, simulate every action
              in the RL2Grid action list and play the one with the lowest max(rho)
  n1greedy  : greedy, plus a preventive check every --n1-period safe steps: simulate the loss
              of each line the opponent can attack; if some loss overloads or splits the grid,
              play the action with the best worst-case max(rho) over those losses

Env parameters match RL2Grid (MAX_SUB_CHANGED = MAX_LINE_STATUS_CHANGED = 1).

Usage:
  python baselines.py --agent greedy --split ../splits/bus14.json --subset test \
      --action-file ../RL2Grid/env/action_spaces/bus14_action_space.npy --n-actions 50 --workers 16
"""
import argparse, json, os, time, warnings, zlib
from multiprocessing import Pool

import numpy as np

warnings.filterwarnings("ignore")

ARGS = None
ENV = None
ACTIONS = None
ATTACKABLE = []  # line ids the opponent may attack (empty if the env has no opponent)
DIVERGED_RHO = 10.0  # worst-case score given to a contingency that ends the episode


def make_env(env_name):
    import grid2op
    from lightsim2grid import LightSimBackend
    env = grid2op.make(env_name, backend=LightSimBackend())
    p = env.parameters
    p.MAX_LINE_STATUS_CHANGED = 1
    p.MAX_SUB_CHANGED = 1
    env.change_parameters(p)
    return env


def init_worker(args, env_name):
    global ARGS, ENV, ACTIONS, ATTACKABLE
    warnings.filterwarnings("ignore")
    ARGS, ENV = args, make_env(env_name)
    ACTIONS = []
    if args.agent in ("greedy", "n1greedy"):
        vects = np.load(args.action_file, allow_pickle=True)[: args.n_actions]
        ACTIONS = [ENV.action_space.from_vect(v) for v in vects]
    names = (ENV.get_kwargs().get("kwargs_opponent") or {}).get("lines_attacked", [])
    ATTACKABLE = [int(np.flatnonzero(ENV.name_line == n)[0]) for n in names]


def reconnect_action(obs, env):
    """Return an action reconnecting one disconnected line whose cooldown is over, or None."""
    can = (~obs.line_status) & (obs.time_before_cooldown_line == 0)
    ids = np.flatnonzero(can)
    if len(ids) == 0:
        return None
    return env.action_space({"set_line_status": [(int(ids[0]), +1)]})


def greedy_action(obs, env):
    """Simulate all candidate actions, return (best_action, n_simulate_calls)."""
    noop = env.action_space({})
    best, best_rho, n_sim = noop, np.inf, 0
    for act in [noop] + ACTIONS:
        sim_obs, _, sim_done, sim_info = obs.simulate(act)
        n_sim += 1
        if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
            continue
        m = float(sim_obs.rho.max())
        if m < best_rho:
            best, best_rho = act, m
    return best, n_sim


def worst_case_rho(obs, env, act):
    """Worst max(rho) over losing each connected attackable line after `act`; returns (score, n_sim).

    Returns inf if `act` itself is illegal or ends the episode.
    """
    sim_obs, _, sim_done, sim_info = obs.simulate(act)
    n_sim = 1
    if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
        return np.inf, n_sim
    worst = float(sim_obs.rho.max())
    for line in ATTACKABLE:
        if not obs.line_status[line]:
            continue
        cont = act + env.action_space({"set_line_status": [(line, -1)]})
        c_obs, _, c_done, c_info = obs.simulate(cont)
        n_sim += 1
        if c_info.get("is_illegal", False):
            continue  # cannot test this contingency together with act (e.g. line cooldown)
        worst = max(worst, DIVERGED_RHO if c_done else float(c_obs.rho.max()))
    return worst, n_sim


def preventive_action(obs, env):
    """If the grid is not N-1 secure w.r.t. attackable lines, return the most secure action."""
    noop = env.action_space({})
    base, n_sim = worst_case_rho(obs, env, noop)
    if base <= 1.0:
        return noop, n_sim
    best, best_score = noop, base
    for act in ACTIONS:
        score, k = worst_case_rho(obs, env, act)
        n_sim += k
        if score < best_score - 0.02:  # require a clear improvement before touching the grid
            best, best_score = act, score
    return best, n_sim


def run_chronic(name):
    env = ENV
    env.set_id(name)
    env.seed(zlib.crc32(name.encode()) % (2**31))  # reproducible opponent attacks per chronic
    obs = env.reset()
    max_steps = env.chronics_handler.max_timestep()
    noop = env.action_space({})
    steps = n_actions = n_overload = n_sim = 0
    t0 = time.perf_counter()
    done = False
    while not done:
        act = noop
        if ARGS.agent in ("reconnect", "greedy", "n1greedy"):
            reco = reconnect_action(obs, env)
            if reco is not None:
                act = reco
        if ARGS.agent in ("greedy", "n1greedy") and obs.rho.max() >= ARGS.threshold:
            act, k = greedy_action(obs, env)
            n_sim += k
        elif ARGS.agent == "n1greedy" and act == noop and steps % ARGS.n1_period == 0:
            act, k = preventive_action(obs, env)
            n_sim += k
        if act != noop:
            n_actions += 1
        obs, _, done, info = env.step(act)
        if not done:
            steps += 1
            n_overload += int((obs.rho > 1.0).any())
    return {
        "chronic": name,
        "steps": steps,
        "max_steps": max_steps,
        "survival": steps / max_steps,
        "n_actions": n_actions,
        "n_overload_steps": n_overload,
        "n_simulate": n_sim,
        "seconds": round(time.perf_counter() - t0, 2),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", choices=["donothing", "reconnect", "greedy", "n1greedy"], required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--limit", type=int, default=0, help="evaluate only the first N chronics (0 = all)")
    ap.add_argument("--action-file", default="")
    ap.add_argument("--n-actions", type=int, default=50)
    ap.add_argument("--threshold", type=float, default=0.95)
    ap.add_argument("--n1-period", type=int, default=12, help="n1greedy: steps between preventive checks")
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
        "agent": args.agent,
        "env": split["env"],
        "subset": args.subset,
        "n_chronics": len(results),
        "n_actions_in_set": args.n_actions if args.agent in ("greedy", "n1greedy") else 0,
        "n1_period": args.n1_period if args.agent == "n1greedy" else None,
        "mean_survival": float(surv.mean()),
        "ci95": float(1.96 * surv.std(ddof=1) / np.sqrt(len(surv))) if len(surv) > 1 else 0.0,
        "full_completion_rate": float((surv >= 0.999).mean()),
        "mean_overload_steps": float(np.mean([r["n_overload_steps"] for r in results])),
        "mean_actions": float(np.mean([r["n_actions"] for r in results])),
        "mean_simulate_per_step": float(sum(r["n_simulate"] for r in results) / max(1, sum(r["steps"] for r in results))),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }
    print(json.dumps(summary, indent=1))
    out = args.out or f"../results/baseline_{args.agent}_{os.path.basename(args.split).split(chr(46))[0]}_{args.subset}.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
