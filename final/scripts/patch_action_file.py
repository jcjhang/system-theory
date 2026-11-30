"""Add --action-file to RL2Grid: use a custom list of vectorized topology actions (row 0 must be do-nothing).
Usage: python patch_action_file.py <RL2Grid dir>"""
import sys

root = sys.argv[1]


def rep(path, a, b):
    p = f"{root}/{path}"
    s = open(p).read()
    assert s.count(a) == 1, (path, a[:60])
    open(p, "w").write(s.replace(a, b))


rep("env/config.py",
    '    parser.add_argument("--heuristic-reward",',
    '    parser.add_argument("--action-file", type=str, default="", help="custom .npy of vectorized topology actions (row 0 = do nothing); overrides --difficulty")\n'
    '    parser.add_argument("--heuristic-reward",')
rep("env/utils.py",
    "            loaded_action_space = np.load(f\"{ENV_DIR}/action_spaces/{env_id}_action_space.npy\", allow_pickle=True)\n\n"
    "            # Increase the action_space size exponentially (from 50) based on difficulty\n"
    "            n_actions = np.geomspace(50, len(loaded_action_space), num=max_difficulty).astype(int)\n"
    "            gym_env.action_space = DiscreteActSpace(\n"
    "                g2op_env.action_space,\n"
    "                action_list=loaded_action_space[:n_actions[difficulty]]\n"
    "            )\n",
    "            if getattr(args, 'action_file', ''):     # Custom action list (added for our project)\n"
    "                action_list = np.load(args.action_file, allow_pickle=True)\n"
    "            else:\n"
    "                loaded_action_space = np.load(f\"{ENV_DIR}/action_spaces/{env_id}_action_space.npy\", allow_pickle=True)\n\n"
    "                # Increase the action_space size exponentially (from 50) based on difficulty\n"
    "                n_actions = np.geomspace(50, len(loaded_action_space), num=max_difficulty).astype(int)\n"
    "                action_list = loaded_action_space[:n_actions[difficulty]]\n"
    "            gym_env.action_space = DiscreteActSpace(\n"
    "                g2op_env.action_space,\n"
    "                action_list=action_list\n"
    "            )\n")
print("patched")
