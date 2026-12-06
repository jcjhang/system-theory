"""Long-term safety model from counterfactual rollouts (gen_counterfactual.py): can a model tell which safe
candidate keeps the grid alive for the next day?

Each sample is (observation after a candidate action, alive after --horizon steps). The first safe candidate of each
state is dropped: it is the action the original trajectory played, and states were sampled before that trajectory's
failure, so its label is biased (experiments.md E23-B). A small MLP is trained with 5-fold cross-validation grouped by
chronic, and evaluated where it matters: within a state, does the candidate it ranks first survive more often than a
random one (or the lowest simulated max rho, or the policy's order)?
Usage:
  python train_cf_model.py --data ../data/cf_ppo_s0_rd2_train.npz [--save ../data/cf_model.pt]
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


def pick_scores(keys, alive, score):
    """Alive rate of the top-scored candidate per state (all states, and states with mixed outcomes)."""
    out_all, out_mixed = [], []
    for k in np.unique(keys):
        m = np.flatnonzero(keys == k)
        if len(m) < 2:
            continue
        a = alive[m][np.argmax(score[m])]
        out_all.append(a)
        if 0 < alive[m].sum() < len(m):
            out_mixed.append(a)
    return out_all, out_mixed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--hidden", type=int, default=128)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--save", default="", help="also train on all data and save the model with its normalization")
    cli = ap.parse_args()

    d = np.load(cli.data)
    keys = np.array([f"{c}/{s}" for c, s in zip(d["chronic"], d["state"])])
    # drop the first safe candidate of each state (the replayed original action, biased label)
    keep = np.ones(len(keys), bool)
    for k in np.unique(keys):
        m = np.flatnonzero(keys == k)
        keep[m[np.argmin(d["rank"][m])]] = False
    x = np.concatenate([d["x"], d["rho"][:, None]], axis=1)[keep]
    y = d["alive"][keep].astype(np.float32)
    keys, rank, rho, chronic = keys[keep], d["rank"][keep], d["rho"][keep], d["chronic"][keep]

    chronics = np.unique(chronic)
    rng = np.random.default_rng(0)
    fold_of = dict(zip(rng.permutation(chronics), np.arange(len(chronics)) % cli.folds))
    fold = np.array([fold_of[c] for c in chronic])
    pred = np.zeros(len(y))
    for f in range(cli.folds):
        tr, te = fold != f, fold == f
        mu, sd = x[tr].mean(0), x[tr].std(0) + 1e-6
        model = fit((x[tr] - mu) / sd, y[tr], cli, seed=f)
        with th.no_grad():
            pred[te] = model(th.as_tensor((x[te] - mu) / sd, dtype=th.float32)).squeeze(1).numpy()

    res = {}
    rng = np.random.default_rng(1)
    for name, score in [("model", pred), ("lowest_sim_rho", -rho), ("policy_order", -rank.astype(float)),
                        ("random", rng.random(len(y)))]:
        a, m = pick_scores(keys, y, score)
        res[name] = {"all_states": round(float(np.mean(a)), 3), "mixed_states": round(float(np.mean(m)), 3)}
    oracle, _ = pick_scores(keys, y, y + 1e-3 * rng.random(len(y)))
    res["oracle"] = {"all_states": round(float(np.mean(oracle)), 3)}
    # sample-level AUC of the held-out predictions
    order = np.argsort(pred)
    ranks = np.empty(len(pred)); ranks[order] = np.arange(len(pred))
    npos = y.sum()
    auc = (ranks[y == 1].sum() - npos * (npos - 1) / 2) / (npos * (len(y) - npos))
    print(json.dumps({"n_samples": int(len(y)), "n_states": int(len(np.unique(keys))), "heldout_auc": round(float(auc), 3),
                      "pick_alive_rate": res}, indent=1))

    if cli.save:
        mu, sd = x.mean(0), x.std(0) + 1e-6
        model = fit((x - mu) / sd, y, cli, seed=0)
        th.save({"state_dict": model.state_dict(), "mu": mu, "sd": sd, "hidden": cli.hidden}, cli.save)
        print("saved", cli.save)


if __name__ == "__main__":
    main()
