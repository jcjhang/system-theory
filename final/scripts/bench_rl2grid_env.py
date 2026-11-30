"""Time RL2Grid's wrapped env in a single process: agent steps/s and grid2op steps/s.

Usage: python bench_rl2grid_env.py --env-id bus14 --use-heuristic True
"""
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")
RL2GRID = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid")
sys.path.insert(0, RL2GRID)
os.chdir(f"{RL2GRID}/env")  # scenario.json is loaded relative to env/

from env.config import get_env_args  # noqa: E402
from env.utils import auxiliary_make_env  # noqa: E402

args = get_env_args()
args.seed = 0
env, g2o = auxiliary_make_env(args)
obs, _ = env.reset(seed=0)

t0 = time.perf_counter()
agent_steps = episodes = g2o_steps = 0
while time.perf_counter() - t0 < 25:
    obs, r, term, trunc, info = env.step(env.action_space.sample())
    agent_steps += 1
    if term or trunc:
        g2o_steps += info["episode"]["l"][0] if "episode" in info else 0
        episodes += 1
        obs, _ = env.reset()
dt = time.perf_counter() - t0
print(f"{args.env_id} heuristic={args.use_heuristic}: {agent_steps / dt:.1f} agent steps/s, "
      f"{episodes} episodes, {g2o_steps / dt:.0f} grid2op steps/s (finished episodes only)")
