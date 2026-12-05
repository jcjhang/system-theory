"""MILP baseline: optimal bus splitting of one substation under a DC power flow model.

When max(rho) >= threshold, for every substation that may be changed (out of cooldown, >= 4 connected elements)
we solve a small mixed-integer linear program (scipy.optimize.milp / HiGHS):

  variables   z_e in {0, 1}   bus of each connected element of the substation (0 -> bus 1, 1 -> bus 2)
              theta_n         voltage angle of each node (substation x bus)
              f_l             DC active flow of each connected line
  minimize    u  (max loading)  + eps * (number of elements moved)
  subject to  f_l = b_l (theta_from - theta_to)              lines away from the substation
              same, with big-M switching on z_e               lines ending at the substation
              node balance (gen - load = net outflow)         every node; the substation's two buses through a
                                                              disaggregation of each element's outflow (big-M on z_e)
              |f_l + offset_l| <= u * S_max_l                 offset_l = AC flow - DC flow of the current topology
              a bus that holds a load / generator keeps >= 1 line (no isolated injection)

This is the classic optimal transmission switching / bus splitting formulation, simplified to one substation at a
time (grid2op allows one substation change per step). The best few configurations (lowest u) are then checked with
the AC simulator (obs.simulate) together with do-nothing, and the safest one is played.
The control loop is the one of evaluate.py (same threshold, same reconnect heuristic, same opponent seeds),
so the result is directly comparable with the expert and the RL agents.

Usage:
  python milp_baseline.py --split ../splits/bus36-MO-v0.json --subset test --threshold 0.85 --n-verify 3 --workers 8
"""
import argparse
import json
import os
import time
import warnings
from multiprocessing import Pool
from types import SimpleNamespace

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix

warnings.filterwarnings("ignore")

from baselines import greedy_redispatch, make_env  # noqa: E402
from evaluate import run_chronic  # noqa: E402

THETA_MAX = 1.0  # rad, bound on node angles (big-M for the angle constraints)
EPS_MOVE = 1e-3  # small cost per moved element: prefer the smallest change among equally good configurations
MIN_ELEMENTS = 4  # substations with fewer connected elements have no useful split

POLICY = None


class MILPPolicy:
    def __init__(self, env_name, threshold, n_verify, time_limit, env=None, min_lines=1, move_cost=EPS_MOVE, redispatch=0):
        self.env = env if env is not None else make_env(env_name)
        self.args = SimpleNamespace(heuristic_type="reconnect")  # read by evaluate.run_chronic
        self.rho_threshold = threshold
        self.n_verify = n_verify
        self.time_limit = time_limit
        grid = self.env.backend._grid  # LightSim: grid2op lines = lightsim lines, then transformers
        x = np.array([l.x_pu for l in grid.get_lines()] + [t.x_pu for t in grid.get_trafos()])
        assert len(x) == self.env.n_line
        self.b = 1.0 / x
        self.noop = self.env.action_space({})
        self.min_lines = min_lines  # lines each used bus of the split substation must keep
        self.move_cost = move_cost  # objective cost per element moved to the other bus
        self.redispatch = redispatch  # greedy redispatch moves added if no configuration is safe (baselines.py)
        self.n_milp = 0
        self.milp_seconds = 0.0

    # ---------------------------------------------------------------- model
    def _network(self, obs):
        """Current topology as (node of each line end, node of each injection, connected lines)."""
        n_sub = obs.n_sub
        tv = obs.topo_vect

        def node(sub, pos):
            return sub + (tv[pos] - 1) * n_sub if tv[pos] > 0 else -1

        line_or = np.array([node(s, p) for s, p in zip(obs.line_or_to_subid, obs.line_or_pos_topo_vect)])
        line_ex = np.array([node(s, p) for s, p in zip(obs.line_ex_to_subid, obs.line_ex_pos_topo_vect)])
        lines = np.where(obs.line_status & (line_or >= 0) & (line_ex >= 0))[0]
        inj = np.zeros(2 * n_sub)  # net injection (gen - load) per node, MW
        for s, p, v in zip(obs.load_to_subid, obs.load_pos_topo_vect, obs.load_p):
            if tv[p] > 0:
                inj[node(s, p)] -= v
        for s, p, v in zip(obs.gen_to_subid, obs.gen_pos_topo_vect, obs.gen_p):
            if tv[p] > 0:
                inj[node(s, p)] += v
        return line_or, line_ex, lines, inj

    def _solve(self, obs, sub=None, offset=None):
        """DC model; with sub=None the topology is fixed (LP), otherwise the buses of `sub` are free (MILP).
        Returns (max loading u, flows of the connected lines, bus of each element of sub or None) or None."""
        n_sub = obs.n_sub
        line_or, line_ex, lines, inj = self._network(obs)
        s_max = np.sqrt(3) * obs.v_or * self.env.get_thermal_limit() / 1000.0  # MVA
        s_max = np.where(s_max > 1e-3, s_max, 1e3)

        # elements of the free substation: ("line", line id, +1 origin / -1 extremity) or ("inj", outflow MW)
        elems, z_cur = [], []
        if sub is not None:
            conn = obs.get_obj_connect_to(substation_id=sub)
            for lid in conn["lines_or_id"]:
                if lid in lines:
                    elems.append(("line", lid, 1)); z_cur.append(obs.topo_vect[obs.line_or_pos_topo_vect[lid]] - 1)
            for lid in conn["lines_ex_id"]:
                if lid in lines:
                    elems.append(("line", lid, -1)); z_cur.append(obs.topo_vect[obs.line_ex_pos_topo_vect[lid]] - 1)
            for i in conn["loads_id"]:
                if obs.topo_vect[obs.load_pos_topo_vect[i]] > 0:
                    elems.append(("inj", ("load", i), obs.load_p[i])); z_cur.append(obs.topo_vect[obs.load_pos_topo_vect[i]] - 1)
            for i in conn["generators_id"]:
                if obs.topo_vect[obs.gen_pos_topo_vect[i]] > 0:
                    elems.append(("inj", ("gen", i), -obs.gen_p[i])); z_cur.append(obs.topo_vect[obs.gen_pos_topo_vect[i]] - 1)
            if not any(e[0] == "line" for e in elems):
                return None
        n_e = len(elems)
        z_cur = np.array(z_cur, dtype=float)
        if n_e and z_cur[0] == 1:  # bus 1 / bus 2 are symmetric: express the current state with element 0 on bus 1
            z_cur = 1 - z_cur
        sub_nodes = {sub, sub + n_sub} if sub is not None else set()

        # reference node: the largest generator not in the free substation
        gen_nodes = [sub_ + (obs.topo_vect[p] - 1) * n_sub for sub_, p in zip(obs.gen_to_subid, obs.gen_pos_topo_vect)
                     if obs.topo_vect[p] > 0]
        cand = [(obs.gen_p[i], n) for i, n in enumerate(gen_nodes) if n not in sub_nodes]
        if not cand:
            return None
        ref = max(cand)[1]

        # variable layout
        n_th, n_f = 2 * n_sub, len(lines)
        i_th, i_f = 0, 2 * n_sub
        i_slack, i_u = i_f + n_f, i_f + n_f + 1
        i_z = i_u + 1
        i_c1, i_c2 = i_z + n_e, i_z + 2 * n_e
        n_var = i_z + 3 * n_e
        fpos = {lid: k for k, lid in enumerate(lines)}
        sub_line_end = {e[1] for e in elems if e[0] == "line"}

        rows, lo, hi = [], [], []
        A = lil_matrix((4 * n_f + 2 * n_th + 8 * n_e + 4, n_var))

        def add(coefs, l, h):
            r = len(lo)
            for j, v in coefs:
                A[r, j] += v
            lo.append(l); hi.append(h)

        big_c = float(np.abs(inj).sum() + 10 * s_max.max())
        # line flow equations
        for k, lid in enumerate(lines):
            b, o, e = self.b[lid], line_or[lid], line_ex[lid]
            if lid not in sub_line_end:
                add([(i_f + k, 1.0), (i_th + o, -b), (i_th + e, b)], 0.0, 0.0)
        for j, el in enumerate(elems):
            if el[0] != "line":
                continue
            lid, sig = el[1], el[2]
            k, b = fpos[lid], self.b[lid]
            other = line_ex[lid] if sig == 1 else line_or[lid]
            if other in sub_nodes:  # both ends in the free substation: not handled
                return None
            m = 2 * THETA_MAX * b
            for bus_node, on_bus2 in ((sub, False), (sub + n_sub, True)):
                # expr = f - sig*b*theta_bus + sig*b*theta_other, |expr| <= m * (z if bus 1 else 1 - z)
                expr = [(i_f + k, 1.0), (i_th + bus_node, -sig * b), (i_th + other, sig * b)]
                if not on_bus2:
                    add(expr + [(i_z + j, -m)], -np.inf, 0.0)
                    add(expr + [(i_z + j, m)], 0.0, np.inf)
                else:
                    add(expr + [(i_z + j, m)], -np.inf, m)
                    add(expr + [(i_z + j, -m)], -m, np.inf)
        # node balance outside the free substation: sum of outflows - [ref] slack = net injection
        for n in range(2 * n_sub):
            if n in sub_nodes:
                continue
            coefs = [(i_f + k, 1.0) for k, lid in enumerate(lines) if line_or[lid] == n]
            coefs += [(i_f + k, -1.0) for k, lid in enumerate(lines) if line_ex[lid] == n]
            if n == ref:
                coefs.append((i_slack, -1.0))
            if coefs:
                add(coefs, inj[n], inj[n])
        # free substation: outflow of each element split between the two buses
        for j, el in enumerate(elems):
            if el[0] == "line":
                add([(i_c1 + j, 1.0), (i_c2 + j, 1.0), (i_f + fpos[el[1]], -el[2])], 0.0, 0.0)
            else:
                add([(i_c1 + j, 1.0), (i_c2 + j, 1.0)], el[2], el[2])
            add([(i_c1 + j, 1.0), (i_z + j, big_c)], -np.inf, big_c)
            add([(i_c1 + j, -1.0), (i_z + j, big_c)], -np.inf, big_c)
            add([(i_c2 + j, 1.0), (i_z + j, -big_c)], -np.inf, 0.0)
            add([(i_c2 + j, -1.0), (i_z + j, -big_c)], -np.inf, 0.0)
        if n_e:
            add([(i_c1 + j, 1.0) for j in range(n_e)], 0.0, 0.0)
            add([(i_c2 + j, 1.0) for j in range(n_e)], 0.0, 0.0)
            # a bus holding a load / generator keeps at least one line; with min_lines = L, every used bus keeps
            # at least L lines (no radial / dead-end bus, which leaves the grid fragile to the next line loss)
            line_idx = [j for j, el in enumerate(elems) if el[0] == "line"]
            n_l = len(line_idx)
            for j, el in enumerate(elems):
                L = self.min_lines if (self.min_lines > 1 or el[0] == "inj") else 0
                if L == 0:
                    continue
                if L > n_l / 2 and el[0] == "line":
                    L = 1  # cannot split with L lines per bus: the constraint then only forbids isolated injections
                add([(i_z + j, float(L))] + [(i_z + q, -1.0) for q in line_idx], -np.inf, 0.0)
                add([(i_z + q, 1.0) for q in line_idx] + [(i_z + j, -float(L))], -np.inf, n_l - L)
        # loading
        off = offset if offset is not None else np.zeros(obs.n_line)
        for k, lid in enumerate(lines):
            add([(i_f + k, 1.0), (i_u, -s_max[lid])], -np.inf, -off[lid])
            add([(i_f + k, -1.0), (i_u, -s_max[lid])], -np.inf, off[lid])

        A = A[: len(lo)].tocsr()
        c = np.zeros(n_var)
        c[i_u] = 1.0
        c[i_z: i_z + n_e] = self.move_cost * (1 - 2 * z_cur)  # |z - z_cur| up to a constant
        lb = np.full(n_var, -np.inf); ub = np.full(n_var, np.inf)
        lb[i_th: i_th + n_th], ub[i_th: i_th + n_th] = -THETA_MAX, THETA_MAX
        lb[i_th + ref] = ub[i_th + ref] = 0.0
        lb[i_u] = 0.0
        lb[i_z: i_z + n_e], ub[i_z: i_z + n_e] = 0.0, 1.0
        if n_e:
            ub[i_z] = 0.0  # symmetry breaking: element 0 stays on bus 1
        integrality = np.zeros(n_var); integrality[i_z: i_z + n_e] = 1
        res = milp(c, constraints=LinearConstraint(A, lo, hi), bounds=Bounds(lb, ub), integrality=integrality,
                   options={"time_limit": self.time_limit})
        if res.x is None:
            return None
        flows = res.x[i_f: i_f + n_f]
        z = np.round(res.x[i_z: i_z + n_e]).astype(int) if n_e else None
        return res.x[i_u], flows, (elems, z, z_cur)

    # ---------------------------------------------------------------- policy
    def offset(self, obs):
        """AC flow - DC flow of every connected line in the current topology (None if the DC model fails)."""
        base = self._solve(obs)
        if base is None:
            return None
        off = np.zeros(obs.n_line)
        _, _, lines, _ = self._network(obs)
        off[lines] = obs.p_or[lines] - base[1]  # correct the DC model towards the current AC flows
        return off

    def solve_sub(self, obs, sub, offset):
        """Best configuration of one substation: (predicted max loading, grid2op action), or None if the MILP fails,
        the substation cannot change (cooldown, too few elements) or the optimum is the current configuration."""
        if obs.time_before_cooldown_sub[sub] > 0 or obs.sub_info[sub] < MIN_ELEMENTS:
            return None
        t0 = time.perf_counter()
        out = self._solve(obs, int(sub), offset)
        self.n_milp += 1
        self.milp_seconds += time.perf_counter() - t0
        if out is None:
            return None
        u, _, (elems, z, z_cur) = out
        if np.array_equal(z, z_cur):
            return None
        return u, self._to_action(int(sub), elems, z)

    def candidates(self, obs, n):
        """The n best one-substation configurations according to the DC MILP, as grid2op actions."""
        off = self.offset(obs)
        if off is None:
            return []
        cands = [c for c in (self.solve_sub(obs, int(s), off) for s in range(obs.n_sub)) if c is not None]
        cands.sort(key=lambda t: t[0])
        return [a for _, a in cands[:n]]

    def act(self, obs):
        """Return (grid2op action, number of simulate() calls); same interface as evaluate.Policy."""
        best, best_rho, n_sim = self.noop, np.inf, 0
        for act in [self.noop] + self.candidates(obs, self.n_verify):
            sim_obs, _, sim_done, sim_info = obs.simulate(act)
            n_sim += 1
            if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                continue
            m = float(sim_obs.rho.max())
            if m < best_rho:
                best, best_rho = act, m
        if self.redispatch and best_rho >= self.rho_threshold:
            best, best_rho, k, _ = greedy_redispatch(obs, self.env, best, best_rho, self.rho_threshold, self.redispatch)
            n_sim += k
        return best, n_sim

    def _to_action(self, sub, elems, z):
        sb = {"lines_or_id": [], "lines_ex_id": [], "loads_id": [], "generators_id": []}
        for el, zj in zip(elems, z):
            bus = int(zj) + 1
            if el[0] == "line":
                sb["lines_or_id" if el[2] == 1 else "lines_ex_id"].append((int(el[1]), bus))
            else:
                kind, i = el[1]
                sb["loads_id" if kind == "load" else "generators_id"].append((int(i), bus))
        return self.env.action_space({"set_bus": {k: v for k, v in sb.items() if v}})


def init_worker(env_name, threshold, n_verify, time_limit, min_lines, move_cost, redispatch):
    global POLICY
    warnings.filterwarnings("ignore")
    POLICY = MILPPolicy(env_name, threshold, n_verify, time_limit, min_lines=min_lines, move_cost=move_cost,
                        redispatch=redispatch)


def run_in_worker(name):
    POLICY.n_milp, POLICY.milp_seconds = 0, 0.0
    r = run_chronic(POLICY, name)
    r["n_milp"], r["milp_seconds"] = POLICY.n_milp, round(POLICY.milp_seconds, 2)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", required=True)
    ap.add_argument("--subset", default="test")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--threshold", type=float, default=0.95, help="act when max rho >= this")
    ap.add_argument("--n-verify", type=int, default=3, help="best MILP configurations checked with the AC simulator")
    ap.add_argument("--time-limit", type=float, default=2.0, help="seconds per MILP")
    ap.add_argument("--move-cost", type=float, default=EPS_MOVE, help="objective cost per moved element (prefer small changes)")
    ap.add_argument("--min-lines", type=int, default=1, help="lines each used bus of the split substation must keep")
    ap.add_argument("--redispatch", type=int, default=0, help="add up to n greedy redispatch moves if nothing is safe")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    split = json.load(open(args.split))
    names = split[args.subset][: args.limit or None]
    t0 = time.perf_counter()
    with Pool(args.workers, initializer=init_worker,
              initargs=(split["env"], args.threshold, args.n_verify, args.time_limit, args.min_lines, args.move_cost,
                        args.redispatch)) as pool:
        results = pool.map(run_in_worker, names, chunksize=1)
    surv = np.array([r["survival"] for r in results])
    steps = max(1, sum(r["steps"] for r in results))
    summary = {
        "agent": "milp", "env": split["env"], "subset": args.subset, "threshold": args.threshold,
        "n_verify": args.n_verify, "min_lines": args.min_lines, "move_cost": args.move_cost, "redispatch": args.redispatch, "n_chronics": len(results),
        "mean_survival": float(surv.mean()),
        "ci95": float(1.96 * surv.std(ddof=1) / np.sqrt(len(surv))) if len(surv) > 1 else 0.0,
        "full_completion_rate": float((surv >= 0.999).mean()),
        "mean_overload_steps": float(np.mean([r["n_overload_steps"] for r in results])),
        "mean_actions": float(np.mean([r["n_actions"] for r in results])),
        "mean_decisions": float(np.mean([r["n_decisions"] for r in results])),
        "mean_simulate_per_step": float(sum(r["n_simulate"] for r in results) / steps),
        "redispatch_mwh_per_day": float(sum(r["redispatch_mwh"] for r in results) / steps * 288),
        "redispatch_cost_per_day": float(sum(r["redispatch_cost"] for r in results) / steps * 288),
        "mean_milp_per_decision": float(sum(r["n_milp"] for r in results) / max(1, sum(r["n_decisions"] for r in results))),
        "mean_milp_seconds": float(sum(r["milp_seconds"] for r in results) / max(1, sum(r["n_milp"] for r in results))),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }
    print(json.dumps(summary, indent=1))
    ml = (f"_ml{args.min_lines}" if args.min_lines > 1 else "") + (f"_mc{args.move_cost:g}" if args.move_cost != EPS_MOVE else "") \
        + (f"_rd{args.redispatch}" if args.redispatch else "")
    out = args.out or f"../results/baseline_milp_v{args.n_verify}{ml}_thr{args.threshold:g}_{os.path.basename(args.split).removesuffix('.json')}_{args.subset}.json"
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
