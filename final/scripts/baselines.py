"""Evaluate non-learning baselines on a fixed chronic split.

Agents
  donothing : never acts
  reconnect : reconnects a disconnected line as soon as its cooldown allows
  greedy    : reconnect when safe; when max(rho) >= threshold, simulate every action
              in the RL2Grid action list and play the one with the lowest max(rho)
              (--redispatch K: if that is still >= threshold, add up to K greedy redispatch moves)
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
    if ARGS.redispatch and best_rho >= ARGS.threshold:
        best, best_rho, k, _ = greedy_redispatch(obs, env, best, best_rho, ARGS.threshold, ARGS.redispatch)
        n_sim += k
    return best, n_sim


def sim_max_rho(obs, act):
    """(simulated max rho of act, number of simulations); a game over or an illegal action counts as infinity."""
    sim_obs, _, sim_done, sim_info = obs.simulate(act)
    if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
        return np.inf, 1
    return float(sim_obs.rho.max()), 1


def _greedy_moves(obs, act, rho, stop, rounds, moves, score):
    """Greedy: up to `rounds` rounds, each adds to act the move (from moves: generator id -> candidate actions) with
    the lowest score, if it improves on the current one; at most one move per generator; stops below `stop`.
    Returns (action, score, number of simulations, number of moves added)."""
    score = score or (lambda a: sim_max_rho(obs, a))
    n_sim, moved = 0, set()
    for _ in range(rounds):
        best = None
        for g, cands in moves.items():
            if g in moved:
                continue
            for c in cands:
                cand = act + c
                m, k = score(cand)
                n_sim += k
                if m < rho - 1e-4 and (best is None or m < best[1]):
                    best = (cand, m, g)
        if best is None:
            break
        act, rho, g = best
        moved.add(g)
        if rho < stop:
            break
    return act, rho, n_sim, len(moved)


def greedy_redispatch(obs, env, act, rho, stop, rounds, fractions=(1.0, 0.5), score=None):
    """Greedy redispatch on top of act: up to `rounds` rounds, each adds the single generator move (up or down by a
    fraction of its ramp, within its limits) that lowers the score the most (default: simulated max rho); stops
    once below `stop`. Returns (action, score, number of simulations, number of moves added)."""
    moves = {}
    for g in np.flatnonzero(env.gen_redispatchable):
        # room left for the target dispatch (redispatch is a change of target_dispatch)
        up = min(env.gen_max_ramp_up[g], env.gen_pmax[g] - obs.gen_p[g])
        down = min(env.gen_max_ramp_down[g], obs.gen_p[g] - env.gen_pmin[g])
        moves[int(g)] = [env.action_space({"redispatch": [(int(g), float(d))]})
                         for frac in fractions for d in (frac * up, -frac * down) if abs(d) >= 1e-3]
    return _greedy_moves(obs, act, rho, stop, rounds, moves, score)


def greedy_curtail(obs, env, act, rho, stop, rounds, fractions=(0.25, 0.5), margin_share=0.5):
    """Greedy curtailment on top of act: up to `rounds` rounds, each lowers the output of one producing renewable
    generator (the move that lowers the simulated max rho the most). Needs an env with curtailment (l2rpn_icaps_2021).

    The curtailed power must be made up by the dispatchable generators within one step, and Grid2Op ends the episode if
    their ramps cannot (InvalidRedispatching; obs.simulate does not always catch it, experiments.md E23). So each cut is
    a fraction of `margin_share` times their remaining upward room (min(ramp up, pmax - p), summed), and the total cut
    of all rounds stays within that share. Returns (action, simulated max rho, number of simulations, moves added)."""
    if not env.action_space.supports_type("curtail"):
        return act, rho, 0, 0
    disp = env.gen_redispatchable
    room = float(np.sum(np.minimum(env.gen_max_ramp_up[disp], env.gen_pmax[disp] - obs.gen_p[disp]).clip(min=0)))
    budget = margin_share * room
    if budget < 1.0:
        return act, rho, 0, 0
    moves = {}
    for g in np.flatnonzero(env.gen_renewable & (obs.gen_p > 1.0)):
        moves[int(g)] = []
        for frac in fractions:
            cut = min(frac * budget, obs.gen_p[g])
            if cut >= 1.0:
                ratio = max(0.0, float(obs.gen_p[g] - cut) / float(env.gen_pmax[g]))
                moves[int(g)].append(env.action_space({"curtail": [(int(g), ratio)]}))
    # rounds share the budget: with the fractions above, two rounds use at most the whole share
    return _greedy_moves(obs, act, rho, stop, min(rounds, 2), moves, None)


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
    ap.add_argument("--redispatch", type=int, default=0, help="greedy: add up to n redispatch moves if no action is safe")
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
        "redispatch": args.redispatch,
        "mean_survival": float(surv.mean()),
        "ci95": float(1.96 * surv.std(ddof=1) / np.sqrt(len(surv))) if len(surv) > 1 else 0.0,
        "full_completion_rate": float((surv >= 0.999).mean()),
        "mean_overload_steps": float(np.mean([r["n_overload_steps"] for r in results])),
        "mean_actions": float(np.mean([r["n_actions"] for r in results])),
        "mean_simulate_per_step": float(sum(r["n_simulate"] for r in results) / max(1, sum(r["steps"] for r in results))),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }
    print(json.dumps(summary, indent=1))
    agent = args.agent + (f"_rd{args.redispatch}" if args.redispatch else "")
    out = args.out or f"../results/baseline_{agent}_{os.path.basename(args.split).removesuffix('.json')}_{args.subset}.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
