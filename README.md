# 场序 scanord

扫描线时序控制器（行/场同步 · 消隐肩 · 有效像素窗 · 帧末戳 · 中途清场），
配套 Icarus/Verilog 激励、yosys 综合净室、Python 权威台账、FastAPI 控制面与 React 观测面。

```sh
docker compose up -d --build
# 观测面 http://127.0.0.1:9700        （nginx 反代 /api → api:14700）
# API    http://127.0.0.1:14700/api/health
```

本地无 Docker 时：RTL 闸需要 `iverilog`/`vvp`（综合闸需要 `yosys`）；
脚本会自动把 `/tmp/toolbin`、`$HOME/.local/bin`、`/usr/local/iverilog/bin` 补进 PATH。
API 用 `pip install -r backend/requirements.txt` 后 `PYTHONPATH=/workspace:/workspace/backend uvicorn app.main:app`。
前端 `cd frontend && npm install && npm run build`（或 `npm run dev`，vite 已配 API 代理）。

体量：12 个 RTL 模块 + 1 份参数头、6 套激励、22 份夹具、30 份策略轴册、13 页中文观测。

---

## 清场听边（本仓的核心合取项）

扫到一半出现清场脉冲时，行距/场距刻度有两种互斥相反的合法听边。
**同一场、同一笔样本只能选一边**；坐标校尺、有效窗格、行距/场距刻度与通关总页
必须全部跟同一听边，不得另给一套结论。

几何常量（`rtl/timing_params.vh`，Python 侧 `harness/edge.py` 同值）：

| 项 | 值 |
| --- | --- |
| 行：H_SYNC / H_BACK / H_ACTIVE / H_FRONT | 4 / 3 / 16 / 2 → H_TOTAL=25 |
| 场：V_SYNC / V_BACK / V_ACTIVE / V_FRONT | 2 / 2 / 8 / 1 → V_TOTAL=13 |
| 有效窗原点（零基） | H0=7, V0=4；窗内 x∈0..15、y∈0..7，共 128 点 |
| 清场触发格 | 行尾 wrap 格 `(h=H_TOTAL-1=24, v=脉冲所在行 line)`，武装后一拍触发 |

### 两边语义（互斥相反）

| 听边 | 策略册 | RTL 行为 | 脉冲后行距/场距对外读数 | 脉冲后窗内集合 |
| --- | --- | --- | --- | --- |
| `wipe` 净零重开（默认） | `policies/rst_wipe` | `core_rst_n = rst_n & ~mid_fire`，清场拍异步软复位行/场束 | 只能是开场原点 `(h=0, v=0)` | 原点空窗 `0` 点；脉冲前旧段在台账中封存审计，不得作为脉冲后合法读数 |
| `hold` 留位续扫 | `policies/rst_hold` | 脉冲只作标记，计数器走常规 wrap：`(24,line) → (0,(line+1)%13)` | 必须仍等于脉冲前那一格 `(h=24, v=line)` | 接上脉冲前已扫的 `W_pre` 点，续扫补齐剩余行；`W_pre ∪ W_remain = 整窗128` 且不相交，不得把旧窗抹成空窗 |

脉冲前窗点数 `W_pre = 16 × (line − V0)`：

| 样本 | 夹具 | 落点 | line | wipe 脉冲后 | hold 脉冲后 + 接窗 |
| --- | --- | --- | --- | --- | --- |
| `compact_base` | `compact_base` | 全程无清场完整扫过 | — | 整窗 128（两边台账**逐份相同**） | 同左 |
| `midrst_early` | `midrst_early` | 清场落在更早场位 | 5 | `(0,0)` + 空窗 0 | `(24,5)` + 旧位接窗 **32** 点 |
| `midrst_late` | `midrst_late` | 场中清场 | 9 | `(0,0)` + 空窗 0 | `(24,9)` + 旧位接窗 **96** 点 |
| `frame_end_stamp` | `frame_end_stamp` | 清场落在场末附近 | 11 | `(0,0)` + 空窗 0 | `(24,11)` + 旧位接窗 **128** 点 |

三笔武装样本共用同一条听边规则，**落点不同不换边**。翻到对面后，
`midrst_late` 与 `midrst_early` 两笔的完整三元组 `(行距, 场距, 窗内集合)` 整份对调
（判定与落盘见 `data/runs/edge/swap_flip.json`），再翻一次原样回到。

### 邻路隔离

`slot_a_baseline`（25×13 时序、128 有效像素）与 `slot_b_neighbor`（29×15、200 有效像素）
是邻路已挂好的另一套时序：各自私有目录 `data/runs/slot_a/probe.txt`、`data/runs/slot_b/probe.txt`，
由 `harness/dual_slot.py` 的真实 `ThreadPoolExecutor` 双线程产出（`isolated=1, disagree=1, threads=2`）。
本路翻边不改写邻路的行距读数与窗点；两侧私有读数互不串份；听边台账里邻路语义在 wipe/hold 下逐份相等。

### 选择听边的四个通道（优先级从高到低）

1. 显式参数：`edge.resolve_edge("hold")` / `GET /api/edge?edge=hold`（仅临时查看对面，不落盘）；
2. 环境变量 `SCANORD_EDGE`（别名 `SCANORD_LISTEN_EDGE`，值可用 `wipe/hold/rst_wipe/rst_hold/净零重开/留位续扫` 等）；
3. 持久化文件 `data/runs/edge_state.json`（`python3 -m harness.edge set hold` 或 `POST /api/edge {"edge":"hold"}` 写入）；
4. 策略标记 `policies/active_edge.txt`（当前 `edge=wipe`）；再缺省内置 `wipe`。

UI 顶栏 `清场听边` 分段开关与 `/edge` 页同一组件；切换后 POST 落盘、重跑 16 项判定，
并广播 `scanord:edge` 事件，所有观测页（行距/场距/窗格/坐标/通关总页等）重新取数跟边。

### RTL 兼容分叉

`rtl/scan_core.v` 增加 `parameter [0:0] CLEAR_HOLD = 1'b0` 与输入 `clear_hold_i`：

```verilog
wire hold_mode = CLEAR_HOLD || (clear_hold_i === 1'b1); // case 相等：未连接 z 按 wipe
wire mid_wipe  = mid_fire && !hold_mode;
assign core_rst_n = rst_n & ~mid_wipe;
```

默认参数 + 端口悬空（读 `z`）时行为与旧版完全一致，原有 5 套 TB 无需改动。
新增 `tb/tb_edge_fork.v` 用 plusarg 驱动矩阵：
`+SCN=<key> +LINE=<5|9|11|0> +HOLD=<0|1> +ARM=<0|1>`，
逐拍 `$display("LEDGER ... h=.. v=.. de=.. x=.. y=.. fire=..")` 并自检 `EDGE_PASS scn=.. hold=..`。

---

## 验证闸门

### 一键全合取（9 道门禁）

```sh
PATH=/tmp/toolbin:$PATH sh scripts/run_conj.sh
# 依次：run_sim（主激励+坐标）→ run_mid → run_porch → run_synth（yosys 无锁存标记）
#       → run_dual → run_batch → run_edge（听边台账+RTL 矩阵+对拍）
# 然后进程内执行 harness.suite.run_suite()（通关总页 9 行，写 data/runs/conj.txt）
# 最后 grep 各日志标记，打印 ALL_CONJ_PASS
```

通关总页九行：`行距/坐标 · 中途清场 · 消隐肩宽 · 综合净室 · 双册对读 · 邻签禁串 · 并跑时序 · 坐标校尺 · 清场听边`。
`POST /api/suite` 调用同一个 `suite.run_suite()`，返回体含 `edge: {selected, selected_cn, view_ok}`。

### 清场听边单闸

```sh
sh scripts/run_edge.sh
python3 -m harness.edge check       # 16/16：互斥、封存、接窗、无清场不变、落点同边、
                                    #       翻边整份对调、邻路独立、双线程不串、私有产物
python3 -m harness.edge show [--edge hold]
python3 -m harness.edge set wipe    # 或 hold
python3 -m harness.edge crosscheck  # LEDGER 波形日志 ↔ 权威集合模型
python3 -m unittest discover -s tests -v   # tests/test_edge_spec.py：12 条规格对拍
```

16 项检查覆盖：`cold_start_origin`、三样本各三条 `mutex_opposite:* / wipe_seals_pre:* / hold_continues_window:*`、
`no_clear_edge_invariant`、`landing_uses_single_edge`、`flip_swaps_mid_and_early`、
`neighbor_ledger_edge_independent`、`neighbor_dual_no_crosswrite`、`neighbor_private_artifacts`。

已验证基线（2026-12-10，本地解包 iverilog 11 + yosys 0.23）：
`run_conj.sh` 在 `hold` 持久选择下 `ALL_CONJ_PASS`（含修改后 `scan_core.v` 过全部旧 TB 与综合）；
恢复默认 `wipe` 后 `unittest` 12/12、`edge check` 16/16、前端 `npm run build` 通过、
API `GET/POST /api/edge`、`GET /api/coords|vline|window`、`POST /api/suite` 均 200 且同边。

### 其它单闸脚本

`run_sim.sh`（`SIM_SUITE_PASS`/`XY_PASS`）、`run_mid.sh`（`MID_PASS`）、
`run_porch.sh`（`PORCH_PASS`）、`run_synth.sh`（`SYNTH_PASS no_latch_markers`，
grep `$_DLATCH/$dlatch/inferred latch` 即失败）、`run_dual.sh`（`DUAL_PASS`）、
`run_neighbor.sh` + `run_hooks.sh`（邻签双线程与双核激励）、`run_batch.sh`（`BATCH_PASS`，
含 `batch_one_bad_porch` 等坏肩批必须被区分）。

---

## HTTP 面（只回 title/summary/lines/table/report/ok，听边另带 `edge`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康 |
| GET | `/api/catalog` | 时序总册（模块/激励/夹具目录） |
| POST | `/api/hline` | 跑主行距仿真 |
| GET | `/api/vline` | 场距刻度（含当前听边的脉冲后行距/场距/窗点行） |
| GET | `/api/sync` | 同步脉宽 |
| POST | `/api/porch` | 跑肩宽装载 |
| GET | `/api/window` | 有效窗格（四笔清场段集合跟边） |
| GET | `/api/coords` | 坐标校尺（4 列对照表 + 听边窗内集合行，ok 与听边一致性合取） |
| GET | `/api/edge?edge=wipe\|hold` | 听边台账/7 列矩阵；`?edge=` 只预览不改持久选择 |
| POST | `/api/edge` | body `{"edge":"hold"}`（也接受 `policy`/`listen`）：落盘 + 重跑 16 项判定 |
| POST | `/api/mid` | 中途清场激励 |
| POST | `/api/synth` | yosys 综合净室 |
| GET | `/api/dual` | 双册对读 |
| POST | `/api/neighbor` | 邻签双线程 + 双核激励 |
| POST | `/api/suite` | 通关总页九闸（真实重跑全部脚本） |
| GET | `/api/guide` | 使用须知 |

前端 13 个路由：`/` 时序总册、`/hline` 行距刻度、`/vline` 场距刻度、`/sync` 同步脉宽、
`/porch` 消隐肩宽、`/window` 有效窗格、`/coords` 坐标校尺、`/edge` 清场听边、
`/synth` 综合净室、`/dual` 双册对读、`/neighbor` 邻签禁串、`/suite` 通关总页、`/guide` 使用须知。

---

## 关键产物（`data/runs/`，运行时生成）

- `edge_meta.txt`：`edge=.. source=.. checks=16 checks_ok=16 ok=1 marker=EDGE_PASS`
- `edge/current.json`：当前听边的全场景台账 + 邻路册；`edge/ledger_wipe.json`、`edge/ledger_hold.json`：两边完整台账
- `edge/swap_flip.json`：mid/early 翻边整份对调的三元组与 `whole_swap`
- `edge/flat_wipe.txt`、`edge/flat_hold.txt`、`edge/<key>_<edge>.txt`：逐样本扁平读数
- `edge/neighbor_slot_a.json`、`edge/neighbor_slot_b.json`：邻路私有语义
- `edge/edge_report.txt`：16 项判定报告
- `edge_py.log`、`edge.log`、`edge_rtl.log`、`edge_rtl/<scn>_<wipe|hold>.log`、`edge_rtl/compact_base_none.log`
- `conj.txt`：`CONJ_PASS`/`CONJ_FAIL`；`slot_a/probe.txt`、`slot_b/probe.txt`：邻路私有探针
- 各闸日志 `sim.log xy.log mid.log porch.log synth.log dual.log batch.log ...`

## 目录约定

```
rtl/            Verilog-2012 RTL（scan_core 顶层 + 各叶模块 + timing_params.vh）
tb/             Icarus 激励（含 tb_edge_fork 听边矩阵）
harness/        纯标准库 Python：edge 权威台账/对拍/CLI、suite 页面与合取、
                dual_slot 双线程邻签、batch_profiles、timing_table、wave_parse、synth_parse
backend/app/    FastAPI 控制面（ui_only 白名单）
frontend/       React 18 + Vite + react-router（无 Canvas/游戏化）
scripts/        各闸 shell（含精简工具链 PATH 回退）
policies/       30 份策略轴册；active_edge.txt 为听边默认标记
data/fixtures/  22 份夹具（README_SLOT / timing_book / edge_expect 三件套）
data/runs/      全部运行产物与日志
tests/          unittest 规格对拍
```
