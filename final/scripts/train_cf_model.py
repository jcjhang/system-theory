"""Long-term safety model from counterfactual rollouts (gen_counterfactual.py): can a model tell which safe
candidate keeps the grid alive for the next day?

Each sample is (observation after a candidate action, alive after --horizon steps). The first safe candidate of each
state is dropped: it is the action the original trajectory played, and states were sampled before that trajectory's
failure, so its label is biased (experiments.md E23-B). A small MLP is trained with 5-fold cross-validation grouped by
chronic, and evaluated where it matters: within a state, does the candidate it ranks first survive more often than a
random one (or the lowest simulated max rho, or the policy's order)?
With data from --attack-seeds K > 1, --label frac trains on the fraction of rollouts that survive (soft label), and the
picks are always scored with that fraction (less noisy than one rollout); --data takes several shard files.
Usage:
  python train_cf_model.py --data ../data/cf_ppo_s0_rd2_train.npz [--label frac] [--save ../data/cf_model.pt]
"""
import argparse
import json

import numpy as np
import torch as th
import torch.nn as nn


def build(dim, hidden):
    return nn.Sequential(nn.Linear(dim, hidden), nn.ReLU(), nn.Dropout(0.2), nn.Linear(hidden, hidden), nn.ReLU(),
                         nn.Linear(hidden, 1))


def fit(x, y, cli, seed):
    th.manual_seed(seed)
    model = build(x.shape[1], cli.hidden)
    opt = th.optim.Adam(model.parameters(), lr=cli.lr, weight_decay=cli.weight_decay)
    pos = max(1.0, float((1 - y).sum() / max(1.0, y.sum())))
    loss_fn = nn.BCEWithLogitsLoss(pos_weight=th.tensor(pos))
    xt, yt = th.as_tensor(x, dtype=th.float32), th.as_tensor(y, dtype=th.float32)
    for _ in range(cli.epochs):
        perm = th.randperm(len(xt))
        model.train()
        for i in range(0, len(xt), cli.batch):
            b = perm[i:i + cli.batch]
            opt.zero_grad()
            loss_fn(model(xt[b]).squeeze(1), yt[b]).backward()
            opt.step()
    model.eval()
    return model


def fit_rank(x, y, keys, cli, seed):
    """Pairwise ranking loss within each state: only which candidate of the same state is better is learned, not how
    hard the state is (most of the variance of the labels is between states)."""
    th.manual_seed(seed)
    model = build(x.shape[1], cli.hidden)
    opt = th.optim.Adam(model.parameters(), lr=cli.lr, weight_decay=cli.weight_decay)
    groups = [g for g in (np.flatnonzero(keys == k) for k in np.unique(keys)) if y[g].min() < y[g].max()]
    width = max(len(g) for g in groups)
    idx = np.zeros((len(groups), width), dtype=np.int64)
    mask = np.zeros((len(groups), width), dtype=bool)
    for i, g in enumerate(groups):
        idx[i, :len(g)], mask[i, :len(g)] = g, True
    xt, yt = th.as_tensor(x, dtype=th.float32), th.as_tensor(y, dtype=th.float32)
    idx, mask = th.as_tensor(idx), th.as_tensor(mask)
    for _ in range(cli.epochs):
        perm = th.randperm(len(groups))
        model.train()
        for i in range(0, len(groups), cli.batch // width):
            b = perm[i:i + cli.batch // width]
            s = model(xt[idx[b]]).squeeze(-1)                       # (B, width)
            t = yt[idx[b]]
            m = mask[b][:, :, None] & mask[b][:, None, :]
            w = ((t[:, :, None] - t[:, None, :]) > 0) & m            # pairs where i is better than j
            loss = nn.functional.softplus(-(s[:, :, None] - s[:, None, :]))[w].mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
    model.eval()
    return model


def pick_scores(keys, alive, score):
    """Alive rate of the top-scored candidate per state (all states, and states with mixed outcomes)."""
    out_all, out_mixed = [], []
    for k in np.unique(keys):
        m = np.flatnonzero(keys == k)
        if len(m) < 2:
            continue
        a = alive[m][np.argmax(score[m])]
        out_all.append(a)
        if alive[m].min() < alive[m].max():
            out_mixed.append(a)
    return out_all, out_mixed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, nargs="+")
    ap.add_argument("--label", default="alive", choices=["alive", "frac"], help="frac: fraction of the attacker seeds that survive")
    ap.add_argument("--exclude-first", type=int, default=1, help="alive_frac without the rollout with the original attacker")
    ap.add_argument("--loss", default="bce", choices=["bce", "rank"], help="rank: pairwise ranking within each state")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--hidden", type=int, default=128)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--save", default="", help="also train on all data and save the model with its normalization")
    cli = ap.parse_args()

    files = [np.load(f) for f in cli.data]
    fields = ["x", "rho", "rank", "alive", "chronic", "state"] + (["alive_frac"] if "alive_frac" in files[0] else [])
    d = {k: np.concatenate([f[k] for f in files]) for k in fields}
    if "alive_frac" not in d:
        d["alive_frac"] = d["alive"].astype(np.float32)
    elif cli.exclude_first:
        # the first rollout replays the original attacker, which (sampled before the original failure) is known to bring
        # the fatal attack: keep the fraction over the reseeded attackers only
        k = np.concatenate([f["steps_all"] for f in files]).shape[1]
        d["alive_frac"] = (k * d["alive_frac"] - d["alive"]) / (k - 1)
    keys = np.array([f"{c}/{s}" for c, s in zip(d["chronic"], d["state"])])
    # drop the first safe candidate of each state (the replayed original action, biased label)
    keep = np.ones(len(keys), bool)
    for k in np.unique(keys):
        m = np.flatnonzero(keys == k)
        keep[m[np.argmin(d["rank"][m])]] = False
    x = np.concatenate([d["x"], d["rho"][:, None]], axis=1)[keep]
    alive = d["alive"][keep].astype(np.float32)
    frac = d["alive_frac"][keep].astype(np.float32)
    y = frac if cli.label == "frac" else alive
    keys, rank, rho, chronic = keys[keep], d["rank"][keep], d["rho"][keep], d["chronic"][keep]

    chronics = np.unique(chronic)
    rng = np.random.default_rng(0)
    fold_of = dict(zip(rng.permutation(chronics), np.arange(len(chronics)) % cli.folds))
    fold = np.array([fold_of[c] for c in chronic])
    pred = np.zeros(len(y))
    for f in range(cli.folds):
        tr, te = fold != f, fold == f
        mu, sd = x[tr].mean(0), x[tr].std(0) + 1e-6
        model = (fit_rank((x[tr] - mu) / sd, y[tr], keys[tr], cli, seed=f) if cli.loss == "rank"
                 else fit((x[tr] - mu) / sd, y[tr], cli, seed=f))
        with th.no_grad():
            pred[te] = model(th.as_tensor((x[te] - mu) / sd, dtype=th.float32)).squeeze(1).numpy()

    res = {}
    rng = np.random.default_rng(1)
    for name, score in [("model", pred), ("lowest_sim_rho", -rho), ("policy_order", -rank.astype(float)),
                        ("random", rng.random(len(y)))]:
        a, m = pick_scores(keys, frac, score)
        res[name] = {"all_states": round(float(np.mean(a)), 3), "mixed_states": round(float(np.mean(m)), 3)}
    oracle, _ = pick_scores(keys, frac, frac + 1e-3 * rng.random(len(y)))
    res["oracle"] = {"all_states": round(float(np.mean(oracle)), 3)}
    # paired gain over the expected random pick (each state's mean label), 95% bootstrap interval over chronics
    states = [np.flatnonzero(keys == k) for k in np.unique(keys)]
    states = [m for m in states if len(m) >= 2]
    st_chronic = np.array([chronic[m[0]] for m in states])
    for name, score in [("model", pred), ("policy_order", -rank.astype(float)), ("lowest_sim_rho", -rho)]:
        gain = np.array([frac[m][np.argmax(score[m])] - frac[m].mean() for m in states])
        per_c = {c: gain[st_chronic == c] for c in np.unique(st_chronic)}
        cs = list(per_c)
        boot = [np.concatenate([per_c[c] for c in rng.choice(cs, len(cs))]).mean() for _ in range(2000)]
        res[name]["gain_vs_random"] = [round(float(gain.mean()), 4), round(float(np.percentile(boot, 2.5)), 4),
                                       round(float(np.percentile(boot, 97.5)), 4)]
    # sample-level AUC of the held-out predictions (against the first rollout)
    order = np.argsort(pred)
    ranks = np.empty(len(pred)); ranks[order] = np.arange(len(pred))
    npos = alive.sum()
    auc = (ranks[alive == 1].sum() - npos * (npos - 1) / 2) / (npos * (len(alive) - npos))
    print(json.dumps({"n_samples": int(len(y)), "n_states": int(len(np.unique(keys))), "heldout_auc": round(float(auc), 3),
                      "pick_alive_rate": res}, indent=1))

    if cli.save:
        mu, sd = x.mean(0), x.std(0) + 1e-6
        model = fit_rank((x - mu) / sd, y, keys, cli, seed=0) if cli.loss == "rank" else fit((x - mu) / sd, y, cli, seed=0)
        th.save({"state_dict": model.state_dict(), "mu": mu, "sd": sd, "hidden": cli.hidden}, cli.save)
        print("saved", cli.save)


if __name__ == "__main__":
    main()
