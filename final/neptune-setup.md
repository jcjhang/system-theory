# Neptune 環境建置與使用說明

> 這份只講環境、腳本和操作方式。所有實驗結果和發現都在 [`experiments.md`](experiments.md)。

## 1. 環境

| 項目 | 內容 |
|---|---|
| 機器 | Neptune（i9-12900K 16 核 / 24 執行緒、62 GB RAM、2× RTX 3090 24 GB、Ubuntu 22.04） |
| 專案目錄 | `/extra_home/frank/grid2op_final/`（`/home/frank` 本來就連到 `/extra_home/frank`，不佔根目錄） |
| Conda 環境 | `rl2grid`（`~/miniconda3/envs/rl2grid`，Python 3.12） |
| 主要套件 | grid2op 1.11.0、lightsim2grid 0.9.0、torch 2.4.1+cu121（CUDA 可用）、gymnasium 0.29.1、stable-baselines3 2.3.2 |
| 資料集 | `~/data_grid2op/`：`l2rpn_case14_sandbox`（310 MB）、`l2rpn_neurips_2020_track1_small`（869 MB） |

### 安裝時踩到的坑（已解決）
- **`pkg_resources` 不見**：grid2op 1.11 需要舊版 setuptools → `pip install "setuptools<70"`
- **pandapower 報 `assignment destination is read-only`**：pandas 3 預設 copy-on-write，和 pandapower 2.14 不相容 → `pip install "pandas<2.3"`
- **numba**：裝了可以加速 pandapower backend
- RL2Grid 要先解壓 `env/action_spaces.zip`（已完成）

### 重建環境的指令
```bash
conda create -n rl2grid python=3.12 -y
PY=~/miniconda3/envs/rl2grid/bin/python
$PY -m pip install "torch==2.4.1" --index-url https://download.pytorch.org/whl/cu121
$PY -m pip install "grid2op==1.11.0" "lightsim2grid==0.9.0" "gymnasium==0.29.1" \
    "stable-baselines3==2.3.2" "scipy==1.11.4" "pandas<2.3" "numpy<2.1" "setuptools<70" \
    numba tensorboard wandb
cd /extra_home/frank/grid2op_final && git clone https://github.com/emarche/RL2Grid.git
cd RL2Grid && $PY -m pip install --no-deps -e . && (cd env && unzip action_spaces.zip)
# 套用我們的修改（先把本機 repo 的 patches/rl2grid-split.patch 複製到 Neptune）
git apply /path/to/rl2grid-split.patch
```

## 2. 目錄結構（Neptune 上）

```
/extra_home/frank/grid2op_final/
├── RL2Grid/        # 官方程式碼 + 我們的修改（diff 在本機 repo 的 patches/rl2grid-split.patch）
│   └── checkpoint/ # 訓練出的模型（*_step<N>.tar 是 snapshot、BC_*.tar 是 BC 模型）
├── scripts/        # 我們自己的腳本（本機 repo 的 scripts/ 有同一份）
├── splits/         # 固定的 train/val/test chronics 切分
├── data/           # 模仿學習資料（gen_bc_data.py 產生）
├── results/        # 評估結果（JSON，含每個 chronic 的細節；本機 repo 的 results/ 有同步）
└── logs/           # 訓練 log
```

## 3. 腳本說明（`scripts/`）

| 腳本 | 用途 |
|---|---|
| `make_split.py` | 產生固定切分：chronic 編號 `i % 10 == 0` → test、`== 5` → val、其餘 → train |
| `baselines.py` | 在指定切分上平行評估 baseline（每個 chronic 固定 seed，可重現）：<br>`donothing`、`reconnect`、`greedy`（危險時對動作集逐一 `simulate()`，選 max `rho` 最低者）、<br>`n1greedy`（greedy + 每 N 步檢查「可被攻擊的線路斷掉」的最壞情況，預先調整） |
| `evaluate.py` | 在指定切分上**逐一**評估 RL2Grid 訓練出的 PPO / BC checkpoint（拓撲任務、idle 啟發式），輸出和 baseline 相同格式。`--topk k`：policy 提出前 k 個動作、各 `simulate()` 一次、選最安全的（N1 雛形）。checkpoint 有存正規化統計量時可平行（`--workers`） |
| `eval_snapshots.sh` | 對一個 run 的所有 snapshot 在 test 上評估，印出學習曲線（已評估過的會跳過） |
| `launch_rl2grid.sh` | 背景啟動 RL2Grid 訓練（`nohup`、不緩衝輸出）：`launch_rl2grid.sh <log名> --alg PPO --env-id bus14 ...` |
| `patch_split.py` | 給 RL2Grid 加上 `--split-file` 參數（已套用） |
| `patch_sampling_fix.py` | 修正 grid2op 1.11 在設了 chronic filter 時抽樣錯誤的 bug（已套用，見第 4 節） |
| `check_split_filter.py` | 驗證套用切分後，訓練/評估環境只會抽到對應的 chronics，並計算抽到幾個不同的 chronic（`--n-resets=200`） |
| `gen_bc_data.py` | 方向 B：在 RL 的控制流程裡跑 Greedy 專家（只在 max rho ≥ 0.95 時決策），記錄（RL2Grid 觀測向量, 動作編號） |
| `bc_pretrain.py` | 方向 B：用上面的資料以 cross-entropy 訓練 PPO actor（架構同 RL2Grid），輸出 RL2Grid 格式 checkpoint（含正規化統計量），可直接用 `evaluate.py` 評估，或用 `--init-actor` 當 PPO 起點 |
| `diag_eval_gap.py` | 用 RL2Grid 自己的評估流程跑 checkpoint，逐 episode 印出 chronic 名稱和存活率 |
| `bench_env.py`、`bench_rl2grid_env.py`、`ablate_env_speed.py`、`ablate_wrapper.py` | 速度量測與分析 |
| `diag_gameover.py` | 印出 episode 結束的原因（用 do-nothing 跑） |

範例：
```bash
cd /extra_home/frank/grid2op_final/scripts
PY=~/miniconda3/envs/rl2grid/bin/python

# baseline
$PY baselines.py --agent greedy --n-actions 50 \
    --action-file ../RL2Grid/env/action_spaces/bus14_action_space.npy \
    --split ../splits/bus14.json --subset test --workers 12

# 訓練（只用 train 切分；訓練中的評估用 val 切分）
./launch_rl2grid.sh my_run --alg PPO --env-id bus14 --action-type topology --difficulty 0 \
    --n-envs 10 --n-steps 400 --eval-freq 4000 --use-heuristic True --heuristic-type idle \
    --track False --checkpoint True --time-limit 360 --snapshot-freq 20000 \
    --split-file /extra_home/frank/grid2op_final/splits/bus14.json

# 方向 B：產生 Greedy 示範資料 → BC → 從 BC 開始 PPO
$PY gen_bc_data.py --env-id bus14 --split ../splits/bus14.json --subset train --workers 6 --out ../data/bc_bus14_d0_train.npz
$PY bc_pretrain.py --data ../data/bc_bus14_d0_train.npz \
    --template-ckpt ../RL2Grid/checkpoint/<同環境的任一 PPO checkpoint>.tar --out ../RL2Grid/checkpoint/BC_bus14_d0.tar
./launch_rl2grid.sh my_bc_run ...（同上的參數） --init-actor /extra_home/frank/grid2op_final/RL2Grid/checkpoint/BC_bus14_d0.tar

# 評估訓練好的模型（test 切分）
$PY evaluate.py --ckpt ../RL2Grid/checkpoint/<run>.tar --split ../splits/bus14.json --subset test
```

注意事項：
- RL2Grid 要求 `--n-steps` 是 `--n-envs` 的倍數，`--eval-freq` 也是。
- RL2Grid 原本**只在訓練結束時存 checkpoint**。我們加了 `--snapshot-freq N`：每 N 步另存一份 `RL2Grid/checkpoint/<run>_step<N>.tar`，裡面也存了每個訓練環境的觀測正規化統計量（`obs_rms`）。`evaluate.py` 讀到 `obs_rms` 就直接用（凍結，不再更新），沒有才退回線上估計。
- `--time-limit` 上限是 2800 分鐘（約 46 小時），`main.py` 裡有 assert。
- 所有對 RL2Grid 的修改（切分、抽樣修正、snapshot）都在 `patches/rl2grid-split.patch`，在 RL2Grid 目錄下 `git apply` 即可。
- 不要用 `pkill -f "main.py ..."` 透過 ssh 停止訓練，它會連 ssh 指令本身一起砍掉；改用 `kill <pid>`（`launch_rl2grid.sh` 會印出 pid）。

## 4. 固定切分

| 環境 | Grid2Op 資料集 | train | val | test | 每個 episode 步數 |
|---|---|---|---|---|---|
| bus14 | `l2rpn_case14_sandbox` | 803 | 100 | 101 | 8,064（28 天） |
| bus36-MO-v0 | `l2rpn_neurips_2020_track1_small` | 460 | 58 | 58 | 8,062 |

- RL2Grid 原本的訓練與評估都從**全部** chronics 隨機抽，沒有測試集。我們加了 `--split-file` 參數，訓練環境只用 train、訓練中的評估只用 val。已驗證不會抽到 test。
- 設了切分後會觸發 grid2op 1.11 的一個抽樣 bug，已用 `patch_sampling_fix.py` 修正，細節見 [`experiments.md` E7](experiments.md#e7)。
- 正式成績一律用 `evaluate.py` 在 test 上跑，不要看訓練 log 的 `Eval ... survival=`（原因見 [E7](experiments.md#e7)）。

## 5. 速度實測（單一 process，機器閒置時）

| | bus14 | bus36-MO-v0 |
|---|---|---|
| 原始 `step()` | 約 1,600 步/秒（0.62 ms） | 約 290 步/秒（3.5 ms） |
| `simulate()` | 約 1,050 次/秒（0.95 ms） | 約 240 次/秒（4.1 ms） |
| RL2Grid 設定下的 Grid2Op 環境 | 約 1,500 步/秒 | 未測 |
| RL2Grid `reset()`（含 idle 往前跳） | 約 370 ms | 未測 |

- 訓練時實際的速度（決策步/秒）：bus14 約 15、bus36-MO 約 23；機器被其他人占滿時會掉到 4。分析見 [`experiments.md` E7](experiments.md#e7)。
- PPO 要訓練到論文水準需要以「天」計算（論文每個 run 48 小時），長時間實驗前請先看一下 `uptime` 和 `top`，避免和其他使用者搶 CPU。

## 6. 實驗結果

見 [`experiments.md`](experiments.md)。目前正在 Neptune 上跑的訓練和下一步也列在那裡。

查看正在跑的訓練：
```bash
ps -eo pid,etime,cmd | grep "main.py" | grep -v grep | cut -c1-120
grep -E "^Eval|^SPS" /extra_home/frank/grid2op_final/logs/<log名>.log | tail
# 學習曲線（每個 snapshot 在完整 test 上評估）
/extra_home/frank/grid2op_final/scripts/eval_snapshots.sh <run 名稱前綴> ../splits/<env>.json
```
