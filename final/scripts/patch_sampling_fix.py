"""Add a fix for grid2op 1.11's Multifolder.sample_next_chronics under a chronic filter to RL2Grid's env/utils.py."""
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid", "env", "utils.py")
anchor = "from time import time\n"
fix = '''
# grid2op 1.11 bug (added for our project): Multifolder.sample_next_chronics stores the chosen chronic's
# index in subpaths as _prev_cache_id, but reset() treats _prev_cache_id as a position in _order.
# Without a filter both coincide; with our split filter the next reset picks _order[index % len(_order)],
# so the 100 val chronics collapse to 10 and part of the train chronics is never sampled.
_g2o_sample_next_chronics = Multifolder.sample_next_chronics

def _sample_next_chronics_fixed(self, probabilities=None):
    id_sel = _g2o_sample_next_chronics(self, probabilities)
    self._prev_cache_id = int(id_sel[0]) - 1
    return id_sel

Multifolder.sample_next_chronics = _sample_next_chronics_fixed
'''
src = open(path).read()
if "_sample_next_chronics_fixed" in src:
    sys.exit("already patched")
assert src.count(anchor) == 1
open(path, "w").write(src.replace(anchor, anchor + fix))
print("patched", path)
