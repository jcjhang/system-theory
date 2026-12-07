"""Convert a vectorized action list from one grid2op environment to another on the same grid.

The vector of an action depends on the environment's action space (e.g. l2rpn_icaps_2021 has curtailment, so its
vectors are longer than l2rpn_neurips_2020_track1's), so an action file saved for bus36-MO-v0 cannot be loaded by
RL2Grid for bus36-MO-v1. Each action is read in the source space and rebuilt in the target space from its bus
assignment / bus switches and line status changes (topology actions only).
Usage:
  python convert_actions.py --src l2rpn_neurips_2020_track1_small --dst l2rpn_icaps_2021_small \
      --inp ../data/bus36_asprin208_rl.npy --out ../data/bus36_asprin208_rl_MO-v1.npy
"""
import argparse
import warnings

import numpy as np

warnings.filterwarnings("ignore")
import grid2op  # noqa: E402
from lightsim2grid import LightSimBackend  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--inp", required=True)
    ap.add_argument("--out", required=True)
    cli = ap.parse_args()

    src = grid2op.make(cli.src, backend=LightSimBackend())
    dst = grid2op.make(cli.dst, backend=LightSimBackend())
    assert src.dim_topo == dst.dim_topo and src.n_line == dst.n_line, "not the same grid"
    out = []
    for v in np.load(cli.inp, allow_pickle=True):
        a = src.action_space.from_vect(v)
        assert not a._modif_redispatch, "topology actions only"
        b = dst.action_space({"set_bus": a.set_bus, "change_bus": a.change_bus,
                              "set_line_status": a.line_set_status, "change_line_status": a.line_change_status})
        assert all(np.array_equal(getattr(b, k), getattr(a, k))
                   for k in ["set_bus", "change_bus", "line_set_status", "line_change_status"])
        out.append(b.to_vect())
    np.save(cli.out, np.array(out))
    print(f"{len(out)} actions: {len(v)} -> {len(out[0])} elements, saved {cli.out}")


if __name__ == "__main__":
    main()
