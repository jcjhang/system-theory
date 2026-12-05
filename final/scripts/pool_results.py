"""Pool several result files (e.g. one per bus118 mix) into one mean survival with a 95% CI over all chronics.

Usage:
  python pool_results.py ../results/baseline_donothing_bus118-M-x*_test.json
"""
import json
import sys

import numpy as np

surv = []
for path in sys.argv[1:]:
    surv += [r["survival"] for r in json.load(open(path))["per_chronic"]]
surv = np.array(surv)
print(f"{len(sys.argv) - 1} files, {len(surv)} chronics: mean {surv.mean():.3f} +- {1.96 * surv.std(ddof=1) / np.sqrt(len(surv)):.3f}, "
      f"full completion {(surv >= 0.999).mean():.2f}")
