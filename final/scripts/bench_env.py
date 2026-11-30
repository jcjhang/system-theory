"""Measure raw Grid2Op step throughput on one core (do-nothing and simulate)."""
import time, warnings, sys
warnings.filterwarnings("ignore")
import grid2op
from lightsim2grid import LightSimBackend

env_name = sys.argv[1] if len(sys.argv) > 1 else "l2rpn_case14_sandbox"
env = grid2op.make(env_name, backend=LightSimBackend())
print(env_name, "n_sub", env.n_sub, "n_line", env.n_line, "n_gen", env.n_gen, "n_load", env.n_load)
print("n_chronics", len(env.chronics_handler.subpaths), "max_episode_steps", env.chronics_handler.max_episode_duration())

obs = env.reset()
noop = env.action_space({})
n, t0 = 0, time.perf_counter()
while n < 2000:
    obs, r, done, info = env.step(noop)
    n += 1
    if done:
        obs = env.reset()
dt = time.perf_counter() - t0
print(f"step(): {n/dt:.0f} steps/s ({1000*dt/n:.2f} ms/step)")

t0 = time.perf_counter()
for _ in range(500):
    obs.simulate(noop)
dt = time.perf_counter() - t0
print(f"simulate(): {500/dt:.0f} calls/s ({1000*dt/500:.2f} ms/call)")
