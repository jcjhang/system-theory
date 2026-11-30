"""Check that the patched RL2Grid env only samples chronics from the requested split."""
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")
RL2GRID = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid")
sys.path.insert(0, RL2GRID)

from env.config import get_env_args  # noqa: E402
from env.utils import auxiliary_make_env  # noqa: E402

sys.argv, n_resets = [a for a in sys.argv if not a.startswith("--n-resets=")], \
    next((int(a.split("=")[1]) for a in sys.argv if a.startswith("--n-resets=")), 30)
args = get_env_args()
args.n_resets = n_resets
args.seed = 0
split = json.load(open(args.split_file)) if args.split_file else None
for eval_env, subset in [(False, args.train_subset), (True, args.eval_subset)]:
    env, g2o = auxiliary_make_env(args, eval_env=eval_env)
    if eval_env and hasattr(env.env, "set_n_rewards"):
        env.env.set_n_rewards(4)  # as RL2Grid's Evaluator does
    seen = set()
    for _ in range(args.n_resets):
        env.reset()
        seen.add(os.path.basename(env.unwrapped.init_env.chronics_handler.get_id()))  # GymEnv works on a copy of g2o
    if split is None:
        print(f"eval_env={eval_env} (no split): {len(seen)} distinct chronics sampled in {args.n_resets} resets")
        continue
    allowed = set(split[subset])
    print(f"eval_env={eval_env} subset={subset}: {len(seen)} distinct chronics in {args.n_resets} resets, "
          f"all in subset: {seen <= allowed}, overlap with test: {len(seen & set(split['test']))}")
