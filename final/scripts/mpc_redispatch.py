"""Model predictive control (MPC) of generator redispatch, with the ramp limits as constraints.

Why: the generators can only change their output a little per step (ramp), so redispatch works when it starts early
and stays small (experiments.md E19: bus118 +0.23 at threshold 0.85 vs +0.05 at 0.95), and one-shot moves that ignore
the next steps fail (E23: curtailment). The greedy redispatch (baselines.greedy_redispatch) only looks one step ahead.

At each call:
  1. forecast the max-rho trajectory without action for `horizon` steps: the next step from obs.simulate (the env's
     forecast), then each line's recent trend (least-squares slope over `trend_window` steps) extrapolated;
  2. linearize: simulate a small redispatch of each dispatchable generator -> sensitivity S[line, gen] of rho;
  3. solve a linear program over the horizon: d[g, t] = extra target dispatch at step t (d[g, 0] = 0),
       |d[g, t] - d[g, t-1]| <= ramp[g],  pmin <= p[g] + d[g, t] <= pmax,  sum_g d[g, t] = 0,
       rho_forecast[l, t] + S[l] . d[:, t] <= target + slack[l, t],  slack >= 0,
     minimizing  big * sum(slack) + cost_weight * sum_t sum_g price[g] * |target_dispatch[g] + d[g, t]|,
     so the total redispatch is pulled back to zero when it is not needed (gradually, within the ramps);
     with objective="move" the cost is on the moves |d[g, t] - d[g, t-1]| instead: no pull back, the controller only
     moves (early and little) when an overload is predicted;
  4. play d[:, 1] (the first step) if it is not worse than doing nothing in the simulator.
"""
import numpy as np
from scipy.optimize import linprog

BIG = 1e3


class MPCRedispatch:
    def __init__(self, env, horizon=6, trend_window=6, target=0.9, cost_weight=1e-3, min_move=0.5, watch_rho=0.6,
                 objective="total"):
        self.env = env
        self.horizon, self.trend_window, self.target = horizon, trend_window, target
        self.cost_weight, self.min_move, self.watch_rho = cost_weight, min_move, watch_rho
        self.objective = objective  # "total": pull the redispatch back to zero; "move": only penalize changes
        self.gens = np.flatnonzero(env.gen_redispatchable)
        price = np.asarray(env.gen_cost_per_MW, dtype=float)[self.gens]
        self.price = price / max(price.max(), 1e-6)
        self.history = []

    def reset(self):
        self.history = []

    def observe(self, obs):
        """Call once per step with the current observation (for the trend)."""
        self.history.append(obs.rho.copy())
        self.history = self.history[-self.trend_window:]

    def forecast(self, obs):
        """(horizon x n_line) rho without action; also returns the number of simulations."""
        sim_obs, _, done, info = obs.simulate(self.env.action_space({}))
        nxt = obs.rho if done or info.get("exception") else sim_obs.rho
        if len(self.history) >= 3:
            h = np.array(self.history)
            t = np.arange(len(h)) - (len(h) - 1) / 2
            slope = (t[:, None] * (h - h.mean(0))).sum(0) / (t ** 2).sum()
        else:
            slope = np.zeros_like(obs.rho)
        steps = np.arange(self.horizon)[:, None]
        return np.clip(nxt[None, :] + steps * slope[None, :], 0, None), 1

    def sensitivity(self, obs, base):
        """S[line, gen]: change of rho per MW of extra target dispatch (numerical, in the AC simulator)."""
        env, S, n_sim = self.env, np.zeros((len(obs.rho), len(self.gens))), 0
        for j, g in enumerate(self.gens):
            up = min(env.gen_max_ramp_up[g], env.gen_pmax[g] - obs.gen_p[g])
            down = min(env.gen_max_ramp_down[g], obs.gen_p[g] - env.gen_pmin[g])
            delta = 0.5 * up if up >= down else -0.5 * down
            if abs(delta) < 0.5:
                continue
            sim_obs, _, done, info = obs.simulate(env.action_space({"redispatch": [(int(g), float(delta))]}))
            n_sim += 1
            if done or info.get("exception"):
                continue
            S[:, j] = (sim_obs.rho - base) / delta
        return S, n_sim

    def plan(self, obs):
        """Return (redispatch action or None, number of simulations, predicted overload without action)."""
        env = self.env
        rho_f, n_sim = self.forecast(obs)
        lines = np.flatnonzero(rho_f.max(0) >= self.watch_rho)
        if lines.size == 0:
            return None, n_sim, 0.0
        base, _, done, info = obs.simulate(env.action_space({}))
        if done or info.get("exception"):
            return None, n_sim + 1, np.inf
        S, k = self.sensitivity(obs, base.rho)
        n_sim += 1 + k
        G, H, L = len(self.gens), self.horizon, lines.size
        # variables: d[G*H], u[G*H] (|target + d|), slack[L*H]
        nd, nu, ns = G * H, G * H, L * H
        n = nd + nu + ns
        di = lambda g, t: g * H + t
        c = np.zeros(n)
        td = np.asarray(obs.target_dispatch, dtype=float)[self.gens]
        for g in range(G):
            for t in range(H):
                c[nd + di(g, t)] = self.cost_weight * self.price[g]
        c[nd + nu:] = BIG
        A, b, Aeq, beq = [], [], [], []
        ramp_up = env.gen_max_ramp_up[self.gens]
        ramp_down = env.gen_max_ramp_down[self.gens]
        p = obs.gen_p[self.gens]
        pmin, pmax = env.gen_pmin[self.gens], env.gen_pmax[self.gens]
        bounds = [(float(pmin[g] - p[g]), float(pmax[g] - p[g])) for g in range(G) for _ in range(H)]
        bounds += [(0, None)] * (nu + ns)
        for g in range(G):
            for t in range(H):
                row = np.zeros(n); row[di(g, t)] = 1  # ramp: d[t] - d[t-1] <= ramp_up, >= -ramp_down
                if t > 0:
                    row[di(g, t - 1)] = -1
                A.append(row); b.append(ramp_up[g])
                A.append(-row); b.append(ramp_down[g])
                if self.objective == "move":  # u >= |d[t] - d[t-1]|
                    row = np.zeros(n); row[di(g, t)] = 1; row[nd + di(g, t)] = -1
                    if t > 0:
                        row[di(g, t - 1)] = -1
                    A.append(row); b.append(0.0)
                    row = -row; row[nd + di(g, t)] = -1
                    A.append(row); b.append(0.0)
                    continue
                row = np.zeros(n); row[di(g, t)] = 1; row[nd + di(g, t)] = -1  # u >= +(td + d)
                A.append(row); b.append(-td[g])
                row = np.zeros(n); row[di(g, t)] = -1; row[nd + di(g, t)] = -1  # u >= -(td + d)
                A.append(row); b.append(td[g])
        for t in range(H):
            row = np.zeros(n)
            for g in range(G):
                row[di(g, t)] = 1
            Aeq.append(row); beq.append(0.0)
            for i, l in enumerate(lines):
                row = np.zeros(n)
                for g in range(G):
                    row[di(g, t)] = S[l, g]
                row[nd + nu + i * H + t] = -1
                A.append(row); b.append(self.target - rho_f[t, l])
        res = linprog(c, A_ub=np.array(A), b_ub=np.array(b), A_eq=np.array(Aeq), b_eq=np.array(beq),
                      bounds=bounds, method="highs")
        overload = float(np.clip(rho_f[:, lines] - self.target, 0, None).sum())
        if res.status != 0:
            return None, n_sim, overload
        d1 = res.x[[di(g, 0) for g in range(G)]]
        moves = [(int(self.gens[g]), float(d1[g])) for g in range(G) if abs(d1[g]) >= self.min_move]
        if not moves:
            return None, n_sim, overload
        act = env.action_space({"redispatch": moves})
        sim_obs, _, done, info = obs.simulate(act)
        n_sim += 1
        if done or info.get("exception") or info.get("is_illegal", False) or sim_obs.rho.max() > base.rho.max() + 0.02:
            return None, n_sim, overload
        return act, n_sim, overload
