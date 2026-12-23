"""Figures for report.md (saved to figures/). Run from the scripts directory: python make_figures.py

fig_build_up / fig_pareto_bus36 / fig_pick_rules plot the numbers of the tables next to them in report.md
(experiments.md E10-E19, E25); fig_bus118_lists reads the result files in results/ (E22, E26), so it follows new seeds.
"""
import glob
import json
import os
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

RES, OUT = "../results", "../figures"
BLUE, ORANGE, GRAY, INK, INK2, GRID = "#257de0", "#f47230", "#9c9c9c", "#191919", "#666666", "#e6e6e6"
MIXES = ["x1", "x1.5", "x2", "x2.5", "x3"]

plt.rcParams.update({
    "font.family": ["PingFang HK", "Heiti TC", "Arial Unicode MS"], "font.size": 10, "axes.edgecolor": INK2,
    "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False,
    "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "figure.dpi": 150, "savefig.bbox": "tight", "legend.frameon": False,
})


def save(fig, name):
    os.makedirs(OUT, exist_ok=True)
    fig.savefig(f"{OUT}/{name}.png", facecolor="white")
    plt.close(fig)
    print("saved", f"{OUT}/{name}.png")


def fig_build_up():
    """§3: survival after each step of the system (bus36-MO-v0 test)."""
    steps = ["Greedy-208", "PPO，原版 reward", "PPO + macro reward\n（3 個 seed 平均）", "+ 依序模擬",
             "+ 出手門檻 0.85", "+ redispatch 備案"]
    surv = [0.202, 0.198, 0.180, 0.27, 0.415, 0.529]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    y = np.arange(len(steps))[::-1]
    colors = [GRAY] * 3 + [BLUE] * 3
    ax.barh(y, surv, height=0.55, color=colors)
    for yi, v in zip(y, surv):
        ax.text(v + 0.008, yi, f"{v:.3f}" if v != 0.27 else "約 0.27", va="center", color=INK, fontsize=9)
    ax.axvline(0.29, color=INK2, lw=1, ls="--")
    ax.text(0.293, y[0] + 0.45, "RL2Grid 論文 PPO 約 0.29", color=INK2, fontsize=8)
    ax.set_yticks(y)
    ax.set_yticklabels(steps)
    ax.set_xlim(0, 0.62)
    ax.set_xlabel("test 存活率（bus36-MO-v0）")
    ax.grid(axis="y", visible=False)
    save(fig, "fig_build_up")


def fig_pareto_bus36():
    """§4.2: survival vs simulations per step, both with the redispatch fallback (bus36-MO-v0 test)."""
    ppo = [(0.8, 0.432, "前 20"), (1.3, 0.471, "前 50"), (3.4, 0.546, "全部 208")]
    greedy = [(1.5, 0.390, "前 20"), (2.6, 0.378, "前 50"), (5.3, 0.522, "前 100"), (11.1, 0.516, "全部 208")]
    fig, ax = plt.subplots(figsize=(5.6, 3.4))
    for pts, c, name in [(ppo, BLUE, "PPO 排序 + 依序模擬"), (greedy, ORANGE, "Greedy（清單順序）")]:
        x, yv, lab = zip(*pts)
        ax.plot(x, yv, color=c, lw=2, marker="o", ms=6, mec="white", mew=1.5, label=name)
        for xi, yi, t in zip(x, yv, lab):
            ax.annotate(t, (xi, yi), textcoords="offset points", xytext=(6, -12) if c == ORANGE else (-8, 6),
                        ha="left" if c == ORANGE else "right", color=INK2, fontsize=8)
    ax.set_xscale("log")
    ax.set_xlim(0.5, 14)
    ax.set_xticks([1, 2, 5, 10])
    ax.set_xticklabels(["1", "2", "5", "10"])
    ax.set_xlabel("每步模擬次數（對數刻度）")
    ax.set_ylabel("test 存活率（+ redispatch）")
    ax.set_ylim(0.34, 0.58)
    ax.legend(loc="lower right")
    save(fig, "fig_pareto_bus36")


def fig_headroom():
    """§4.4: by how long before the failure, how many decisions can be replaced by a rescuing action (E21)."""
    when = ["5 分鐘", "10 分鐘 – 1 小時", "1 – 6 小時"]
    rescue, no_safe = [11, 29, 34], [84, 34, 0]
    fig, ax = plt.subplots(figsize=(5.6, 3.0))
    x, w = np.arange(len(when)), 0.36
    for dx, v, c, name in [(-w / 2 - 0.01, rescue, BLUE, "換個動作就能救回的決策"),
                           (w / 2 + 0.01, no_safe, GRAY, "當時完全沒有安全動作")]:
        ax.bar(x + dx, v, width=w, color=c, label=name)
        for xi, vi in zip(x + dx, v):
            ax.text(xi, vi + 1.5, f"{vi}%", ha="center", fontsize=9, color=INK)
    ax.set_xticks(x)
    ax.set_xticklabels(when)
    ax.set_xlabel("倒下前多久")
    ax.set_ylabel("決策的比例（%）")
    ax.set_ylim(0, 95)
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper right", fontsize=8)
    save(fig, "fig_headroom")


def fig_pick_rules():
    """§4.6: picking among the safe candidates of the same critical moment (scored on held-out attacker seeds)."""
    rows = [("隨機挑", 0.618, GRAY), ("模擬負載最低", 0.617, GRAY), ("PPO 排序第一", 0.622, GRAY),
            ("長期安全模型（4 種設定中最好的）", 0.637, BLUE),
            ("知道結果再挑：原本那次的結果", 0.707, ORANGE), ("知道結果再挑：種子 1、2 的結果", 0.724, ORANGE)]
    fig, ax = plt.subplots(figsize=(6.0, 2.8))
    y = np.arange(len(rows))[::-1]
    for yi, (name, v, c) in zip(y, rows):
        ax.plot([0.58, v], [yi, yi], color=GRID, lw=2, zorder=1)
        ax.plot(v, yi, "o", color=c, ms=8, mec="white", mew=1.5, zorder=2)
        ax.text(v + 0.004, yi, f"{v:.3f}", va="center", fontsize=9, color=INK)
    ax.set_yticks(y)
    ax.set_yticklabels([r[0] for r in rows])
    ax.set_xlim(0.58, 0.75)
    ax.set_xlabel("撐過一天的比例（用沒參與挑選的攻擊者種子衡量）")
    ax.grid(axis="y", visible=False)
    save(fig, "fig_pick_rules")


def pooled(pattern):
    """Mean survival and simulations per step over the 5 mixes of one bus118 run (None if a mix is missing)."""
    files = [pattern.format(m=m) for m in MIXES]
    if not all(os.path.exists(f) for f in files):
        return None
    runs = [json.load(open(f)) for f in files]
    surv = [c["survival"] for r in runs for c in r["per_chronic"]]
    chron = [c for r in runs for c in r["per_chronic"]]  # simulations per step over all chronics (as in E22)
    return np.mean(surv), sum(c["n_simulate"] for c in chron) / sum(c["steps"] for c in chron)


def ppo_seeds(n_actions, rd):
    """(survival, simulations) of every final PPO model trained on the list with n_actions actions."""
    tag = f"_top{n_actions + 1}_stop0.9" + ("_rd2" if rd else "")
    out = []
    for f in sorted(glob.glob(f"{RES}/ppo_final_final_PPO_bus118-M_*{tag}_bus118-M-x1_test.json")):
        run = re.search(r"ppo_(final_final_PPO_bus118-M_T_\d+_0_H___\d+_\d+)", f).group(1)
        p = pooled(f"{RES}/ppo_{run}{tag}_bus118-M-{{m}}_test.json")
        if p:
            out.append(p)
    return np.array(out)


def greedy(n_actions, rd):
    tag = f"_top{n_actions + 1}" + ("_rd2" if rd else "") + "_listorder"
    f = glob.glob(f"{RES}/ppo_*bus118-M_*{tag}_bus118-M-x1_test.json")
    return pooled(f[0].replace("_bus118-M-x1_test", "_bus118-M-{m}_test")) if f else None


def fig_bus118_lists():
    """§6: bus118, PPO and Greedy on action lists of 396 / 944 / 2,077 actions."""
    sizes = [396, 944, 2077]
    fig, axes = plt.subplots(1, 3, figsize=(10.5, 3.3))
    for k, (ax, rd, title) in enumerate([(axes[0], False, "只改接法"), (axes[1], True, "+ redispatch")]):
        g = [greedy(n, rd) for n in sizes]
        ax.plot(sizes, [x[0] for x in g], color=ORANGE, lw=2, marker="o", ms=6, mec="white", mew=1.5,
                label="Greedy（全部模擬）")
        seeds = [ppo_seeds(n, rd) for n in sizes]
        m = [s[:, 0].mean() for s in seeds]
        sd = [s[:, 0].std(ddof=1) if len(s) > 1 else 0 for s in seeds]
        ax.errorbar(sizes, m, yerr=sd, color=BLUE, lw=2, marker="o", ms=6, mec="white", mew=1.5, capsize=3,
                    label="PPO 排序 + 依序模擬")
        for n, s in zip(sizes, seeds):
            ax.plot([n] * len(s), s[:, 0], "o", color=BLUE, ms=3, alpha=0.45)
        ax.set_title(title, fontsize=10, color=INK)
        ax.set_ylim(0.6, 0.92)
        ax.set_ylabel("test 存活率" if k == 0 else "")
    ax = axes[2]
    for rd, ls, name in [(False, "-", "只改接法"), (True, "--", "+ redispatch")]:
        ax.plot(sizes, [greedy(n, rd)[1] for n in sizes], color=ORANGE, lw=2, ls=ls, marker="o", ms=5,
                mec="white", mew=1.2)
        ax.plot(sizes, [ppo_seeds(n, rd)[:, 1].mean() for n in sizes], color=BLUE, lw=2, ls=ls, marker="o", ms=5,
                mec="white", mew=1.2)
    ax.set_yscale("log")
    ax.set_yticks([10, 20, 50, 100, 200, 500])
    ax.set_yticklabels(["10", "20", "50", "100", "200", "500"])
    ax.set_title("每步模擬次數（實線：只改接法，虛線：+ redispatch）", fontsize=9, color=INK)
    for ax in axes:
        ax.set_xscale("log")
        ax.set_xticks(sizes)
        ax.set_xticklabels(["396\n(diverse4)", "944\n(diverse16)", "2,077\n(diverse64)"])
        ax.minorticks_off()
    axes[2].minorticks_off()
    n_seeds = [len(ppo_seeds(n, False)) for n in sizes]
    axes[0].legend(loc="lower right", fontsize=8)
    fig.text(0.5, -0.08, f"PPO：大點是 seed 平均、誤差線是 seed 間標準差、小點是各 seed（seed 數 {n_seeds[0]} / {n_seeds[1]} / "
             f"{n_seeds[2]}，100 萬步）。60 個 test 劇本，5 組 mix 合併。", ha="center", color=INK2, fontsize=8)
    save(fig, "fig_bus118_lists")


def fig_transfer_curve(max_steps=None, bin_steps=8000, name="fig_transfer_curve"):
    """Transfer bus36-MO-v0 -> bus36-M: RL2Grid's in-training eval (policy alone, every 4k steps), fine-tune vs scratch.

    Reads results/train_curves/<run>.txt ("step survival%" per line, grepped from the training logs). Each seed is
    averaged over 8k-step bins (2 evals); line = mean of the 3 seeds, band = range over the seeds. Only the steps
    that all 3 seeds of both runs have reached are shown.
    """
    def load(prefix):
        return [np.loadtxt(f) for f in sorted(glob.glob(f"{RES}/train_curves/{prefix}_s*.txt"))]

    groups = [("ft_bus36M_from_MOv0", BLUE, "轉移後 fine-tune（從 MO-v0 出發）"), ("scratch_bus36M", ORANGE, "從頭訓練")]
    data = {g[0]: load(g[0]) for g in groups}
    last = min(r[-1, 0] for runs in data.values() for r in runs)
    if max_steps:
        last = min(last, max_steps)
    edges = np.arange(0, last + 1, bin_steps)
    # one eval per bin (bin = eval interval): plot at the eval step; wider bins: at the bin centre
    mid = (edges[1:] if bin_steps <= 4000 else (edges[:-1] + edges[1:]) / 2) / 1000
    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    for prefix, color, label in groups:
        per_seed = np.array([[r[(r[:, 0] > lo) & (r[:, 0] <= hi), 1].mean() for lo, hi in zip(edges[:-1], edges[1:])]
                             for r in data[prefix]])
        ax.fill_between(mid, per_seed.min(0), per_seed.max(0), color=color, alpha=0.15, lw=0)
        ax.plot(mid, per_seed.mean(0), color=color, lw=2, marker="o", ms=3.5,
                label=f"{label}（{len(per_seed)} 個 seed 平均，色帶為範圍）")
    ax.set_xlim(0, edges[-1] / 1000)
    ax.set_ylim(0, None)
    ax.set_xlabel("在 bus36-M 上的訓練步數（千）")
    ax.set_ylabel("訓練中評估的存活率（%）\npolicy 單獨出手、不模擬")
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=1, fontsize=8)
    save(fig, name)


if __name__ == "__main__":
    fig_transfer_curve()
    fig_transfer_curve(max_steps=32000, bin_steps=4000, name="fig_transfer_curve_early")
    fig_build_up()
    fig_pareto_bus36()
    fig_headroom()
    fig_pick_rules()
    fig_bus118_lists()
