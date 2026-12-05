"""Direction B, step 1: behavior cloning of the greedy expert into RL2Grid's PPO actor.

Trains the actor (same architecture as RL2Grid PPO) with cross-entropy on gen_bc_data.py output and saves an
RL2Grid-style checkpoint with frozen observation statistics, so evaluate.py can score it directly and PPO can
start from it. Network sizes and env settings are copied from a template PPO checkpoint of the same env.

Usage:
  python bc_pretrain.py --data ../data/bc_bus14_d0_train.npz \
      --template-ckpt ../RL2Grid/checkpoint/<ppo run on the same env>.tar --out ../RL2Grid/checkpoint/BC_bus14_d0.tar

--loss safe-set (data from gen_selfimit_data.py --label-k/--label-random): maximize the probability mass on the set
of actions whose simulation was safe, -log sum_{i safe} p_i, instead of the cross-entropy on the one action the
teacher played (decisions without any safe action keep the cross-entropy). --ce-weight adds the teacher's choice back.
"""
import argparse
import json
import os
import sys
import warnings
from types import SimpleNamespace

import numpy as np

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "RL2Grid"))

import torch as th  # noqa: E402
import torch.nn.functional as F  # noqa: E402

from alg.ppo.agent import Agent  # noqa: E402

NORM_EPS = 1e-8  # gymnasium 0.29 NormalizeObservation epsilon


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--template-ckpt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--holdout", type=float, default=0.1, help="fraction of chronics held out to measure accuracy")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--loss", default="ce", choices=["ce", "safe-set"])
    ap.add_argument("--ce-weight", type=float, default=0.0, help="with --loss safe-set: weight of the cross-entropy on the teacher's action")
    ap.add_argument("--heuristic", default="", choices=["", "idle", "reconnect"],
                    help="override the template's heuristic_type (must match how the data was generated)")
    cli = ap.parse_args()
    th.manual_seed(cli.seed)
    rng = np.random.default_rng(cli.seed)

    data = np.load(cli.data)
    obs, act, chronic = data["obs"].astype(np.float64), data["act"], data["chronic"]
    template = th.load(cli.template_ckpt, map_location="cpu", weights_only=False)
    args = template["args"]
    if cli.heuristic:
        args.heuristic_type = cli.heuristic
    n_actions = template["actor"][list(template["actor"])[-1]].shape[0]  # bias of the last actor layer

    # observation statistics in the format our RL2Grid patch stores: one (mean, var, count) per env
    mean, var = obs.mean(0), obs.var(0)
    x = th.as_tensor((obs - mean) / np.sqrt(var + NORM_EPS), dtype=th.float32)
    y = th.as_tensor(act)
    if cli.loss == "safe-set":
        safe = th.as_tensor(data["safe"])
        has_safe = safe.any(1)

    names = np.unique(chronic)
    held = set(rng.choice(names, size=max(1, int(len(names) * cli.holdout)), replace=False))
    is_val = np.array([c in held for c in chronic])
    tr, va = np.flatnonzero(~is_val), np.flatnonzero(is_val)

    spaces = SimpleNamespace(single_observation_space=SimpleNamespace(shape=(obs.shape[1],)),
                             single_action_space=SimpleNamespace(n=n_actions))
    agent = Agent(spaces, args, continuous_actions=False)
    optim = th.optim.Adam(agent.actor.parameters(), lr=cli.lr)

    def accuracy(idx):
        """Top-1 = teacher's action (ce) / top-1 is a safe action, on decisions that have one (safe-set)."""
        with th.no_grad():
            if not len(idx):
                return float("nan")
            top = agent.actor(x[idx]).argmax(1)
            if cli.loss == "ce":
                return float((top == y[idx]).float().mean())
            ok = safe[idx].gather(1, top[:, None]).squeeze(1)
            return float(ok[has_safe[idx]].float().mean())

    for epoch in range(cli.epochs):
        perm = rng.permutation(tr)
        for i in range(0, len(perm), cli.batch_size):
            b = perm[i: i + cli.batch_size]
            logits = agent.actor(x[b])
            if cli.loss == "ce":
                loss = F.cross_entropy(logits, y[b])
            else:
                logp = F.log_softmax(logits, -1)
                set_lp = th.logsumexp(logp.masked_fill(~safe[b], -float("inf")), -1)
                ce = -logp.gather(1, y[b][:, None]).squeeze(1)
                per = th.where(has_safe[b], -set_lp, ce) + cli.ce_weight * ce
                loss = per.mean()
            optim.zero_grad()
            loss.backward()
            optim.step()
        if (epoch + 1) % 10 == 0:
            print(f"epoch {epoch + 1}: loss {loss.item():.3f}, train acc {accuracy(tr):.3f}, "
                  f"held-out acc {accuracy(va):.3f}", flush=True)

    # majority-class accuracy, to read the numbers above against
    majority = np.bincount(act[tr]).argmax()
    th.save({
        "global_step": 0,
        "args": args,
        "actor": agent.actor.state_dict(),
        "critic": agent.critic.state_dict(),
        "obs_rms": [(mean, var, float(len(obs)))],
        "bc": {"data": cli.data, "n_samples": int(len(act)), "train_acc": accuracy(tr), "heldout_acc": accuracy(va),
               "majority_acc": float((act[va] == majority).mean()) if len(va) else float("nan")},
    }, cli.out)
    print(json.dumps(th.load(cli.out, weights_only=False)["bc"], indent=1))
    print("saved", cli.out)


if __name__ == "__main__":
    main()
