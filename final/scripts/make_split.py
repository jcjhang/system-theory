"""Create a fixed train/val/test split of chronics for a Grid2Op env.

Every chronic whose index i satisfies i % 10 == 0 goes to test, i % 10 == 5 to val,
the rest to train. Deterministic and spread over the whole year.
Usage: python make_split.py l2rpn_case14_sandbox ../splits/bus14.json
"""
import json, os, sys, warnings
warnings.filterwarnings("ignore")
import grid2op
from lightsim2grid import LightSimBackend

env_name, out_path = sys.argv[1], sys.argv[2]
env = grid2op.make(env_name, backend=LightSimBackend())
names = sorted(os.path.basename(p) for p in env.chronics_handler.subpaths)
split = {"env": env_name, "train": [], "val": [], "test": []}
for i, n in enumerate(names):
    key = "test" if i % 10 == 0 else "val" if i % 10 == 5 else "train"
    split[key].append(n)
os.makedirs(os.path.dirname(out_path), exist_ok=True)
with open(out_path, "w") as f:
    json.dump(split, f, indent=1)
print({k: len(v) for k, v in split.items() if k != "env"}, "->", out_path)
