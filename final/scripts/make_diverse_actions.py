"""Build an action list that covers every substation: the first k actions of each substation in RL2Grid's list.

RL2Grid's lists are sorted by how well each action does on its own, and the top of the list is dominated by the
one substation with the most configurations (bus36 / bus118: the 17-element substation; experiments.md E9, E16).
Taking the best k actions per substation keeps RL2Grid's ranking but spreads the list over the whole grid.

Usage:
  python make_diverse_actions.py ../RL2Grid/env/action_spaces/bus118-M_action_space.npy <grid2op env name or path> \
      4 ../data/bus118_diverse4.npy
"""
import sys
import warnings

import numpy as np

warnings.filterwarnings("ignore")

from baselines import make_env  # noqa: E402

src, env_name, k, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
env = make_env(env_name)
vecs = np.load(src, allow_pickle=True)
taken, per_sub = [], {}
for v in vecs:
    _, subs = env.action_space.from_vect(v).get_topological_impact()
    subs = np.flatnonzero(subs)
    if len(subs) != 1:
        continue
    s = int(subs[0])
    if per_sub.get(s, 0) < k:
        per_sub[s] = per_sub.get(s, 0) + 1
        taken.append(v)
np.save(out, np.array(taken))
print(f"{len(taken)} actions over {len(per_sub)} substations (k = {k}) -> {out}")
