"""Find which RL2Grid env setting slows Grid2Op down: add them one at a time and time do-nothing steps.

Usage: python ablate_env_speed.py [env_name]
"""
import os
import sys
import time
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid"))

import grid2op  # noqa: E402
from grid2op.Chronics import Multifolder  # noqa: E402
from grid2op.Reward import CombinedReward  # noqa: E402
from lightsim2grid import LightSimBackend  # noqa: E402

from env.reward import FlatRewardv1, OverloadReward, RedispRewardv1  # noqa: E402

ENV_NAME = sys.argv[1] if len(sys.argv) > 1 else "l2rpn_case14_sandbox"
N_STEPS = 3000


def timed(env, label):
    env.reset()
    noop = env.action_space({})
    t0 = time.perf_counter()
    for _ in range(N_STEPS):
        _, _, done, _ = env.step(noop)
        if done:
            env.reset()
    print(f"{label:55s} {N_STEPS / (time.perf_counter() - t0):7.0f} steps/s", flush=True)


def make(chunked=False, rl2grid_reward=False, no_forecast=False):
    kw = {"backend": LightSimBackend()}
    if chunked:
        kw["chronics_class"] = Multifolder
    if rl2grid_reward:
        kw["reward_class"] = CombinedReward
    env = grid2op.make(ENV_NAME, **kw)
    if chunked:
        env.chronics_handler.set_chunk_size(100)
    if rl2grid_reward:
        cr = env.get_reward_instance()
        cr.addReward("FlatReward", FlatRewardv1(per_timestep=1), 1.0)
        cr.addReward("redispatchReward", RedispRewardv1(), 0.5)
        cr.addReward("overloadReward", OverloadReward(constrained=False), 1.0)
        cr.initialize(env)
    if no_forecast:
        env.deactivate_forecast()
    return env


timed(make(), "1. plain grid2op + lightsim")
timed(make(chunked=True), "2. + Multifolder chunk_size=100 (RL2Grid optimize_mem)")
timed(make(rl2grid_reward=True), "3. + RL2Grid CombinedReward (no chunking)")
timed(make(chunked=True, rl2grid_reward=True), "4. chunking + RL2Grid reward (= RL2Grid training env)")
timed(make(chunked=True, rl2grid_reward=True, no_forecast=True), "5. (4) + deactivate_forecast()")
timed(make(no_forecast=True), "6. plain + deactivate_forecast()")
