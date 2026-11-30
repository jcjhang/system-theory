"""Add --init-critic to RL2Grid's PPO: with --init-actor, also load the checkpoint's critic.

Used to continue a finished PPO run as a new run (fresh lr schedule) instead of RL2Grid's resume,
which keeps the old total_timesteps and therefore an lr already annealed to zero.
Run from the RL2Grid directory: python ../scripts/patch_init_critic.py
"""

cfg = "alg/ppo/config.py"
s = open(cfg).read()
if "--init-critic" not in s:
    anchor = '    parser.add_argument("--init-actor"'
    assert anchor in s
    s = s.replace(anchor, '    parser.add_argument("--init-critic", type=str2bool, default=False, '
                          'help="With --init-actor: also load its critic (continue a finished PPO run)")\n' + anchor, 1)
    open(cfg, "w").write(s)

core = "alg/ppo/core.py"
s = open(core).read()
if "init_critic" not in s:
    anchor = "            agent.actor.load_state_dict(init['actor'])\n"
    assert anchor in s
    s = s.replace(anchor, anchor + "            if getattr(args, 'init_critic', False):\n"
                                   "                agent.critic.load_state_dict(init['critic'])\n", 1)
    open(core, "w").write(s)
print("patched")
