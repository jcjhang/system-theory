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
from baselines import greedy_curtail, greedy_redispatch, make_env, sim_max_rho  # noqa: E402
from env.utils import auxiliary_make_env, load_config  # noqa: E402

RHO_SAFETY_THRESHOLD = 0.95  # same as RL2Grid's idle heuristic
NORM_EPS = 1e-8  # gymnasium 0.29 NormalizeObservation epsilon

POLICY = None  # one per worker process


class Policy:
    def __init__(self, ckpt_path, topk, stop_rho=0.0, rho_threshold=None, milp_fallback=0, n1_k=0, n1_margin=0.2,
                 env_id="", action_file="", n1_tries=5, ensemble="", value_select=0, stop_rho_lines_out=0.0,
                 balance_period=0, balance_above=0.7, balance_gain=0.05, balance_k=30, no_revert=False,
                 hybrid_subs=0, hybrid_mode="milp", milp_min_lines=1, milp_move_cost=1e-3, redispatch=0,
                 redispatch_steps=(1.0, 0.5), redispatch_revert=False, no_topology=False,
                 list_order=False, curtail=0, prev_redispatch=0, prev_period=12, prev_above=0.7, prev_gain=0.02,
                 prev_n1=1, g2o_env="", cf_model="", cf_k=8, cf_when="always", attack_k=0,
                 mpc="", mpc_horizon=6, mpc_period=3, mpc_above=0.7, mpc_objective="total", select_rho=False, saferec=False,
                 n1p=0.0, n1p_k=15, n1p_gain=0.02, n1p_rd=0):
        th.set_num_threads(1)
        ckpt = th.load(ckpt_path, map_location="cpu", weights_only=False)
        self.args = ckpt["args"]
        self.global_step = ckpt["global_step"]
        self.topk = topk
        self.stop_rho = stop_rho
        self.rho_threshold = rho_threshold or getattr(self.args, "heuristic_threshold", RHO_SAFETY_THRESHOLD)
        self.milp_fallback = milp_fallback
        self.n1_k, self.n1_margin, self.n1_tries = n1_k, n1_margin, n1_tries
        self.value_select = value_select
        self.saferec = saferec
        # --n1p lo: preventive N-1 in safe states with lo <= max rho < threshold (before the attack, not after)
        self.n1p, self.n1p_k, self.n1p_gain, self.n1p_rd = n1p, n1p_k, n1p_gain, n1p_rd
        self.select_rho = select_rho  # with value_select: play the safe action with the lowest simulated max rho
        self.stop_rho_lines_out = stop_rho_lines_out
        self.balance_period, self.balance_above = balance_period, balance_above
        self.balance_gain, self.balance_k, self.no_revert = balance_gain, balance_k, no_revert
        self.hybrid_subs, self.hybrid_mode, self.milp_min_lines = hybrid_subs, hybrid_mode, milp_min_lines
        self.milp_move_cost = milp_move_cost
        self.redispatch, self.redispatch_steps, self.redispatch_revert = redispatch, redispatch_steps, redispatch_revert
        self.no_topology = no_topology  # ablation: only do-nothing (+ --redispatch), the policy is not used
        self.list_order = list_order  # ablation: rank by the action list's own order (Greedy on the first --topk)
        self.curtail = curtail  # greedy curtailment moves added if redispatch is not enough either
        # preventive redispatch in safe states (--prev-redispatch): lower the loading the opponent could exploit
        self.prev_redispatch, self.prev_period, self.prev_above = prev_redispatch, prev_period, prev_above
        self.prev_gain, self.prev_n1 = prev_gain, prev_n1
        # --cf-model: long-term safety model (train_cf_model.py) picks among the first cf_k safe actions
        self.cf = None
        if cf_model:
            from train_cf_model import build
            cf = th.load(cf_model, map_location="cpu", weights_only=False)
            net = build(len(cf["mu"]), cf["hidden"])
            net.load_state_dict(cf["state_dict"])
            net.eval()
            self.cf = (net, cf["mu"], cf["sd"])
            self.value_select = cf_k
        self.cf_when = cf_when  # "lines_out": only while some line is disconnected (like the model's training states)
        # --attack-k: among the first attack_k safe actions, play the lowest expected max rho after the opponent's attack
        self.attack_k = attack_k
        if attack_k:
            self.value_select = attack_k
        # --mpc: model predictive redispatch (mpc_redispatch.py) in safe states and/or as the fallback
        self.mpc_mode, self.mpc_period, self.mpc_above = mpc, mpc_period, mpc_above
        self.mpc, self.mpc_horizon, self.mpc_objective = mpc, mpc_horizon, mpc_objective  # controller set once the env exists
        self.milp = None  # created on first use (milp_baseline imports this module)
        assert self.args.action_type == "topology", "only discrete topology checkpoints are supported"
        self.args.split_file = ""  # we pick chronics ourselves
        if env_id:  # zero-shot transfer to another task on the same grid (same observation and action spaces)
            self.args.env_id = env_id
        if action_file:  # the same actions, converted for that task (convert_action_list.py)
            self.args.action_file = action_file
        action_file = getattr(self.args, "action_file", "")
        if action_file and not os.path.exists(action_file):  # checkpoint trained on another machine
            self.args.action_file = os.path.join(os.path.dirname(RL2GRID), "data", os.path.basename(action_file))
        self.gym_env, _ = auxiliary_make_env(self.args)  # keep a reference: GymEnv closes its env on GC
        genv = self.gym_env.unwrapped
        self.obs_space, act_space = genv.observation_space, genv.action_space
        # g2o_env: a dataset folder to play instead (e.g. one mix of bus118's MultiMix, as named in the split file)
        self.env = make_env(g2o_env or load_config(self.args.env_config_path)["environments"][self.args.env_id]["grid2op_id"])
        self.actions = [self.env.action_space.from_vect(a.to_vect()) for a in act_space.converter.all_actions]
        if self.mpc:
            from mpc_redispatch import MPCRedispatch
            self.mpc = MPCRedispatch(self.env, horizon=self.mpc_horizon, objective=self.mpc_objective)
        else:
            self.mpc = None
        # substation changed by each action (-1: do-nothing, line actions or several substations), for --hybrid-subs
        self.action_sub = []
        for a in self.actions:
            subs = np.flatnonzero(a.get_topological_impact()[1])
            self.action_sub.append(int(subs[0]) if len(subs) == 1 else -1)
        spaces = SimpleNamespace(single_observation_space=self.obs_space, single_action_space=act_space)
        self.agent = Agent(spaces, self.args, continuous_actions=False)
        self.agent.actor.load_state_dict(ckpt["actor"])
        self.agent.critic.load_state_dict(ckpt["critic"])  # used by --value-select
        self.agent.eval()
        self.rms = RunningMeanStd(shape=self.obs_space.shape)
        self.frozen = bool(ckpt.get("obs_rms"))
        if self.frozen:
            merge_rms(self.rms, ckpt["obs_rms"])
        # --ensemble: more actors on the same action list; their action probabilities are averaged
        self.members = [(self.agent.actor, self.rms)]
        for path in filter(None, ensemble.split(",")):
            other = th.load(path, map_location="cpu", weights_only=False)
            assert other.get("obs_rms"), f"{path}: ensemble members need stored obs statistics"
            agent = Agent(spaces, other["args"], continuous_actions=False)
            agent.actor.load_state_dict(other["actor"])
            agent.eval()
            rms = RunningMeanStd(shape=self.obs_space.shape)
            merge_rms(rms, other["obs_rms"])
            self.members.append((agent.actor, rms))

    def rank(self, obs):
        """Action indices sorted by the policy's probability (averaged over --ensemble members)."""
        x = self.obs_space.to_gym(obs).astype(np.float64)
        if not self.frozen:
            self.rms.update(x[None])
        probs = 0.0
        with th.no_grad():
            for actor, rms in self.members:
                z = (x - rms.mean) / np.sqrt(rms.var + NORM_EPS)
                probs = probs + th.softmax(actor(th.as_tensor(z, dtype=th.float32)), -1).numpy()
        return np.argsort(-probs)

    def balance(self, obs):
        """Preventive move in a safe state (--balance-period): among the policy's top balance_k actions, the one
        that lowers the simulated max rho the most, if it beats do-nothing by at least balance_gain.
        Returns (action or None, number of simulate() calls)."""
        sim_obs, _, sim_done, _ = obs.simulate(self.env.action_space({}))
        base = np.inf if sim_done else float(sim_obs.rho.max())
        best, best_rho, n_sim = None, base - self.balance_gain, 1
        for i in self.rank(obs)[: self.balance_k]:
            if i == 0:  # do-nothing
                continue
            sim_obs, _, sim_done, sim_info = obs.simulate(self.actions[i])
            n_sim += 1
            if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                continue
            m = float(sim_obs.rho.max())
            if m < best_rho:
                best, best_rho = self.actions[i], m
        return best, n_sim

    def act_hybrid(self, obs, ranked):
        """--hybrid-subs n: the policy chooses WHERE (substations, in the order their actions first appear in its
        ranking), the DC MILP of milp_baseline.py chooses HOW (the best configuration of that substation).
        Candidates are simulated in that order and the first safe one (max rho < stop_rho) is played; with
        hybrid_mode 'both' the policy's own best listed action for the substation is also tried after the MILP one."""
        if self.milp is None:
            from milp_baseline import MILPPolicy
            self.milp = MILPPolicy(None, self.rho_threshold, 0, 2.0, env=self.env, min_lines=self.milp_min_lines,
                                   move_cost=self.milp_move_cost)
        off = self.milp.offset(obs)
        cands, seen = [], set()
        if self.hybrid_mode == "reverse":
            # the MILP picks WHERE (substations by predicted max loading), the policy's listed actions pick HOW
            per_sub = {}
            for i in ranked:
                if self.action_sub[i] >= 0:
                    per_sub.setdefault(self.action_sub[i], []).append(int(i))
            scored = []
            if off is not None:
                for sub in per_sub:
                    sol = self.milp.solve_sub(obs, sub, off)
                    if sol is not None:
                        scored.append((sol[0], sub))
            cands = [(0, self.actions[0])]
            for _, sub in sorted(scored)[: self.hybrid_subs]:
                cands += [(i, self.actions[i]) for i in per_sub[sub][:3]]
            ranked = []  # skip the policy-order loop below
        for i in ranked:
            s = self.action_sub[i]
            if i == 0 or s < 0:  # do-nothing / non-substation actions keep their place in the ranking
                cands.append((int(i), self.actions[i]))
                continue
            if s in seen:
                continue
            seen.add(s)
            if off is not None:
                sol = self.milp.solve_sub(obs, s, off)
                if sol is not None:
                    cands.append((-1, sol[1]))
            if self.hybrid_mode == "both":
                cands.append((int(i), self.actions[i]))
            if len(seen) >= self.hybrid_subs:
                break
        best, best_rho, best_idx, n_sim = self.actions[0], np.inf, 0, 0
        for idx, act in cands:
            sim_obs, _, sim_done, sim_info = obs.simulate(act)
            n_sim += 1
            if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                continue
            m = float(sim_obs.rho.max())
            if m < best_rho:
                best, best_rho, best_idx = act, m, idx
            if m < self.stop_rho:
                break
        self.last_index = best_idx
        return best, n_sim

    def act(self, obs):
        """Return (grid2op action, number of simulate() calls)."""
        ranked = self.rank(obs)
        if self.no_topology:
            ranked = np.array([0])  # do-nothing
        elif self.list_order:
            ranked = np.arange(len(self.actions))
        self.last_ranked = ranked
        if self.hybrid_subs:
            return self.act_hybrid(obs, ranked)
        if self.topk == 0:
            self.last_index = int(ranked[0])
            return self.actions[ranked[0]], 0
        best, best_rho, n_sim = ranked[0], np.inf, 0
        first_safe, n_checked = None, 0  # for --n1-k
        safe = []  # for --value-select
        # --stop-rho-lines-out: a stricter (or looser) stop threshold while some line is disconnected (attack, trip)
        stop = self.stop_rho_lines_out if self.stop_rho_lines_out and not obs.line_status.all() else self.stop_rho
        self.last_sims = []  # (action index, simulated max rho) of every simulated action, for gen_selfimit_data.py
        n_select = self.value_select
        if self.cf is not None and self.cf_when == "lines_out" and obs.line_status.all():
            n_select = 0  # model off: first safe action, as usual
        for i in ranked[: self.topk]:
            sim_obs, _, sim_done, sim_info = obs.simulate(self.actions[i])
            n_sim += 1
            if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                self.last_sims.append((int(i), np.inf))
                continue
            m = float(sim_obs.rho.max())
            self.last_sims.append((int(i), m))
            if m < best_rho:
                best, best_rho = i, m
            if m < stop and n_select:
                # collect the first n_select safe actions, then play the best one (critic, --cf-model, --attack-k)
                safe.append((i, sim_obs, m))
                if len(safe) >= n_select:
                    break
            elif m < stop and self.n1_k:
                # among the actions that are safe now, prefer the first one (policy order) that also survives
                # the loss of a likely attacked line; after n1_tries safe actions, keep the first safe one
                first_safe = i if first_safe is None else first_safe
                worst, k = self.attack_worst_rho(obs, self.actions[i])
                n_sim += k
                n_checked += 1
                if worst - self.n1_margin < stop:
                    best = i
                    break
                if n_checked >= self.n1_tries:
                    best = first_safe
                    break
            elif m < stop:  # early stop: first action in policy order that is safe enough
                break
        if len(safe) > 1 and self.attack_k:
            risks = []
            for i, _, _ in safe:
                r, k = self.attack_expected_rho(obs, self.actions[i])
                risks.append(r)
                n_sim += k
            best = safe[int(np.argmin(risks))][0]
        elif len(safe) > 1 and self.select_rho:
            best = min(safe, key=lambda t: t[2])[0]
        elif len(safe) > 1 and self.cf is not None:  # long-term safety model (same features as gen_counterfactual.py)
            net, mu, sd = self.cf
            feats = np.stack([np.append(self.obs_space.to_gym(o).astype(np.float32), m) for _, o, m in safe])
            with th.no_grad():
                values = net(th.as_tensor((feats - mu) / sd, dtype=th.float32)).numpy().ravel()
            best = safe[int(np.argmax(values))][0]
        elif len(safe) > 1:
            with th.no_grad():
                z = np.stack([(self.obs_space.to_gym(o).astype(np.float64) - self.rms.mean) / np.sqrt(self.rms.var + NORM_EPS)
                              for _, o, _ in safe])
                values = self.agent.critic(th.as_tensor(z, dtype=th.float32)).numpy().ravel()
            best = safe[int(np.argmax(values))][0]
        best_act, self.last_index = self.actions[best], int(best)  # index in the action list (-1: MILP action)
        if self.milp_fallback and best_rho >= (stop or self.rho_threshold):
            # nothing in the action list is safe enough: ask the DC MILP for new one-substation configurations
            if self.milp is None:
                from milp_baseline import MILPPolicy
                self.milp = MILPPolicy(None, self.rho_threshold, self.milp_fallback, 2.0, env=self.env,
                                       min_lines=self.milp_min_lines)
            for act in self.milp.candidates(obs, self.milp_fallback):
                sim_obs, _, sim_done, sim_info = obs.simulate(act)
                n_sim += 1
                if sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception"):
                    continue
                m = float(sim_obs.rho.max())
                if m < best_rho:
                    best_act, best_rho, self.last_index = act, m, -1
        if self.mpc is not None and self.mpc_mode in ("fallback", "both") and best_rho >= (stop or self.rho_threshold):
            mact, k, _ = self.mpc.plan(obs)
            n_sim += k
            if mact is not None:
                m, k = sim_max_rho(obs, best_act + mact)
                n_sim += k
                if m < best_rho:
                    best_act, best_rho, self.last_index = best_act + mact, m, -2
        if self.redispatch and best_rho >= (stop or self.rho_threshold):
            best_act, best_rho, k = self.add_redispatch(obs, best_act, best_rho, stop or self.rho_threshold)
            n_sim += k
        if self.curtail and best_rho >= (stop or self.rho_threshold):
            best_act, best_rho, k, n_moves = greedy_curtail(obs, self.env, best_act, best_rho, stop or self.rho_threshold,
                                                            self.curtail)
            n_sim += k
            if n_moves:
                self.last_index = -3  # list action (+ redispatch) + curtailment
        return best_act, n_sim

    def add_redispatch(self, obs, act, rho, stop):
        """Greedy redispatch on top of act (baselines.greedy_redispatch, up to self.redispatch moves).
        Returns (action, simulated max rho, number of simulations)."""
        act, rho, n_sim, n_moves = greedy_redispatch(obs, self.env, act, rho, stop, self.redispatch, self.redispatch_steps)
        if n_moves:
            self.last_index = -2  # list action + redispatch
        return act, rho, n_sim

    def revert_curtail(self, obs):
        """In a safe state: lift every curtailment limit if the grid stays below the threshold."""
        gens = np.flatnonzero(self.env.gen_renewable & (obs.curtailment_limit < 1.0 - 1e-6))
        if gens.size == 0:
            return None, 0
        act = self.env.action_space({"curtail": [(int(g), 1.0) for g in gens]})
        m, k = sim_max_rho(obs, act)
        return (act if m < self.rho_threshold else None), k

    def preventive(self, obs):
        """Preventive redispatch in a safe state: greedy redispatch (up to prev_redispatch moves) that lowers the
        worst max rho after losing one of the prev_n1 most loaded attackable lines (prev_n1 = 0: the max rho itself).
        Returns (action or None, number of simulations)."""
        noop = self.env.action_space({})

        def score(a):
            m, k = sim_max_rho(obs, a)
            if self.prev_n1 and np.isfinite(m):
                w, k2 = self.attack_worst_rho(obs, a, self.prev_n1)
                m, k = max(m, w), k + k2
            return m, k

        cur, n_sim = score(noop)
        if not np.isfinite(cur):
            return None, n_sim
        act, m, k, n_moves = greedy_redispatch(obs, self.env, noop, cur, 0.0, self.prev_redispatch, score=score)
        n_sim += k
        return (act if n_moves and m < cur - self.prev_gain else None), n_sim

    def n1_worst(self, obs, act):
        """Worst max rho after act and the loss of any one connected attackable line (all of them, not the top k)."""
        return self.attack_worst_rho(obs, act, k=10**6)

    def n1_preventive(self, obs):
        """--n1p: if losing some attackable line would overload the grid (worst max rho >= 1 with do-nothing), play
        among the policy's top n1p_k list actions the one with the lowest worst max rho over all attackable lines,
        provided it is itself below the threshold and improves on do-nothing by n1p_gain; with n1p_rd, greedy
        redispatch (same score) is then added on top. Returns (action or None, number of simulations)."""
        noop = self.env.action_space({})
        w0, n_sim = self.n1_worst(obs, noop)
        if w0 < 1.0:
            return None, n_sim
        best, best_w = noop, w0
        for i in self.rank(obs)[: self.n1p_k]:
            a = self.actions[i]
            m, k = sim_max_rho(obs, a)
            n_sim += k
            if not m < self.rho_threshold:
                continue
            w, k = self.n1_worst(obs, a)
            n_sim += k
            if w < best_w:
                best, best_w = a, w
        if self.n1p_rd:
            def score(a):
                m, k = sim_max_rho(obs, a)
                if not m < self.rho_threshold:
                    return np.inf, k
                w, k2 = self.n1_worst(obs, a)
                return w, k + k2
            act, w, k, n_moves = greedy_redispatch(obs, self.env, best, best_w, 0.0, self.n1p_rd, score=score)
            n_sim += k
            if n_moves:
                best, best_w = act, w
        return (best if best_w < w0 - self.n1p_gain else None), n_sim

    def revert_redispatch(self, obs):
        """In a safe state: cancel the remaining target dispatch if the grid stays below the threshold."""
        gens = np.flatnonzero(np.abs(obs.target_dispatch) > 1e-3)
        if gens.size == 0:
            return None, 0
        act = self.env.action_space({"redispatch": [(int(g), float(-obs.target_dispatch[g])) for g in gens]})
        sim_obs, _, sim_done, sim_info = obs.simulate(act)
        bad = sim_done or sim_info.get("is_illegal", False) or sim_info.get("exception")
        return (None if bad or sim_obs.rho.max() >= self.rho_threshold else act), 1


    def attack_expected_rho(self, obs, act, diverged=10.0):
        """Expected max rho right after the opponent's next attack, if act is played: the opponent picks a connected
        attackable line with probability proportional to its rho / rho_normalization (grid2op WeightedRandomOpponent);
        a diverging power flow counts as `diverged`. Returns (expected max rho, number of simulations)."""
        opp = getattr(self.env, "_opponent", None)
        lines = np.array(getattr(opp, "_lines_ids", []), dtype=int)
        if lines.size == 0:
            return 0.0, 0
        after = obs.get_simulator().predict(act)
        if not after.converged:
            return diverged, 1
        cur = after.current_obs
        on = cur.line_status[lines]
        norm = np.asarray(getattr(opp, "_rho_normalization", np.ones(len(lines))), dtype=float)
        w = cur.rho[lines][on] / norm[on]
        if w.sum() <= 0:
            return float(cur.rho.max()), 1
        w = w / w.sum()
        exp = 0.0
        for l, p in zip(lines[on], w):
            cut = after.predict(self.env.action_space({"set_line_status": [(int(l), -1)]}))
            exp += p * (min(float(cut.current_obs.rho.max()), diverged) if cut.converged else diverged)
        return exp, 1 + int(on.sum())

    def attack_worst_rho(self, obs, act, k=None):
        """Worst max rho if, after act, one of the n1_k most loaded attackable lines is cut (N-1 against the
        opponent). Returns (worst max rho, number of simulations); a diverging power flow counts as infinity."""
        n1_k = k or self.n1_k
        lines = np.array(getattr(getattr(self.env, "_opponent", None), "_lines_ids", []), dtype=int)
        if lines.size == 0:
            return 0.0, 0
        after = obs.get_simulator().predict(act)
        if not after.converged:
            return np.inf, 1
        cur = after.current_obs
        lines = lines[cur.line_status[lines]]
        worst = 0.0
        for l in lines[np.argsort(-cur.rho[lines])][: n1_k]:
            cut = after.predict(self.env.action_space({"set_line_status": [(int(l), -1)]}))
            worst = max(worst, float(cut.current_obs.rho.max()) if cut.converged else np.inf)
        return worst, 1 + min(n1_k, lines.size)


def merge_rms(rms, stats):
    """Pool the (mean, var, count) of several NormalizeObservation wrappers into rms."""
    counts = np.array([c for _, _, c in stats], dtype=np.float64)
    means = np.stack([m for m, _, _ in stats])
    variances = np.stack([v for _, v, _ in stats])
    w = (counts / counts.sum())[:, None]
    rms.mean = (w * means).sum(0)
    rms.var = (w * (variances + (means - rms.mean) ** 2)).sum(0)
    rms.count = counts.sum()


def reco_and_revert_actions(obs, env, revert=True):
    """Same action list as RL2Grid's GridOpRecoAndRevertBus (heuristic_type 'reconnect') in a safe state:
    reconnect every line out of cooldown, then reset to bus 1 every changed substation out of cooldown
    (revert=False: only reconnect lines)."""
    actions = [env.action_space({"set_line_status": [(int(i), 1)]})
               for i in np.where(~obs.line_status & (obs.time_before_cooldown_line == 0))[0]]
    if not revert:
        return actions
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
    steps = n_decisions = n_actions = n_overload = n_sim = n_balance = n_redispatch_revert = n_redispatch = n_prevent = n_curtail = n_saferec_skip = n_n1p = 0
    gaps, last = {"noop": [], "list": [], "milp": [], "redisp": []}, None
    # redispatch volume and cost: |actual dispatch| of every generator, both directions paid (like the L2RPN score)
    hours, cost_per_mw = env.delta_time_seconds / 3600, np.asarray(env.gen_cost_per_MW, dtype=float)
    redisp_mwh = redisp_cost = curtail_mwh = 0.0  # steps until the next decision, by decision source
    t0 = time.perf_counter()
    mpc = getattr(policy, "mpc", None)
    if mpc is not None:
        mpc.reset()
    n_mpc = 0
    done = False
    while not done:
        act = noop
        if mpc is not None:
            mpc.observe(obs)
        if obs.rho.max() >= policy.rho_threshold:
            queue = []
            act, k = policy.act(obs)
            if last is not None:
                gaps[last[0]].append(steps - last[1])
            li = getattr(policy, "last_index", 0)
            last = ("noop" if act == noop else "milp" if li == -1 else "redisp" if li == -2 else "list", steps)
            n_redispatch += int(li == -2)
            n_curtail += int(li == -3)
            n_sim += k
            n_decisions += 1
            n_actions += int(act != noop)
        elif reco:
            if not queue:
                queue = reco_and_revert_actions(obs, env, revert=not getattr(policy, "no_revert", False))
            while queue:
                cand = queue.pop(0)
                if getattr(policy, "saferec", False):
                    # --saferec: simulate the heuristic action first and skip it if it ends the episode, is illegal,
                    # or brings max rho back to the threshold (mostly reverts that undo the agent's last fix)
                    sim_obs, _, sim_done, info = obs.simulate(cand)
                    n_sim += 1
                    if sim_done or info.get("is_illegal") or info.get("exception") or sim_obs.rho.max() >= policy.rho_threshold:
                        n_saferec_skip += 1
                        continue
                    if (getattr(policy, "n1p", 0) and obs.rho.max() >= policy.n1p and np.any(cand.set_bus != 0)):
                        # with --n1p: do not revert a substation if that leaves the grid N-1 insecure
                        w, k = policy.n1_worst(obs, cand)
                        n_sim += k
                        if w >= 1.0:
                            n_saferec_skip += 1
                            continue
                act = cand
                break
            if act == noop and getattr(policy, "n1p", 0) and policy.n1p <= obs.rho.max() < policy.rho_threshold:
                pa, k = policy.n1_preventive(obs)
                n_sim += k
                if pa is not None:
                    act = pa
                    queue = []
                    n_n1p += 1
            if act == noop and getattr(policy, "curtail", 0):
                rev, k = policy.revert_curtail(obs)
                n_sim += k
                if rev is not None:
                    act = rev
            if act == noop and getattr(policy, "redispatch_revert", False):
                rev, k = policy.revert_redispatch(obs)
                n_sim += k
                if rev is not None:
                    act = rev
                    n_redispatch_revert += 1
            if (act == noop and getattr(policy, "prev_redispatch", 0) and steps % policy.prev_period == 0
                    and obs.rho.max() >= policy.prev_above):
                prev, k = policy.preventive(obs)
                n_sim += k
                if prev is not None:
                    act = prev
                    n_prevent += 1
            if (act == noop and mpc is not None and policy.mpc_mode in ("safe", "both") and steps % policy.mpc_period == 0
                    and (obs.rho.max() >= policy.mpc_above or np.abs(obs.target_dispatch).max() > 0.5)):
                mact, k, _ = mpc.plan(obs)
                n_sim += k
                if mact is not None:
                    act = mact
                    n_mpc += 1
            if (act == noop and getattr(policy, "balance_period", 0) and steps % policy.balance_period == 0
                    and obs.rho.max() >= policy.balance_above):
                bal, k = policy.balance(obs)  # preventive move to even out the flows
                n_sim += k
                if bal is not None:
                    act = bal
                    n_balance += 1
        obs, _, done, _ = env.step(act)
        if not done:
            steps += 1
            n_overload += int((obs.rho > 1.0).any())
            dispatch = np.abs(obs.actual_dispatch)
            redisp_mwh += float(dispatch.sum()) * hours
            redisp_cost += float((dispatch * cost_per_mw).sum()) * hours
            curtail_mwh += float(np.sum(obs.curtailment_mw)) * hours
    return {"chronic": name, "steps": steps, "max_steps": max_steps, "survival": steps / max_steps,
            "n_decisions": n_decisions, "n_actions": n_actions, "n_overload_steps": n_overload,
            "n_simulate": n_sim, "n_balance": n_balance, "n_redispatch": n_redispatch,
            "n_redispatch_revert": n_redispatch_revert, "n_saferec_skip": n_saferec_skip, "n_n1p": n_n1p,
            "redispatch_mwh": round(redisp_mwh, 2), "redispatch_cost": round(redisp_cost, 1),
            "curtail_mwh": round(curtail_mwh, 2), "n_prevent": n_prevent, "n_curtail": n_curtail, "n_mpc": n_mpc, "gaps": gaps, "seconds": round(time.perf_counter() - t0, 2)}


def init_worker(ckpt, topk, kwargs):
    global POLICY
    warnings.filterwarnings("ignore")
    POLICY = Policy(ckpt, topk, **kwargs)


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
    ap.add_argument("--milp-fallback", type=int, default=0,
                    help="with --topk: if no listed action is safe enough, also try the n best DC-MILP configurations (milp_baseline.py)")
    ap.add_argument("--n1-k", type=int, default=0,
                    help="with --topk: also require robustness to losing each of the k most loaded attackable lines")
    ap.add_argument("--n1-margin", type=float, default=0.2,
                    help="after such a loss, max rho may exceed --stop-rho by this much (the agent can still react)")
    ap.add_argument("--env-id", default="", help="evaluate on another RL2Grid task than the one the checkpoint was trained on")
    ap.add_argument("--action-file", default="", help="with --env-id: the checkpoint's action list converted for that task")
    ap.add_argument("--n1-tries", type=int, default=5, help="with --n1-k: how many safe actions to check before giving up")
    ap.add_argument("--ensemble", default="", help="comma-separated extra checkpoints (same action list); their action probabilities are averaged with --ckpt's")
    ap.add_argument("--value-select", type=int, default=0,
                    help="with --topk: simulate until n safe actions are found, play the one with the highest critic value")
    ap.add_argument("--n1p", type=float, default=0.0,
                    help="preventive N-1: in safe states with max rho >= this, move to the policy's top action that is safest against losing any attackable line (0 = off)")
    ap.add_argument("--n1p-k", type=int, default=15, help="--n1p: number of the policy's top actions to check")
    ap.add_argument("--n1p-gain", type=float, default=0.02, help="--n1p: required improvement of the worst max rho over do-nothing")
    ap.add_argument("--n1p-rd", type=int, default=0, help="--n1p: greedy redispatch rounds added with the same N-1 score")
    ap.add_argument("--saferec", action="store_true",
                    help="safe states: simulate each reconnect/revert action first, skip it if max rho >= threshold, illegal or game over")
    ap.add_argument("--select-rho", action="store_true",
                    help="with --value-select n: play the safe action with the lowest simulated max rho instead of the critic's choice")
    ap.add_argument("--stop-rho-lines-out", type=float, default=0.0,
                    help="with --topk: --stop-rho to use while some line is disconnected (0 = same as --stop-rho)")
    ap.add_argument("--balance-period", type=int, default=0,
                    help="in safe states, every n steps try a preventive move that evens out the flows (0 = off)")
    ap.add_argument("--balance-above", type=float, default=0.7, help="only when max rho is at least this")
    ap.add_argument("--balance-gain", type=float, default=0.05, help="the move must lower the simulated max rho by this much")
    ap.add_argument("--balance-k", type=int, default=30, help="how many of the policy's top actions to try")
    ap.add_argument("--no-revert", action="store_true", help="safe states: reconnect lines but do not reset substations to bus 1")
    ap.add_argument("--hybrid-subs", type=int, default=0,
                    help="policy picks the substations (top n), the DC MILP picks their configuration (0 = off)")
    ap.add_argument("--milp-min-lines", type=int, default=1, help="MILP (hybrid / fallback): lines each used bus must keep")
    ap.add_argument("--hybrid-mode", default="milp", choices=["milp", "both", "reverse"],
                    help="both: also try the policy's own best listed action for each substation; reverse: the MILP "
                         "ranks the substations and the policy's top 3 listed actions of each are tried")
    ap.add_argument("--milp-move-cost", type=float, default=1e-3, help="MILP: objective cost per moved element")
    ap.add_argument("--redispatch", type=int, default=0,
                    help="with --topk: if no listed action is safe enough, add up to n greedy generator redispatch moves")
    ap.add_argument("--redispatch-revert", action="store_true", help="safe states: cancel the remaining redispatch")
    ap.add_argument("--no-topology", action="store_true", help="ablation: ignore the policy, only do-nothing (+ --redispatch)")
    ap.add_argument("--curtail", type=int, default=0,
                    help="with --topk: if redispatch is not enough either, add up to n greedy curtailment moves")
    ap.add_argument("--prev-redispatch", type=int, default=0,
                    help="safe states: preventive redispatch (up to n moves) against the most likely attacks (0 = off)")
    ap.add_argument("--prev-period", type=int, default=12, help="preventive redispatch: steps between checks")
    ap.add_argument("--prev-above", type=float, default=0.7, help="preventive redispatch: only when max rho >= this")
    ap.add_argument("--prev-gain", type=float, default=0.02, help="preventive redispatch: required score improvement")
    ap.add_argument("--prev-n1", type=int, default=1,
                    help="preventive redispatch: score = worst max rho after losing one of the n most loaded attackable lines (0 = max rho)")
    ap.add_argument("--cf-model", default="", help="with --topk: long-term safety model (train_cf_model.py --save)")
    ap.add_argument("--cf-k", type=int, default=8, help="--cf-model picks among the first k safe actions")
    ap.add_argument("--cf-when", default="always", choices=["always", "lines_out"],
                    help="--cf-model: at every decision, or only while some line is disconnected")
    ap.add_argument("--attack-k", type=int, default=0,
                    help="with --topk: among the first k safe actions, play the lowest expected max rho after the opponent's attack")
    ap.add_argument("--mpc", default="", choices=["", "safe", "fallback", "both"],
                    help="model predictive redispatch (mpc_redispatch.py): in safe states, as the fallback, or both")
    ap.add_argument("--mpc-horizon", type=int, default=6, help="MPC: steps planned ahead")
    ap.add_argument("--mpc-objective", default="total", choices=["total", "move"],
                    help="MPC cost on the total redispatch (pulls it back to zero) or only on the moves")
    ap.add_argument("--mpc-period", type=int, default=3, help="MPC in safe states: steps between plans")
    ap.add_argument("--mpc-above", type=float, default=0.7, help="MPC in safe states: plan when max rho >= this (or redispatch is active)")
    ap.add_argument("--list-order", action="store_true",
                    help="ablation: ignore the policy, rank by the action list's order (without --stop-rho: Greedy on the first --topk)")
    ap.add_argument("--warmup", type=int, default=5, help="val chronics used to warm up obs normalization")
    ap.add_argument("--workers", type=int, default=8, help="parallel chronics (only with stored obs statistics)")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    kwargs = dict(stop_rho=args.stop_rho, rho_threshold=args.rho_threshold, milp_fallback=args.milp_fallback,
                  n1_k=args.n1_k, n1_margin=args.n1_margin, env_id=args.env_id, action_file=args.action_file,
                  n1_tries=args.n1_tries, ensemble=args.ensemble, value_select=args.value_select,
                  stop_rho_lines_out=args.stop_rho_lines_out, balance_period=args.balance_period,
                  balance_above=args.balance_above, balance_gain=args.balance_gain, balance_k=args.balance_k,
                  no_revert=args.no_revert, hybrid_subs=args.hybrid_subs, hybrid_mode=args.hybrid_mode,
                  milp_min_lines=args.milp_min_lines, milp_move_cost=args.milp_move_cost,
                  redispatch=args.redispatch, redispatch_revert=args.redispatch_revert,
                  no_topology=args.no_topology, list_order=args.list_order, curtail=args.curtail,
                  prev_redispatch=args.prev_redispatch, prev_period=args.prev_period, prev_above=args.prev_above,
                  prev_gain=args.prev_gain, prev_n1=args.prev_n1, cf_model=args.cf_model, cf_k=args.cf_k,
                  cf_when=args.cf_when, attack_k=args.attack_k, mpc=args.mpc, mpc_horizon=args.mpc_horizon,
                  mpc_period=args.mpc_period, mpc_above=args.mpc_above, mpc_objective=args.mpc_objective,
                  select_rho=args.select_rho, saferec=args.saferec,
                  n1p=args.n1p, n1p_k=args.n1p_k, n1p_gain=args.n1p_gain, n1p_rd=args.n1p_rd)
    split = json.load(open(args.split))
    if os.path.isdir(split["env"]):  # the split names a dataset folder (bus118: one mix), play that one
        kwargs["g2o_env"] = split["env"]
    policy = Policy(args.ckpt, args.topk, **kwargs)
    names = split[args.subset][: args.limit or None]
    t0 = time.perf_counter()
    if policy.frozen and args.workers > 1:
        with Pool(args.workers, initializer=init_worker, initargs=(args.ckpt, args.topk, kwargs)) as pool:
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
        "milp_fallback": args.milp_fallback,
        "n1_k": args.n1_k,
        "n1_margin": args.n1_margin,
        "n1_tries": args.n1_tries,
        "value_select": args.value_select, "select_rho": args.select_rho, "saferec": args.saferec, "n1p": args.n1p, "n1p_k": args.n1p_k, "n1p_gain": args.n1p_gain, "n1p_rd": args.n1p_rd,
        "stop_rho_lines_out": args.stop_rho_lines_out,
        "balance": [args.balance_period, args.balance_above, args.balance_gain, args.balance_k] if args.balance_period else None,
        "no_revert": args.no_revert,
        "hybrid": [args.hybrid_subs, args.hybrid_mode] if args.hybrid_subs else None,
        "redispatch": [args.redispatch, args.redispatch_revert] if args.redispatch else None,
        "no_topology": args.no_topology,
        "list_order": args.list_order,
        "curtail": args.curtail,
        "cf_model": [os.path.basename(args.cf_model), args.cf_k, args.cf_when] if args.cf_model else None,
        "attack_k": args.attack_k,
        "mpc": [args.mpc, args.mpc_horizon, args.mpc_period, args.mpc_above, args.mpc_objective] if args.mpc else None,
        "mean_mpc_moves": float(np.mean([r["n_mpc"] for r in results])),
        "preventive": [args.prev_redispatch, args.prev_period, args.prev_above, args.prev_gain, args.prev_n1] if args.prev_redispatch else None,
        "mean_preventive_moves": float(np.mean([r["n_prevent"] for r in results])),
        "mean_curtail_moves": float(np.mean([r["n_curtail"] for r in results])),
        "curtail_mwh_per_day": float(sum(r["curtail_mwh"] for r in results) / max(1, sum(r["steps"] for r in results)) * 288),
        "mean_redispatch_moves": float(np.mean([r["n_redispatch"] for r in results])),
        # per day survived (288 steps), over all chronics
        "redispatch_mwh_per_day": float(sum(r["redispatch_mwh"] for r in results) / max(1, sum(r["steps"] for r in results)) * 288),
        "redispatch_cost_per_day": float(sum(r["redispatch_cost"] for r in results) / max(1, sum(r["steps"] for r in results)) * 288),
        "mean_balance_moves": float(np.mean([r["n_balance"] for r in results])),
        "steps_to_next_decision": {k: [len(v), float(np.mean(v)) if v else None, float(np.median(v)) if v else None]
                                   for k in ("noop", "list", "milp", "redisp")
                                   for v in [sum((r["gaps"][k] for r in results), [])]},
        "ensemble": [os.path.basename(p) for p in filter(None, args.ensemble.split(","))],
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
        + (f"_thr{args.rho_threshold:g}" if args.rho_threshold else "") + (f"_milp{args.milp_fallback}" if args.milp_fallback else "") \
        + (f"_n1k{args.n1_k}m{args.n1_margin:g}t{args.n1_tries}" if args.n1_k else "") \
        + (f"_ens{len(args.ensemble.split(','))}" if args.ensemble else "") + (f"_val{args.value_select}" + ("rho" if args.select_rho else "") if args.value_select else "") \
        + (f"_lo{args.stop_rho_lines_out:g}" if args.stop_rho_lines_out else "") \
        + (f"_bal{args.balance_period}a{args.balance_above:g}g{args.balance_gain:g}k{args.balance_k}" if args.balance_period else "") \
        + ("_norevert" if args.no_revert else "") + ("_saferec" if args.saferec else "") \
        + (f"_n1p{args.n1p:g}k{args.n1p_k}" + (f"g{args.n1p_gain:g}" if args.n1p_gain != 0.02 else "") + (f"rd{args.n1p_rd}" if args.n1p_rd else "") if args.n1p else "") \
        + (f"_hyb{args.hybrid_subs}{args.hybrid_mode}" if args.hybrid_subs else "") \
        + (f"_ml{args.milp_min_lines}" if args.milp_min_lines > 1 else "") \
        + (f"_mc{args.milp_move_cost:g}" if args.milp_move_cost != 1e-3 else "") \
        + (f"_rd{args.redispatch}" + ("r" if args.redispatch_revert else "") if args.redispatch else "") \
        + ("_notopo" if args.no_topology else "") + ("_listorder" if args.list_order else "") \
        + (f"_cu{args.curtail}" if args.curtail else "") \
        + (f"_cf{args.cf_k}" + ("lo" if args.cf_when == "lines_out" else "") if args.cf_model else "") \
        + (f"_atk{args.attack_k}" if args.attack_k else "") \
        + (f"_mpc{args.mpc}h{args.mpc_horizon}p{args.mpc_period}a{args.mpc_above:g}" + ("mv" if args.mpc_objective == "move" else "")
           if args.mpc else "") \
        + (f"_prev{args.prev_redispatch}p{args.prev_period}a{args.prev_above:g}g{args.prev_gain:g}n{args.prev_n1}" if args.prev_redispatch else "")
    suffix += f"_on-{args.env_id}" if args.env_id else ""
    suffix += f"_{os.path.basename(args.split).removesuffix('.json')}" if "g2o_env" in kwargs else ""  # one file per mix
    out = args.out or f"../results/ppo_{os.path.basename(args.ckpt).removesuffix('.tar')}{suffix}_{args.subset}.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump({"summary": summary, "per_chronic": results}, open(out, "w"), indent=1)
    print("saved", out)


if __name__ == "__main__":
    main()
