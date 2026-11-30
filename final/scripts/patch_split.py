"""Patch RL2Grid so training uses only the train split and in-training eval uses the val split."""
import sys

root = sys.argv[1]

cfg = f"{root}/env/config.py"
t = open(cfg).read()
anchor = '    parser.add_argument("--constraints-type"'
add = (
    '    # Fixed chronic split (added for our project): train envs use --train-subset, eval env uses --eval-subset\n'
    '    parser.add_argument("--split-file", type=str, default="", help="JSON file with train/val/test chronic names")\n'
    '    parser.add_argument("--train-subset", type=str, default="train", help="Split subset used by training envs")\n'
    '    parser.add_argument("--eval-subset", type=str, default="val", help="Split subset used by the eval env")\n'
)
assert anchor in t and "--split-file" not in t
t = t.replace(anchor, add + anchor, 1)
open(cfg, "w").write(t)

utl = f"{root}/env/utils.py"
t = open(utl).read()
anchor = "    cr = g2op_env.get_reward_instance()"
add = (
    "    # Restrict chronics to a fixed split (added for our project)\n"
    "    if getattr(args, 'split_file', ''):\n"
    "        with open(args.split_file) as f:\n"
    "            allowed = set(json.load(f)[args.eval_subset if eval_env else args.train_subset])\n"
    "        g2op_env.chronics_handler.set_filter(lambda path: os.path.basename(path) in allowed)\n"
    "        g2op_env.chronics_handler.reset()\n"
    "\n"
)
assert anchor in t and "split_file" not in t
t = t.replace(anchor, add + anchor, 1)
open(utl, "w").write(t)
print("patched", cfg, utl)
