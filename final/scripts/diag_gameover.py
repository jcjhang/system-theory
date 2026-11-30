"""Print why episodes end (game-over exception, step, last attack) under the do-nothing agent."""
import json, sys, warnings, zlib
warnings.filterwarnings("ignore")
import numpy as np
import grid2op
from lightsim2grid import LightSimBackend

split = json.load(open(sys.argv[1]))
n = int(sys.argv[2]) if len(sys.argv) > 2 else 6
env = grid2op.make(split["env"], backend=LightSimBackend())
p = env.parameters; p.MAX_LINE_STATUS_CHANGED = 1; p.MAX_SUB_CHANGED = 1; env.change_parameters(p)
print("opponent:", type(env._opponent).__name__, "attack_duration", env._opponent_attack_duration, "cooldown", env._opponent_attack_cooldown)
print("NB_TIMESTEP_OVERFLOW_ALLOWED", p.NB_TIMESTEP_OVERFLOW_ALLOWED, "NB_TIMESTEP_RECONNECTION", p.NB_TIMESTEP_RECONNECTION, "HARD_OVERFLOW_THRESHOLD", p.HARD_OVERFLOW_THRESHOLD)
noop = env.action_space({})
for name in split["test"][:n]:
    env.set_id(name); env.seed(zlib.crc32(name.encode()) % (2**31)); obs = env.reset()
    t, done, attacks, maxrho = 0, False, 0, []
    while not done:
        obs, r, done, info = env.step(noop)
        t += 1
        if info.get("opponent_attack_line") is not None and np.any(info["opponent_attack_line"]): attacks += 1
        maxrho.append(float(obs.rho.max()) if not done else np.nan)
    exc = [type(e).__name__ + ": " + str(e)[:90] for e in info.get("exception", [])]
    print(f"{name}: ended at step {t}, attack-steps {attacks}, max rho before end {np.nanmax(maxrho[-20:]):.2f}, exc={exc}")
