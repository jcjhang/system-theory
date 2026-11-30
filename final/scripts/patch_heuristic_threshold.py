"""Add --heuristic-threshold to RL2Grid: the max-rho level at which the agent is asked to act (hardcoded 0.95).

On bus36 a lower threshold (act earlier, before lines are close to their limit) helps every method we tried
(experiments.md E13). Run from the RL2Grid directory: python ../scripts/patch_heuristic_threshold.py
"""

cfg = "env/config.py"
s = open(cfg).read()
if "--heuristic-threshold" not in s:
    anchor = '    parser.add_argument("--heuristic-reward"'
    assert anchor in s
    s = s.replace(anchor, '    parser.add_argument("--heuristic-threshold", type=float, default=0.95, '
                          'help="The agent acts when max rho >= this (original: 0.95)")\n' + anchor, 1)
    open(cfg, "w").write(s)

heur = "env/heuristic.py"
s = open(heur).read()
if "self.threshold" not in s:
    for old, new in [
        ("eval_env: bool = False, macro_reward: bool = False):",
         "eval_env: bool = False, macro_reward: bool = False,\n                 threshold: float = RHO_SAFETY_THRESHOLD):"),
        ("        self.macro_reward = macro_reward\n",
         "        self.macro_reward = macro_reward\n        self.threshold = threshold  # added for our project (--heuristic-threshold)\n"),
        ("current_obs.rho.max() >= RHO_SAFETY_THRESHOLD", "current_obs.rho.max() >= self.threshold"),
    ]:
        assert s.count(old) == 1, old
        s = s.replace(old, new)
    open(heur, "w").write(s)

utils = "env/utils.py"
s = open(utils).read()
if "heuristic_threshold" not in s:
    old = "macro_reward=getattr(args, 'heuristic_reward', 'agent') == 'macro')"
    assert s.count(old) == 2
    s = s.replace(old, "macro_reward=getattr(args, 'heuristic_reward', 'agent') == 'macro',\n"
                       "                                    threshold=getattr(args, 'heuristic_threshold', 0.95))")
    open(utils, "w").write(s)
print("patched")
