# 共同 Baseline 與評估手冊

> 這份是全組的共同參考：怎麼跑 baseline、怎麼評估、應該得到多少，以及自己的方法要怎麼評估才能和別人比較。
> 實驗細節和發現在 [`experiments.md`](experiments.md)，環境建置在 [`neptune-setup.md`](neptune-setup.md)，計畫在 [`plan.md`](plan.md)。
> 最後更新：2026-11-30。

## 0. 三句話版本

1. **主要比較環境是 bus36（`bus36-MO-v0`）**，bus14 只用來除錯和快速驗證。
2. **所有成績都用 `scripts/evaluate.py`（或 `scripts/baselines.py`）在 test 切分的 58 個劇本上算**，不能引用訓練 log 裡的數字。
3. 每個方法**至少 3 個 seed**，報告平均存活率 ± 95% 信賴區間，並且和第 4 節的參考數字比較。
4. **分兩條賽道報告**：A. 只改接法；B. 接法 + redispatch（調整發電機出力）。B 的成績只能跟同樣加了 redispatch 的方法比，而且要附 redispatch 成本（見 3.3）。

## 1. 共同設定

> ⚠️ 下表的「建議設定」還沒經過組內確認（見 [`plan.md`](plan.md)「需要組內決定的事」）。確認前，報告裡兩種設定都列出來。

| 項目 | RL2Grid 原設定（和論文一致） | **建議設定** | 為什麼要改 |
|---|---|---|---|
| 環境 | `bus14` | **`bus36-MO-v0`** | bus14 上 Greedy、BC 都接近滿分，比不出差異（E1） |
| 動作清單 | difficulty 0（50 個動作，48 個在同一個變電站） | **AsprinChina 208 動作**（`data/bus36_asprin208_rl.npy`，涵蓋 25 個變電站） | 只換清單，Greedy 就從 0.108 翻倍到 0.202（E9） |
| 安全時做什麼（啟發式） | idle（什麼都不做） | **reconnect**（接回斷線、把變電站還原成原狀） | bus36 上 idle 的 PPO 學不起來（E3） |
| PPO 的 reward | 只算 agent 自己那一步 | **macro**（之後由啟發式代勞的安全步也算進去） | 原版 reward 會鼓勵 agent「一直被叫出來」（E11） |
| agent 何時出手 | max rho ≥ **0.95** | max rho ≥ **0.85** | 0.95 太晚，有用模擬的方法全部從 0.26–0.28 升到約 0.35（E13） |
| 訓練預算 | 時間（`--time-limit`） | **固定步數**（`--total-timesteps`） | 機器負載不同時，時間不公平（E7） |

對應的 RL2Grid 參數（第 3.2 節有完整指令）：

```
--env-id bus36-MO-v0 --action-type topology --difficulty 0 --action-file <專案>/data/bus36_asprin208_rl.npy
--use-heuristic True --heuristic-type reconnect --heuristic-reward macro --heuristic-threshold 0.85
--split-file <專案>/splits/bus36-MO-v0.json --total-timesteps 1000000 --seed {0,1,2}
```

`--action-file`、`--heuristic-reward`、`--heuristic-threshold`、`--split-file` 都是我們加的參數，要先套用 `patches/rl2grid-split.patch`（第 2 節）。這些參數都在環境這一層，**所有演算法（PPO、DQN、Lagrangian PPO……）都能用**。

## 2. 準備環境

- 機器：
  - **Mercury**（穩定，長時間訓練用）：專案在 `/extra_home2/frank/grid2op_final`。
  - **Neptune**（常當機，只跑短的、可重跑的工作）：專案在 `/extra_home/frank/grid2op_final`。
- 兩台都用 conda env `rl2grid`：`PY=~/miniconda3/envs/rl2grid/bin/python`。
- 自己從零建環境：照 [`neptune-setup.md`](neptune-setup.md) 第 1 節，再在 `RL2Grid/` 底下執行 `git apply ../patches/rl2grid-split.patch`。
- 所有腳本都用**相對於腳本位置**的路徑，請在 `scripts/` 底下執行。
- 跑長時間工作前先看 `uptime`、`top`，機器是共用的。我們的訓練一律加 `nice -n 10`。

### 資料切分（已固定，不要改）

| 環境 | train | val | test | 規則 |
|---|---|---|---|---|
| bus14 | 803 | 100 | 101 | 劇本編號 `i % 10 == 0` → test、`== 5` → val、其他 → train |
| bus36-MO-v0 | 460 | 58 | 58 | 同上 |

- 切分檔：`splits/bus14.json`、`splits/bus36-MO-v0.json`。
- 訓練時一定要加 `--split-file`，否則 RL2Grid 會從全部劇本抽樣，包括 test。
- 訓練中印出的 `Eval ...` 用的是 val。正式成績只用 test。

## 3. 怎麼跑

### 3.1 Baseline（不用訓練）

```bash
cd <專案>/scripts
PY=~/miniconda3/envs/rl2grid/bin/python
S=../splits/bus36-MO-v0.json

# Do-Nothing、Reconnect（只接回斷線）
$PY baselines.py --agent donothing --split $S --subset test --workers 8
$PY baselines.py --agent reconnect --split $S --subset test --workers 8

# Greedy：危險時把清單裡每個動作都模擬一次，選模擬後 max rho 最低的
$PY baselines.py --agent greedy --split $S --subset test --workers 8 \
    --action-file ../RL2Grid/env/action_spaces/bus36-MO-v0_action_space.npy --n-actions 50
$PY baselines.py --agent greedy --split $S --subset test --workers 8 \
    --action-file ../data/bus36_asprin208.npy --n-actions 100000 --out ../results/baseline_greedy_asprin208_bus36-MO-v0_test.json
#   （--n-actions 是「取清單前幾個」，設很大 = 整份清單都用）

# 專家（Greedy-208 + RL2Grid 的 reconnect 啟發式，和 RL agent 用同一個控制流程）
# 這是 BC 的老師，也是「建議設定」下最主要的非學習 baseline；--threshold 0.95 / 0.85 兩個都跑
$PY gen_bc_data.py --env-id bus36-MO-v0 --split $S --subset test --workers 12 --heuristic reconnect \
    --action-file ../data/bus36_asprin208_rl.npy --threshold 0.85 --out ../data/expert_bus36MO_asprin208_reco_thr0.85_test.npz
#   → 成績看最後印出的 expert_mean_survival

# MILP：每個變電站解一次 DC 潮流的 MILP（選 bus 1 / bus 2），最好的 3 個接法再用 AC 試算檢查
$PY milp_baseline.py --split $S --subset test --threshold 0.95 --n-verify 3 --workers 8

# RTE 的專家系統 ExpertAgent（要用另一個 conda env）
~/miniconda3/envs/rl2grid-expert/bin/python expert_agent_eval.py --split $S --subset test --grid IEEE118_R2 --workers 12
```

- `baselines.py` 的 greedy 在安全時只接回斷線；`gen_bc_data.py` 的專家用的是 RL2Grid 的 reconnect 啟發式，還會把變電站還原。後者和 RL agent 的條件完全相同，所以**和 RL 方法比較時用後者**。
- 結果存在 `results/baseline_*.json`：`summary` 是總結，`per_chronic` 是每個劇本的細節。

### 3.2 訓練自己的方法

以 PPO 為例，其他演算法把 `--alg` 換掉，再加上自己的參數：

```bash
cd <專案>/scripts
R=<專案的絕對路徑>
nice -n 10 ./launch_rl2grid.sh <log 名稱> --alg PPO --env-id bus36-MO-v0 --action-type topology --difficulty 0 \
    --action-file $R/data/bus36_asprin208_rl.npy --use-heuristic True --heuristic-type reconnect \
    --heuristic-reward macro --heuristic-threshold 0.85 \
    --n-envs 10 --n-steps 400 --eval-freq 4000 --track False --checkpoint True \
    --time-limit 2800 --total-timesteps 1000000 --snapshot-freq 50000 --seed 0 \
    --split-file $R/splits/bus36-MO-v0.json
```

- 必加：
  - `--checkpoint True`：訓練結束時存模型。最終模型叫 `RL2Grid/checkpoint/final_final_<run>.tar`。
  - `--snapshot-freq N`：每 N 步另存一份 `<run>_step<N>.tar`，用來畫學習曲線，當機時也不會全部白跑。
- `--time-limit 2800` 只是保險（上限 2800 分鐘），真正的預算是 `--total-timesteps`。
- 速度參考（Mercury，PPO，10 個環境）：bus36 每秒約 12–25 步，100 萬步約 14–24 小時；bus14 每秒約 4–24 步。
- 多個 run 同時啟動時，中間隔 20 秒，否則會在建立 `checkpoint/` 時撞在一起。
- 停止訓練：用 `kill <pid>`（`launch_rl2grid.sh` 會印出 pid），不要透過 ssh 用 `pkill -f`。

### 3.3 評估

```bash
cd <專案>/scripts
CK=../RL2Grid/checkpoint/final_final_<run>.tar
S=../splits/bus36-MO-v0.json

# (a) policy 自己出手，不模擬
$PY evaluate.py --ckpt $CK --split $S --subset test --workers 8
# (b) policy 排序 + 依序模擬、夠安全就停（目前最好的用法）
$PY evaluate.py --ckpt $CK --split $S --subset test --workers 8 --topk 209 --stop-rho 0.9
# (c) 賽道 B：再加上 redispatch 備案（清單裡沒有夠安全的接法時，最多調整 2 台發電機）
$PY evaluate.py --ckpt $CK --split $S --subset test --workers 8 --topk 209 --stop-rho 0.9 --redispatch 2
# 學習曲線：每個 snapshot 都在 test 上評估（已評估過的會跳過）
./eval_snapshots.sh <run 名稱> $S
```

- **賽道 B 的 baseline 也要加 redispatch**，才公平：`baselines.py --agent greedy ... --redispatch 2`、`milp_baseline.py ... --redispatch 2`。三支腳本共用同一個 `baselines.greedy_redispatch`。
  - 注意：`baselines.py` 的控制流程沒有「把變電站改回預設接法」，比 `evaluate.py` 弱很多（E15）。要在同一個控制流程下比 Greedy，用 `evaluate.py --list-order --topk <N+1>`（照清單順序，選模擬後 max rho 最低的）。
- 結果 JSON 的 `summary` 裡有 `redispatch_mwh_per_day`（每撐一天的調整量）和 `redispatch_cost_per_day`（調整量 × 各發電機單位成本，往上往下都算）。賽道 B 要一起報告。

- `--rho-threshold`（出手門檻）預設用 checkpoint 訓練時的 `--heuristic-threshold`，沒有的話是 0.95。要另外比較時可以手動指定。
- `--topk k`：模擬 policy 排名前 k 的動作。只加 `--topk` 時選模擬後 max rho 最低的；加上 `--stop-rho r` 時，照排序第一個模擬後 max rho < r 的動作就直接用。
- 結果存到 `results/ppo_<checkpoint 名稱>[_top<k>][_stop<r>][_thr<t>]_test.json`。
- bus36 test 一次約 1–7 分鐘（8–12 個 worker，越會撐、模擬越多就越久）。
- **評估本身沒有隨機性**：每個劇本的攻擊者 seed 固定（用劇本名稱算出來），policy 用 argmax。所以同一個模型評估兩次，結果一樣；seed 之間的差異只來自訓練。

### 3.4 不是 PPO 的方法要怎麼接

`evaluate.py` 目前只會讀 RL2Grid PPO 格式的 checkpoint（`alg/ppo/agent.py` 的 actor）。其他方法（DQN、Lagrangian PPO、GNN……）的做法：

1. **控制流程不要改**：`run_chronic()` 負責出手門檻、reconnect 啟發式、攻擊者 seed 和統計，所有方法共用。
2. **只換 `Policy` 類別**：
   - 寫一個有 `act(obs) -> (grid2op 動作, 模擬次數)` 的類別，取代 `Policy`。
   - 最簡單的做法是讓你的模型輸出「每個動作一個分數」：DQN 的 Q 值、actor 的 logits 都可以。這樣 `--topk` 和 `--stop-rho` 的排序和模擬邏輯可以直接沿用。
3. **觀測正規化**：RL2Grid 訓練時會用 `NormalizeObservation` 一邊跑一邊估計觀測的平均和變異數。評估時一定要用**訓練結束時的統計量**，不能重新估計，否則成績會差很多（bus14：0.871 → 0.205，E7）。我們的 PPO patch 會把它存在 checkpoint 的 `obs_rms`，其他演算法請照著 `alg/ppo/core.py` 裡 `get_obs_rms` 的用法一樣存下來。
4. 改好之後，先用第 4 節的參考 checkpoint 跑一次，確認數字和表上一樣，再評估自己的模型。

## 4. 參考數字（應該得到多少）

都是 test 的平均存活率（1.0 = 撐完整個劇本）± 95% 信賴區間。自己重跑 baseline 的結果應該完全一樣（評估沒有隨機性）；如果不一樣，表示設定有地方不同。

### 4.1 bus36-MO-v0（58 個 test 劇本）

| 方法 | 出手門檻 0.95 | 出手門檻 0.85 | 每步模擬次數（0.95 / 0.85） | 結果檔 / 出處 |
|---|---|---|---|---|
| Do-Nothing | 0.059 ± 0.011 | — | 0 | `baseline_donothing_bus36-MO-v0_test.json` |
| Reconnect（只接回斷線） | 0.100 ± 0.034 | — | 0 | `baseline_reconnect_bus36-MO-v0_test.json` |
| Greedy，RL2Grid 50 動作 | 0.108 ± 0.027 | 0.106（門檻 0.9）、0.098（門檻 0.8） | 0.73 | `baseline_greedy50_*.json` |
| Greedy，AsprinChina 208 動作（`baselines.py`） | 0.202 ± 0.046 | 還沒跑 | 2.2 | `baseline_greedy_asprin208_bus36-MO-v0_test.json` |
| **專家**：Greedy-208 + reconnect 啟發式（`gen_bc_data.py`） | **0.258** | **0.361** | 約 5 / 13.8 | E10、E13 |
| ExpertAgent（RTE 專家系統） | 0.245 ± 0.080 | 還沒跑 | — | `baseline_expertagent_*.json` |
| **MILP**：每個變電站解 DC 潮流 MILP，前 3 名用 AC 驗證（`milp_baseline.py`） | **0.262** ± 0.082 | 0.295 ± 0.087 | **0.08** / 0.22 | `baseline_milp_v3_thr*_bus36-MO-v0_test.json`、E14 |
| PPO + idle，RL2Grid 50 動作（126 萬步） | 0.061 | — | 0 | E3 |
| **PPO + 208 動作 + reconnect，原版 reward**（100 萬步，seed 0 / 1） | 0.198 / 0.117 | — | 0 | E11 |
| **PPO + 208 動作 + reconnect，macro reward**（100 萬步，seed 0 / 1 / 2） | **0.228 / 0.163 / 0.149**（平均 0.180） | 0.231（seed 0，門檻 0.9） | 0 | E11 |
| 同上 + 依序模擬、夠安全就停（`--topk 209 --stop-rho 0.9`） | 0.272 / 0.252 / 0.282（平均 0.269） | **0.402 / 0.412 / 0.432（平均 0.415）** | 2.7 / 3.0 | E13、E15 |
| PPO macro，**用門檻 0.85 訓練**（seed 0）；加上依序模擬 | 0.186（不模擬）| 0.383 | 0 / 2.8 | E13 |
| BC（模仿專家，3 個 seed 平均） | 0.162 | — | 0 | E10 |
| BC + 依序模擬、夠安全就停（3 個 seed 平均） | 0.281 | 0.351 | 2.7 / 3.3 | E10、E13 |
| 論文 RL2Grid Table 2（參考） | idle 0.03；PPO + idle 0.17；PPO + R 0.29 | — | — | 用 RL2Grid 原本的 50 動作、原版 reward |

注意：
- 除了特別註明的那一列，上面的 PPO 都是**用門檻 0.95 訓練**的。用 0.85 訓練並沒有比較好。
- 出手門檻 0.85 和停止門檻 0.9 已經在 val 上確認過是最好的組合（E15）。
- 只有 1 個 seed 的數字，CI 大約 ±0.08，差距小於這個就不能說誰比較好。

參考 checkpoint（在 Mercury 的 `RL2Grid/checkpoint/`）：

| 名稱 | 內容 |
|---|---|
| `final_final_PPO_bus36-MO-v0_T_0_0_H___1795869322_45222.tar` | PPO macro，100 萬步（test 0.228） |
| `final_final_PPO_bus36-MO-v0_T_0_0_H___1795869302_40898.tar` | PPO 原版，100 萬步（test 0.198） |
| `BC_bus36MO_asprin208_reco_e10.tar`（另有 `_s1`、`_s2`） | BC，模仿 0.95 的專家 |

### 4.1.1 其他 bus36 task（模型都在 bus36-MO-v0 上訓練，見 E16）

| 方法 | bus36-MO-v1（60 個 test 劇本） | bus36-M（288 個 test 劇本） |
|---|---|---|
| Do-Nothing / Reconnect | 0.083 / 0.173 | 0.259 / 0.385 |
| 專家，門檻 0.95 / 0.85 | 0.373 / 0.375 | （跑中） |
| MILP，門檻 0.85 | 0.367 | （跑中） |
| PPO macro（seed 1）+ 依序模擬，門檻 0.85 | **0.423** | **0.732** |

評估其他 task 時要加上 `--env-id <task>`；bus36-MO-v1 還要加 `--action-file data/bus36_asprin208_rl_icaps.npy`（`convert_action_list.py` 轉出來的）。

### 4.2 bus14（101 個 test 劇本，只當除錯和快速驗證用）

| 方法 | test 存活率 | 出處 |
|---|---|---|
| Do-Nothing / Reconnect | 0.183 ± 0.033 | `baseline_donothing_bus14_test.json` |
| Greedy，50 動作 | 0.991 ± 0.017 | `baseline_greedy50_bus14_test.json` |
| PPO + idle，原版 reward，30 萬步（seed 0 / 1） | 0.475 / 0.826 | E11 |
| PPO + idle，macro reward，30 萬步（seed 0 / 1） | 0.978 / 0.992 | E11 |
| BC（模仿 Greedy） | 0.987 | E4 |
| 論文 | Do-Nothing 0.18；PPO + idle 0.99 | |

如果你的 bus14 Do-Nothing 不是 0.183，或 Greedy 不是 0.991，先檢查環境和 patch。

## 5. 報告時要附的東西

每個方法請在 `experiments.md` 填一列（或給我們數字），格式：

| 欄位 | 說明 |
|---|---|
| 方法和設定 | 演算法、出手門檻、reward（原版 / macro）、動作清單、訓練步數 |
| test 存活率 | 3 個 seed 各自的數字 + 平均 |
| 加上模擬 | `--topk 209 --stop-rho 0.9` 的存活率和每步模擬次數 |
| 學習曲線 | `eval_snapshots.sh` 的輸出（每 5 萬或 10 萬步一點） |
| 其他指標 | 結果 JSON 裡都有：`full_completion_rate`（完整撐完的比例）、`mean_overload_steps`（過載步數）、`mean_actions`（實際動作次數）、`mean_decisions`（被叫出來決策的次數） |

比較的基準：
- **不模擬**的方法和「PPO macro」（0.228）比。
- **有模擬**的方法和「專家」（同一個門檻下）以及「BC + 依序模擬」比，同時要報告每步模擬次數。

## 6. 檢查清單和常見錯誤

- [ ] 訓練有加 `--split-file`。沒加的話會用到 test 劇本，成績不能用。
- [ ] 成績來自 `evaluate.py` / `baselines.py` 在 **test** 上跑，不是訓練 log 的 `Eval ... survival=`。訓練 log 的雜訊非常大，可能高估也可能低估（E7）。
- [ ] 評估用的是訓練時存下來的觀測正規化統計量，`summary` 裡要看到 `"obs_norm": "checkpoint"`。
- [ ] 訓練預算用 `--total-timesteps`，所有方法相同。
- [ ] 至少 3 個 seed（`--seed 0/1/2`）。同設定不同 seed 可以差很多：bus14 原版 PPO 是 0.475 vs 0.826。
- [ ] 報告時寫清楚出手門檻（0.95 或 0.85）。這個設定對成績的影響比大部分演算法改良都大。
- [ ] 環境、動作清單、reward、評估腳本**不要私下改**；要改就全組一起改，並更新這份文件。
- [ ] 寫清楚是賽道 A（只改接法）還是賽道 B（加 redispatch）。B 的成績不能跟 RL2Grid 論文（只改接法）的數字比。
- 還沒有的指標：L2RPN 官方分數、完整的營運成本（目前只有 redispatch 的部分，`overview.md` §6.3）。
