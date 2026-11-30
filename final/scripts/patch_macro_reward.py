import sys
root = sys.argv[1]
def rep(path, a, b):
    p = f"{root}/{path}"; s = open(p).read()
    assert s.count(a) == 1, (path, a[:60]); open(p, "w").write(s.replace(a, b))

h = "env/heuristic.py"
rep(h, "    def __init__(self, gym_env, gamma, eval_env: bool = False):",
       "    def __init__(self, gym_env, gamma, eval_env: bool = False, macro_reward: bool = False):")
rep(h, "        self.eval_env = eval_env\n        self.gamma = gamma\n",
       "        self.eval_env = eval_env\n        self.gamma = gamma\n"
       "        # Added for our project: if True, step() also returns the discounted reward of the heuristic steps\n"
       "        # that follow the agent's action (otherwise the agent only sees the reward of its own step)\n"
       "        self.macro_reward = macro_reward\n")
rep(h, "        use_heuristic = True\n        heuristic_step = 1\n        done, info = False, {}\n",
       "        use_heuristic = True\n        heuristic_step = 1\n        done, info = False, {}\n        heuristic_reward = 0.\n")
rep(h, "                self.ep_reward += self.gamma**heuristic_step * reward    # Cumulate discounted episode reward over heuristic steps\n",
       "                self.ep_reward += self.gamma**heuristic_step * reward    # Cumulate discounted episode reward over heuristic steps\n"
       "                heuristic_reward += self.gamma**heuristic_step * reward\n")
rep(h, "                    use_heuristic = False\n                    break\n\n        return done, info\n",
       "                    use_heuristic = False\n                    break\n\n        return done, info, heuristic_reward\n")
rep(h, "        if not done and not self._risk_overflow:\n            done, info = self.apply_actions()\n",
       "        if not done and not self._risk_overflow:\n            done, info, heuristic_reward = self.apply_actions()\n"
       "            if self.macro_reward: reward += heuristic_reward\n")
rep(h, "            if not self._risk_overflow: done, info = self.apply_actions()\n",
       "            if not self._risk_overflow: done, info, _ = self.apply_actions()\n")

c = "env/config.py"
rep(c, '    parser.add_argument("--heuristic-type", type=str, default="idle", choices=["idle", "reconnect"], help="Select the type of heuristic to use: idle or reconnect")\n',
       '    parser.add_argument("--heuristic-type", type=str, default="idle", choices=["idle", "reconnect"], help="Select the type of heuristic to use: idle or reconnect")\n'
       '    parser.add_argument("--heuristic-reward", type=str, default="agent", choices=["agent", "macro"], help="agent: reward of the agent\'s step only (original); macro: also add the discounted reward of the following heuristic steps")\n')

u = "env/utils.py"
rep(u, "            gym_env = GridOpIdle(gym_env, args.gamma, eval_env=eval_env)\n        else:\n            gym_env = GridOpRecoAndRevertBus(gym_env, args.gamma, eval_env=eval_env)\n",
       "            gym_env = GridOpIdle(gym_env, args.gamma, eval_env=eval_env, macro_reward=getattr(args, 'heuristic_reward', 'agent') == 'macro')\n"
       "        else:\n"
       "            gym_env = GridOpRecoAndRevertBus(gym_env, args.gamma, eval_env=eval_env, macro_reward=getattr(args, 'heuristic_reward', 'agent') == 'macro')\n")
print("patched")
