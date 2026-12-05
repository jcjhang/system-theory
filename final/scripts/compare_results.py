"""Paired comparison of two evaluation results on the same chronics.

Chronics differ a lot in difficulty, so the CI of a single mean survival is wide (about +-0.08 on bus36 test).
Comparing two methods chronic by chronic removes that shared variance: we report the mean of the per-chronic
differences (B - A) with a 95% CI, and how many chronics got better / worse.

Usage:
  python compare_results.py ../results/<A>.json ../results/<B>.json [more B files...]
"""
import json
import sys

import numpy as np


def load(path):
    d = json.load(open(path))
    return {r["chronic"]: r["survival"] for r in d["per_chronic"]}, d["summary"]


def main():
    base_path, others = sys.argv[1], sys.argv[2:]
    a, sa = load(base_path)
    print(f"A = {base_path.split('/')[-1]}  mean {np.mean(list(a.values())):.3f}")
    for path in others:
        b, _ = load(path)
        common = sorted(set(a) & set(b))
        d = np.array([b[c] - a[c] for c in common])
        ci = 1.96 * d.std(ddof=1) / np.sqrt(len(d)) if len(d) > 1 else 0.0
        print(f"B = {path.split('/')[-1]}  mean {np.mean([b[c] for c in common]):.3f}  "
              f"B - A = {d.mean():+.3f} +- {ci:.3f}  better {int((d > 0.01).sum())} / worse {int((d < -0.01).sum())} "
              f"/ n {len(d)}")


if __name__ == "__main__":
    main()
