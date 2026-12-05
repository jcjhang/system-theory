"""Add a simulation shield to RL2Grid's heuristic wrapper (shielded RL): --shield True.

Before the agent's action is applied, it is simulated (obs.simulate). If the simulated max rho is >= --shield-rho
(or the grid collapses), the shield replaces it with a safe action: do-nothing first, then --shield-k random
actions of the list; the first one below --shield-rho is played (else the lowest max rho among those tried).
Every intervention costs the agent --shield-penalty in reward, so it learns to propose safe actions itself.
The shield is part of the environment: PPO is still trained on the action the agent sampled.

Training then matches how we evaluate (evaluate.py --topk --stop-rho): actions are checked by simulation.
Needs the observation forecasts, so the GymEnv is created with with_forecast=True when the shield is on.
Run from the RL2Grid directory: python ../scripts/patch_shield.py
"""

cfg = "env/config.py"
s = open(cfg).read()
if "--shield" not in s:
    anchor = '    parser.add_argument("--heuristic-threshold"'
    assert anchor in s
    s = s.replace(anchor,
                  '    parser.add_argument("--shield", type=str2bool, default=False, help="Simulation shield on the agent\'s actions (shielded RL)")\n'
                  '    parser.add_argument("--shield-rho", type=float, default=0.9, help="Shield: an action is safe if its simulated max rho is below this")\n'
                  '    parser.add_argument("--shield-k", type=int, default=30, help="Shield: random alternative actions tried when the agent\'s is unsafe")\n'
                  '    parser.add_argument("--shield-penalty", type=float, default=1.0, help="Shield: reward penalty when the shield replaces the agent\'s action")\n'
                  + anchor, 1)
    open(cfg, "w").write(s)

heur = "env/heuristic.py"
s = open(heur).read()
if "shield" not in s:
    for old, new in [
        ("                 threshold: float = RHO_SAFETY_THRESHOLD):",
         "                 threshold: float = RHO_SAFETY_THRESHOLD, shield: bool = False, shield_rho: float = 0.9,\n"
         "                 shield_k: int = 30, shield_penalty: float = 1.0):"),
        ("        self.threshold = threshold  # added for our project (--heuristic-threshold)\n",
         "        self.threshold = threshold  # added for our project (--heuristic-threshold)\n"
         "        # simulation shield (--shield, added for our project)\n"
         "        self.shield, self.shield_rho, self.shield_k, self.shield_penalty = shield, shield_rho, shield_k, shield_penalty\n"
         "        self.shield_rng = np.random.default_rng()\n"),
        ("""        _, reward, done, info = self.init_env.step(self.action_space.from_gym(gym_action))
        self.ep_reward += reward""",
         """        g2o_action, shielded = self.action_space.from_gym(gym_action), False
        if self.shield:
            g2o_action, shielded = self._shield(g2o_action)
        _, reward, done, info = self.init_env.step(g2o_action)
        if shielded:
            reward -= self.shield_penalty
            info['shielded'] = True
        self.ep_reward += reward"""),
        ("""    def reset(self, **kwargs) -> Tuple[np.ndarray, Dict]:""",
         """    def _shield(self, g2o_action):
        \"\"\"Return (action to play, whether the shield replaced the agent's action).\"\"\"
        obs = self._obs

        def sim_rho(act):
            sim_obs, _, sim_done, sim_info = obs.simulate(act)
            bad = sim_done or sim_info.get('is_illegal', False) or sim_info.get('exception')
            return np.inf if bad else float(sim_obs.rho.max())

        best_rho = sim_rho(g2o_action)
        if best_rho < self.shield_rho:
            return g2o_action, False
        best = g2o_action
        n = self.action_space.n
        order = [0] + list(self.shield_rng.choice(np.arange(1, n), size=min(self.shield_k, n - 1), replace=False))
        for i in order:
            act = self.action_space.from_gym(int(i))
            m = sim_rho(act)
            if m < best_rho:
                best, best_rho = act, m
            if m < self.shield_rho:
                break
        return best, best is not g2o_action

    def reset(self, **kwargs) -> Tuple[np.ndarray, Dict]:"""),
    ]:
        assert s.count(old) == 1, old[:60]
        s = s.replace(old, new)
    if "import numpy as np" not in s:
        s = "import numpy as np\n" + s
    open(heur, "w").write(s)

utils = "env/utils.py"
s = open(utils).read()
if "shield" not in s:
    old = "                                    threshold=getattr(args, 'heuristic_threshold', 0.95))"
    assert s.count(old) == 2
    s = s.replace(old, "                                    threshold=getattr(args, 'heuristic_threshold', 0.95),\n"
                       "                                    shield=getattr(args, 'shield', False), shield_rho=getattr(args, 'shield_rho', 0.9),\n"
                       "                                    shield_k=getattr(args, 'shield_k', 30), shield_penalty=getattr(args, 'shield_penalty', 1.0))")
    old = "    gym_env = GymEnv(g2op_env, shuffle_chronics=True, with_forecast=False)"
    assert s.count(old) == 1
    s = s.replace(old, "    gym_env = GymEnv(g2op_env, shuffle_chronics=True, with_forecast=bool(getattr(args, 'shield', False)))  # the shield simulates")
    open(utils, "w").write(s)
print("patched")
