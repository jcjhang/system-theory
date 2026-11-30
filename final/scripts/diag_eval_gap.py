"""Run RL2Grid's own eval loop (idle wrapper + NormalizeObservation + argmax) on a checkpoint and log each episode.

For each finished episode prints the chronic name, survival, and how many grid2op resets the idle wrapper
needed before the agent got control (> 1 means chronics were silently skipped).
Usage: python diag_eval_gap.py <ckpt> <n_episodes>
"""
import os
import sys
import warnings
from types import SimpleNamespace

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid"))

import torch as th  # noqa: E402

from alg.ppo.agent import Agent  # noqa: E402
from env.utils import auxiliary_make_env  # noqa: E402

ckpt = th.load(sys.argv[1], map_location="cpu", weights_only=False)
n_ep = int(sys.argv[2])
args = ckpt["args"]
env = auxiliary_make_env(args, eval_env=True)[0]
g2o = env.init_env
max_steps = g2o.chronics_handler.max_episode_duration()
env.set_n_rewards(4)  # same as Evaluator for topology runs without the N-1 reward
spaces = SimpleNamespace(single_observation_space=env.observation_space, single_action_space=env.action_space)
agent = Agent(spaces, args, continuous_actions=False)
agent.actor.load_state_dict(ckpt["actor"])

# record every underlying grid2op reset to detect chronics skipped by the idle wrapper
resets = []
orig_reset = g2o.reset


def counting_reset(*a, **k):
    out = orig_reset(*a, **k)
    resets.append(os.path.basename(g2o.chronics_handler.get_id()))
    return out


g2o.reset = counting_reset

obs, _ = env.reset()
n_resets = len(resets)
surv = []
while len(surv) < n_ep:
    act = agent.get_eval_action(th.tensor(obs, dtype=th.float)).detach().numpy()
    obs, _, _, _, info = env.step(act)
    if "episode" in info:
        s = g2o.nb_time_step / max_steps
        surv.append(s)
        print(f"ep {len(surv):3d} chronic {resets[-1] if resets else '?'} survival {s:.3f} resets {n_resets}", flush=True)
        before = len(resets)
        obs, _ = env.reset()
        n_resets = len(resets) - before
print(f"mean survival over {n_ep} episodes: {sum(surv) / n_ep:.3f}")
