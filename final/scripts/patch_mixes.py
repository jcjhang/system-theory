"""Train on several mixes of a MultiMix dataset (bus118: l2rpn_neurips_2020_track2 x1 ... x3): --mixes x1,x1.5,...

Vector env i uses mix mixes[i % len(mixes)] (loaded from its folder, like evaluate.py / baselines.py do), and
--split-file may contain "{mix}" so each env only sees the train chronics of its own mix (splits/bus118-M-{mix}.json).
The main env and the eval env use the first mix. The mixes scale production differently, so the observation bounds
differ and gymnasium refuses to batch the envs: with --mixes the bounds are set to +-inf (PPO only uses normalized
observations, never the bounds).
Run from the RL2Grid directory: python ../scripts/patch_mixes.py
"""
cfg = "env/config.py"
s = open(cfg).read()
if "--mixes" not in s:
    anchor = '    parser.add_argument("--split-file"'
    assert anchor in s
    s = s.replace(anchor, '    parser.add_argument("--mixes", type=str, default="", help="MultiMix: comma-separated mixes, one per vector env (round robin)")\n' + anchor, 1)
    open(cfg, "w").write(s)

utils = "env/utils.py"
s = open(utils).read()
if "args.mixes" not in s:
    for old, new in [
        ("""    g2op_env = grid2op.make(
        env_config[env_id]['grid2op_id'], """,
         """    g2op_id, split_file = env_config[env_id]['grid2op_id'], getattr(args, 'split_file', '')
    if getattr(args, 'mixes', ''):  # one mix of a MultiMix dataset per vector env (added for our project)
        mix = args.mixes.split(',')[idx % len(args.mixes.split(','))]
        g2op_id = os.path.join(grid2op.get_current_local_dir(), g2op_id, f"{g2op_id.replace('_small', '')}_{mix}")
        split_file = split_file.replace('{mix}', mix)
    g2op_env = grid2op.make(
        g2op_id, """),
        ("""    if getattr(args, 'split_file', ''):
        with open(args.split_file) as f:""",
         """    if split_file:
        with open(split_file) as f:"""),
        ("""    # Use (or not) the CMDP versions of the tasks""",
         """    if getattr(args, 'mixes', ''):  # same (unbounded) observation space for every mix
        gym_env.observation_space.low[:] = -np.inf
        gym_env.observation_space.high[:] = np.inf

    # Use (or not) the CMDP versions of the tasks"""),
    ]:
        assert s.count(old) == 1, old[:60]
        s = s.replace(old, new)
    open(utils, "w").write(s)
print("patched")
