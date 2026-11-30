"""Time do-nothing steps on the grid2op env inside RL2Grid's wrappers vs the env RL2Grid built.

Usage: python ablate_wrapper.py --env-id bus14 --use-heuristic True
"""
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid"))

from env.config import get_env_args  # noqa: E402
from env.utils import auxiliary_make_env  # noqa: E402

N_STEPS = 3000


def timed(env, label):
    env.reset()
    noop = env.action_space({})
    t0 = time.perf_counter()
    for _ in range(N_STEPS):
        _, _, done, _ = env.step(noop)
        if done:
            env.reset()
    print(f"{label:50s} {N_STEPS / (time.perf_counter() - t0):7.0f} steps/s", flush=True)


args = get_env_args()
args.seed = 0
gym_env, g2o = auxiliary_make_env(args)
inner = gym_env.unwrapped.init_env
print("same object:", inner is g2o, "| inner type:", type(inner).__name__,
      "| inner chronics:", type(inner.chronics_handler.real_data).__name__,
      "| forecasts active:", getattr(inner, "_has_attention_budget", None) is not None and inner.with_forecast
      if hasattr(inner, "with_forecast") else "n/a")
timed(g2o, "env returned by auxiliary_make_env")
timed(inner, "GymEnv.init_env (the copy RL2Grid actually steps)")
inner.deactivate_forecast()
timed(inner, "GymEnv.init_env + deactivate_forecast()")
