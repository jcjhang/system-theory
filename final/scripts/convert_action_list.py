"""Convert an RL2Grid action list (.npy of action vectors) from one grid2op env to another env on the same grid.

Action vectors depend on the env's action space (e.g. l2rpn_icaps_2021 also has curtailment, so its vectors
are longer). We rebuild every action from its topological part (set/change bus, set/change line status).

Usage:
  python convert_action_list.py ../data/bus36_asprin208_rl.npy l2rpn_neurips_2020_track1_small \
      l2rpn_icaps_2021_small ../data/bus36_asprin208_rl_icaps.npy
"""
import sys
import warnings

import numpy as np

warnings.filterwarnings("ignore")

from baselines import make_env  # noqa: E402

src_file, src_env, dst_env, out = sys.argv[1:5]
src, dst = make_env(src_env), make_env(dst_env)
assert list(src.sub_info) == list(dst.sub_info), "the two envs are not on the same grid"
vecs = np.load(src_file, allow_pickle=True)
converted = []
for v in vecs:
    a = src.action_space.from_vect(v)
    d = {}
    if (a.set_bus != 0).any():
        d["set_bus"] = a.set_bus
    if a.change_bus.any():
        d["change_bus"] = a.change_bus
    if (a.line_set_status != 0).any():
        d["set_line_status"] = a.line_set_status
    if a.line_change_status.any():
        d["change_line_status"] = a.line_change_status
    b = dst.action_space(d)
    assert (b.set_bus == a.set_bus).all() and (b.change_bus == a.change_bus).all()
    converted.append(b.to_vect())
np.save(out, np.array(converted))
print(f"{len(converted)} actions: {vecs.shape} -> {np.array(converted).shape}, saved {out}")
