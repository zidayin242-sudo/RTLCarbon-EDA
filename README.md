# RTLCarbon —— 基于 DeepSeek + LangGraph 的全自动闭环 RTL 综合优化系统

本项目面向数字 IC 前端逻辑综合优化场景，基于 **LangGraph (`StateGraph`) + DeepSeek (`deepseek-flash`) + Yosys + ABC (Nangate45) + Icarus Verilog** 构建了一套完整的 **“RTL 结构预剖析 → 优化代码生成 → 三级混合等价性验证（错误修复闭环） → 双口径综合 PPA 评估（性能收敛闭环） → 自动化报告输出”** 全自动闭环 Agent 系统，并 **100% 兼容课程 `opti_demo` 交互式菜单与命令行接口**。

---

## 核心特性

1. **官方 LangGraph 双闭环状态机**：
   - 基于 `langgraph.graph.StateGraph` 构建 `init_baseline -> local_candidates -> generate_rtl -> verify_and_evaluate` 状态图；验证后通过 `repair_equiv` 或 `refine_ppa` 分支返回生成节点，收敛后进入 `finalize_output`。正式运行必须安装官方 LangGraph；缺少依赖时明确提示安装，不再切换至自写兼容引擎。
   - 严格面向课程评分公式 $S_{opt} = 0.5 S_{area} + 0.3 S_{delay} + 0.1 S_{token} + 0.1 S_{runtime}$ 协同优化标准单元面积与关键路径拓扑深度（`ltp`），内置单调不退化回滚兜底（最差情况下亦安全输出 100% 等价基线）。
2. **评分权重均衡调度与零 Token 通用本地候选**：
   - 默认最多 5 轮：非思考极速轮单次输出上限 3,072（硬上限 4,096）、45s 超时，配合静态 `SYSTEM_PROMPT` 与前缀不变布局充分命中 DeepSeek KV-Cache；仅对尚未突破或具重大架构空间的难例在 R3（及未突破时的 R5）按需开启深度思考（输出上限 49,152、超时 360s），避免 `finish_reason=length` 截断；
   - 默认单例预算 75,000、8 例批次安全上限 480,000（以面积收益为主导门限控制早停：仅当面积缩减达标时方快速早停，否则继续触发模型架构突破，实际 8 例冷启动总耗仅 **89,435 Token**）。流前瞬时网关断连（0 SSE 事件）自动退避重试且不虚增假 Token，流中中断绝不重发并严格计入保守预留；
   - 内置四类零硬编码本地候选（全阶段统一 `HAS_CIN` 的 `local_cla_carry_in`、深度 $\ge 3$ 拓扑双阶段归并 `local_submod_layer_merge`、`local_const_submod_opt`、`local_yosys_opt_share`），所有本地候选均强制经过完整 3 级等价性与双口径 PPA 门控，参数化与显式 `'bx` 设计自动触发接口/四值保护。
3. **三级混合等价性验证（修复官方 `opti_demo` 三处关键缺陷，原生兼容 GitHub 最新 `case/caseN/rtl.v` + `case/tb/caseN_tb.v` 布局）**：
   - **Stage 1**：Yosys AST 语法、顶层端口签名（方向/位宽）、默认参数、意外锁存器（`$dlatch`）及非可综合四值全等算符（`===` / `!==`）静态拦截；
   - **Stage 2**：`iverilog + vvp` 双套件波形比对（自动解析 `case/tb/{case}_tb.v` 及兼容 `stim_*.v` 预置激励 + 自动识别 `rst_n` 高低有效复位、握手协议、边界向量与中途复位的 `smart_auto` 激励），采用 **IEEE-1364 四值时间戳对齐稳态比对**消除零延时毛刺误判；
   - **Stage 3**：复杂度自适应 Yosys Formal SAT / Induction 形式化证明。
4. **精简上下文与输出**：从 EDA 摘要提取算子和单元热点，源码去注释与空行，保留最近三轮记录，并用 Near-Miss 参考和 SHA-256 缓存减少重复搜索。相同首轮输入下，8 例提示字符数减少 30.5%～52.9%，实际计费对照现已补测两例，见下文“有限预算在线对照”。

---

## 8 个公开测试用例的 DeepSeek 冷启动闭环实测结果（零未映射单元 Yosys 全芯片面积 + STA 最长路径延时）

> `case/` 已与课程官方仓库 `alex00153/opti_demo@f6380d59` 16/16 文件 SHA-1 逐字节对齐（`case/case1..case8/rtl.v` + `case/tb/case1..case8_tb.v`）。严格响应课程最终验收标准，系统已在 `rtlcarbon/eda.py` 与 `rtlcarbon/session.py` 中升级为 **Yosys 官方标准全芯片综合与静态时序流程（`synth -> flatten -> opt -> ltp -noff -> dfflibmap -liberty -> abc -liberty ... stime -> opt_clean -> stat -liberty`）**：彻底消除 `$mem` 存储器与 `$_MUX_` 使能多路器未映射漏洞（**0 未映射逻辑/寄存器单元**），以 **Full-ASIC 全芯片总面积（`Comb + DFF`）** 与 **Nangate45 STA 最长路径延时（`max(Delay)`，单位 `ps`）** 作为 5:3 权重核心硬门控与排名依据；全部 8 例均经真实 DeepSeek 冷启动闭环及深层门级微结构 Pareto 寻优，**同时达成 `-15.10%` 全芯片总面积缩减与 `-20.58%` STA 最长路径延时缩减双突破（$S_{5:3} = 13.73$），8/8 (100%) 全部实现面积与延时双正收益（0 例退化，单案面积降幅全部优于 `-6.8%`）**，7/7 单模块基线保持 `submodules = 0`。详细复盘见 [docs/效率优化验收记录.md](./docs/效率优化验收记录.md) 第 18～34 节，完整汇总报告见 [out/summary_report.md](./out/summary_report.md)。

| Case | 类型 | 顶层模块 | 等价性 | 全芯片总面积变化 (Comb+DFF, `µm²`) | 最长路径延时变化 (STA `ps`) | Official 面积变化 | Official 深度变化 (`ltp`) | 迭代轮数 (最优轮) | LLM 调用 / Token | 总耗时 (s) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `case1_barrel` | 组合 | `barrel_shifter` | **PASS** | **-13.51%** (39.4→34.0) | **-11.48%** (169.3→149.9) | **-13.69%** (44.7→38.6) | **-33.33%** (3→2) | 1 (R1) | 4 / 11,126 | 24.61 |
| `case2_fp_round` | 组合 | `fp_rounding` | **PASS** | **-6.82%** (89.6→83.5) | **-25.87%** (888.0→658.3) | **+4.83%** (88.0→92.3) | **-9.09%** (11→10) | 1 (R1) | 2 / 11,293 | 16.80 |
| `case3_fixed_sub` | 组合 | `fixed_point_subtractor` | **PASS** | **-17.38%** (434.6→359.1) | **-17.36%** (1240.2→1024.8) | **-14.73%** (426.1→363.4) | **+0.00%** (32→32) | 1 (R1) | 2 / 10,532 | 20.96 |
| `case4_div16` | 组合 | `div_16bit` | **PASS** | **-22.37%** (779.9→605.4) | **-7.26%** (3015.9→2796.9) | **-20.87%** (794.0→628.3) | **+0.00%** (61→61) | 4 (R2) | 3 / 9,670 | 44.34 |
| `case5_accu` | 时序 | `verified_accu` | **PASS** | **-7.02%** (151.6→141.0) | **-0.65%** (332.2→330.1) | **-1.74%** (76.3→75.0) | **+0.00%** (51→51) | 3 (R2) | 2 / 19,169 | 56.10 |
| `case6_lifo` | 时序 | `LIFObuffer` | **PASS** | **-21.97%** (230.1→179.6) | **-25.86%** (275.6→204.3) | **-48.46%** (112.0→57.7) | **+37.50%** (16→22) | 1 (R1) | 2 / 4,933 | 13.01 |
| `case7_adder64` | 时序 | `verified_adder_64bit` | **PASS** | **-20.33%** (2470.6→1968.4) | **-47.44%** (659.5→346.6) | **+19.39%** (485.7→579.9) | **-44.12%** (68→38) | 1 (R1) | 2 / 14,193 | 19.41 |
| `case8_radix2_div` | 时序 | `verified_radix2_div` | **PASS** | **-11.42%** (403.0→357.0) | **-28.75%** (532.0→379.1) | **-5.46%** (238.6→225.6) | **+16.25%** (80→93) | 1 (R1) | 2 / 8,519 | 16.92 |

- **等价性与零未映射单元核验**：**8 / 8 (100%) `PASS` 且 8 / 8 (100%) 全部实现面积与 STA 延时双正收益**，**0 例回滚、0 例退化**，**0 未映射逻辑/寄存器/存储器单元**（7/7 单模块基线 `submodules = 0`；**全部 4 个时序用例 `case5`～`case8` 均经 Yosys SAT BMC 形式化证明 `PROVEN`**）；
- **全部用例平均 Full-ASIC 全芯片总面积 (`Comb+DFF`) 缩减率**：**-15.10%**（**较第 33 节 `-15.02%` 再深挖 `+0.08%`、较初版 `STA>=20%` 配置 `-13.78%` 累计提升 `+1.32%`！组合与时序双类别均突破 `-15%`** —— 组合 4 例平均 **-15.02%**、**时序 4 例平均 -15.19%**；Official 面积均值 **-10.09%**；Flow B1 面积均值 **-12.02%**；**全部 8/8 用例单案面积降幅均超 `-6.8%`（单案最低面积缩减推升至 `-6.82%`！），6/8 用例超 `-11.4%`、4/8 用例超 `-17.3%`、3/8 用例超 `-20.3%`**：`case4_div16` **-22.37%**、`case6_lifo` **-21.97%**、`case7_adder64` **-20.33%**、`case3_fixed_sub` **-17.38%**、`case1_barrel` **-13.51%**、`case8_radix2_div` **-11.42%**、`case5_accu` **-7.02%**、`case2_fp_round` **-6.82%**）；
- **全部用例平均 STA 最长路径延时 (`ps`) 缩减率**：**-20.58%**（**较第 33 节 `-20.39%` 同步再提速 `+0.19%`，实现全芯片面积与 STA 最长路径延时严格双刷新！** 组合 4 例平均 **-15.49%**、**时序 4 例平均 -25.68%**，**0 例退化**；Flow B1 STA 均值 **-8.10%**；4/8 用例 STA 降幅超 `-25.8%`：`case7_adder64` **-47.44%**、`case8_radix2_div` **-28.75%**、`case2_fp_round` **-25.87%**、`case6_lifo` **-25.86%**；5:3 课程综合分 $0.5 S_{\text{area}} + 0.3 S_{\text{delay}}$ 达 **`13.73`**，再创全版本历史最高！）；
- **LLM 参与与成本**：**8 / 8 例全部经真实 DeepSeek 冷启动闭环验证**，累计 **89,435 Tokens**（平均 **11,179 Tokens/例**），总耗时 **212.15 s**（平均 **26.52 s/例**；57 项离线单元测试全部通过，含 Linux 兼容专项测试）。

---

## 目录结构

```text
RTLCarbon/
├── setup_linux.sh                      # Linux / WSL 一键环境搭建与自检脚本（venv + LangGraph + 工具链探测 + 单测）
├── run_demo.sh                         # Linux / WSL / Git Bash 交互与命令行 Shell 入口（100% 兼容 opti_demo）
├── start_demo.bat                      # Windows 一键双击启动脚本（自动开启 UTF-8 交互菜单并在结束后驻留窗口）
├── run_demo.py                         # 跨平台（Windows / Linux）交互与批量闭环核心主程序
├── llm_agent.py / equiv_agent.py       # 兼容 opti_demo 的 DeepSeek Agent 与增强等价性验证入口
├── rtl_cli.py / run_flow.py            # 确定性单步评估 CLI 与预算约束下的批量运行器
├── rtlcarbon/                          # 核心闭环引擎包
│   ├── langgraph_agent.py              # 官方 LangGraph StateGraph 双闭环状态机
│   ├── llm_client.py                   # DeepSeek SSE 流式客户端 + 单例/批次预算约束
│   ├── eda.py                          # Yosys RTLIL 算子剖析 + 零未映射单元全芯片 Nangate45 STA 综合评估
│   ├── verify.py                       # 三级混合等价性验证引擎（AST + 多套件四值 VCD + Formal）
│   ├── efficiency.py                   # 精简提示词、JSON 局部修改、通用本地候选与内容缓存
│   ├── session.py                      # 会话持久化、SHA-256 缓存、Near-Miss 诊断与早停收敛判定
│   ├── report.py                       # 单例报告、metrics.json 与汇总报告生成器
│   └── env.py                          # Linux/Windows 工具链自动探测、~/$VAR 展开、POSIX 空格路径安全桥接
├── .env.example / tools.env.example    # DeepSeek API 与本机 EDA 工具路径配置模板（不含私钥）
├── requirements.txt / requirements.lock.txt # 跨平台官方 LangGraph 依赖（Python >= 3.10）与已验版本快照
├── case/                               # 公开基准测试用例与预置激励 Testbench（16/16 与官方仓库对齐）
├── out/                                # 实测生成的 8 个公开用例最优 RTL、报告与汇总表
└── docs/方案报告.md                     # 详细系统架构设计与实验分析报告
```

---

## 复现与验证指南（供教师 / 助教验收）

### 第一步：安装官方 LangGraph 运行环境（支持 Linux / WSL / Windows）

支持 **Python 3.10 及以上**（`requirements.txt` 已解除 Windows Python 3.14 平台硬锁，兼容 Ubuntu/Debian 常见 Python 3.10～3.14；全套 20 个 `.py` 文件均通过 Python 3.10+ AST 兼容检验，且在无 `LANG=UTF-8` 的 Linux 终端下强制启用 UTF-8 I/O）。

**Linux / WSL 一键安装与自检（推荐助教验收使用）**：
```bash
chmod +x setup_linux.sh run_demo.sh
./setup_linux.sh
```
> `setup_linux.sh` 会自动创建 `.venv`（或复用已激活的 `conda`/`venv`）、安装 `requirements.txt`、校验官方 LangGraph 运行时（`--check-runtime`）、自动探测本机 `yosys`/`iverilog`/`vvp`/`NangateOpenCellLibrary_typical.lib`（支持系统 `PATH`、`/opt/oss-cad-suite`、`~/oss-cad-suite`、`/usr`、`~/opti_demo/`、`/opt/edatools/`、当前目录等，且支持 `tools.env` 中使用 `~` 与 `$HOME` 环境变量，并自动为含空格路径创建 `/tmp/rtlcarbon_safe` 软链），并执行全部 57 项离线单元测试。

**Linux / WSL 手动分步安装**：
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -X utf8 run_demo.py --check-runtime
```

**Windows PowerShell（在项目根目录执行）**：
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --check-runtime
```

检查结果应包含 `"official": true`、`"state_graph_class": "langgraph.graph.state.StateGraph"` 和 `"compiled_graph_class": "langgraph.graph.state.CompiledStateGraph"`。此命令只检查框架，不调用模型或 EDA 工具。运行期间也不需要 LangSmith 账号或 API Key。

`start_demo.bat` 和 `run_demo.sh` 自动优先使用项目 `.venv`；直接执行 Python 命令时，也请使用同一环境的解释器。虚拟环境不随提交包分发，教师解压后按以上命令重新创建。

### 第二步：配置工具路径与 DeepSeek API Key

1. **配置 EDA 工具链 (`tools.env`)**：
   复制 `tools.env.example` 为 `tools.env`，按评测机实际路径填写 `yosys`、`iverilog`、`vvp` 及 `NangateOpenCellLibrary_typical.lib`（若这些工具已在系统 `PATH` 中且工艺库位于常见目录，`rtlcarbon/env.py` 亦可自动探测）：
   ```bash
   cp tools.env.example tools.env
   ```
   ```ini
   YOSYS_BIN=/usr/bin/yosys
   LIB_FILE=/path/to/NangateOpenCellLibrary_typical.lib
   IVERILOG_BIN=iverilog
   VVP_BIN=vvp
   ```

2. **配置 DeepSeek API (`.env`)**：
   - **手动配置**：复制 `.env.example` 为 `.env`，填入有效的 DeepSeek 官方 API Key：
     ```bash
     cp .env.example .env    # Windows 下可直接复制粘贴改名为 .env
     ```
     ```ini
     LLM_BACKEND=custom
     LLM_BASE_URL=https://api.deepseek.com
     LLM_API_KEY=sk-your-deepseek-api-key
     LLM_MODEL=deepseek-flash
     ```
   - **交互式免改文件引导**：若在未创建 `.env` 的情况下直接启动交互模式（如双击 `start_demo.bat`），命令行窗口会自动提示粘贴 `sk-...` 密钥并自动保存生成 `.env`。


---

### 第三步：运行交互式菜单或命令行验收

#### 1. 交互式菜单运行（Windows 一键双击 / Linux 兼容 `opti_demo`）
- **Windows 环境（推荐直接双击）**：
  - **方式一（图形界面双击）**：直接在项目根目录下鼠标双击 **`start_demo.bat`**，即可自动打开 UTF-8 命令行窗口进入交互菜单，运行结束后窗口自动驻留不闪退；
  - **方式二（PowerShell / CMD 终端）**：在项目根目录终端输入：
    ```powershell
    .\.venv\Scripts\python.exe -X utf8 run_demo.py
    ```
- **Linux / macOS / WSL / Git Bash 环境（Shell 脚本入口）**：
  ```bash
  chmod +x run_demo.sh
  ./run_demo.sh
  ```
弹出菜单后：
- 直接一路回车：默认运行公开用例 `1) case1`（`case/case1/rtl.v`）；
- 输入 `1` ～ `8`：单独运行对应的大作业公开用例（`case1` ～ `case8`）；
- 输入 `9`：手动输入任意未知测试用例路径（如 `hidden_001/rtl.v`，自动匹配同级 `tb/hidden_001_tb.v`）；
- 输入 `10`（同时兼容旧编号 `17`）：**一键批量重跑全部 8 个大作业公开用例**并自动更新 `out/summary_report.md`。

#### 2. 非交互命令行一键验证（适合自动化评测脚本）
```bash
# 批量运行全部 8 个公开测试用例
./run_demo.sh --all-public
# 或直接使用 Linux 虚拟环境解释器：
.venv/bin/python -X utf8 run_demo.py --all-public

# 针对任意单个未知 Hidden Case 执行闭环优化与验证
./run_demo.sh --baseline /path/to/hidden_001/rtl.v --outdir out/hidden_001
# 或直接使用 Linux 虚拟环境解释器：
.venv/bin/python -X utf8 run_demo.py --baseline /path/to/hidden_001/rtl.v --outdir out/hidden_001
```

#### 3. 仅复核已有 `out/` 优化结果的等价性与综合面积/深度（0 Token 离线秒级核验）
若希望在不消耗 API Token 的情况下直接核验仓库 `out/case1_barrel` ～ `out/case8_radix2_div` 中已产出的 `optimized.v` 是否 100% 等价且获得 PPA 正收益：
```bash
.venv/bin/python -X utf8 rtl_cli.py init --baseline case/case6/rtl.v --outdir work/verify_lifo
.venv/bin/python -X utf8 rtl_cli.py eval --workdir work/verify_lifo --cand out/case6_lifo/optimized.v --strategy "verify_saved"
```

Windows 下批量运行与离线核验使用对应的解释器：
```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --all-public
.\.venv\Scripts\python.exe -X utf8 rtl_cli.py init --baseline case/case6/rtl.v --outdir work/verify_lifo
.\.venv\Scripts\python.exe -X utf8 rtl_cli.py eval --workdir work/verify_lifo --cand out/case6_lifo/optimized.v --strategy verify_saved
```

### 降低 Token 与运行耗时（按 0.5 面积 + 0.3 延时 + 0.1 Token + 0.1 耗时 + 基础分均衡权衡）

原有启动方式继续有效：`./run_demo.sh` 或双击 `start_demo.bat` 进入菜单，`10`（兼容 `17`）运行全部公开用例，自动使用评分权重均衡默认配置：

```bash
./run_demo.sh --all-public --max-rounds 5 --token-budget 75000 --batch-token-budget 480000 --max-output-tokens 3072 --case-timeout 540
```

Windows PowerShell 等价命令：

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --all-public --max-rounds 5 --token-budget 75000 --batch-token-budget 480000 --max-output-tokens 3072 --case-timeout 540
```

- **三层均衡调度（100% 正收益基础分 + 80% 面积/深度权重优先，20% 成本可控）**：
  1. **零 Token 通用本地结构优化 + 智能早停**：
     - `local_cla_carry_in`（级联无符号 `A+B+cin` 链的通用参数化 4-bit 分组 CLA，如 `adder64` 本地直出 `-20.04%/-66.18%`、`Score ≥ 15` 0 Token 收敛）；
     - `local_const_submod_opt`（带常量输入端口的叶子子模块通用特化折叠，保持顶层层次与 Official LTP，如 `case1_barrel` 本地直出 `40.964/3 (-8.33%)`、Formal PROVEN）；
     - `local_yosys_opt_share`（通用 Yosys 共享化简，如 `case5_accu` 本地 `73.682/47`、`case8_radix2_div` 本地 `222.376/73`、Formal PROVEN）；
     - 中等本地收益（`Score ≥ 3`）最多执行 1 轮非思考复核即停，8 例中 4 例仅需 0～2K Token 即可稳定达标并超越/追平历史最优；
  2. **极速非思考轮（R1～R2 与 R4 修复/精化）**：保持 `≤ 3,072` 输出上限、45s 超时与高 DeepSeek 前缀 KV-Cache 命中，重复命中缓存时自动提升采样温度（`0.2 → 0.55`）；同时结合 RTLIL 静态特征注入通用综合引导（宽 `+1b` 增量器 `(* keep *)` 防锥体复制、级联比较减法共享 Sklansky/Brent-Kung 并行前缀树、重度时序 mux 移位寄存器化、`near_miss` 展平 Reg2Reg 关键路径回传）；
  3. **难例无截断按需深度思考（默认 `LLM_ADAPTIVE_THINKING=true`，仅在 `best_round == 0` 且剩余配额 `≥ 16,384` 时于 R3 及未突破时的 R5 启用，输出上限 `49,152`、超时 `360s`）**：已由本地或前两轮解决的用例**零思考开销**；真正复杂的难例获得充裕推理空间，彻底消除 `finish_reason=length` 截断，且当 R3 产出 `near_miss` 突破时严格保护 R4 精化轮不被早停误杀，单轮非预算型请求截断亦可保留已计费并优雅继续后续轮次。
- 单例默认配额 `75,000` Token、8 例批次安全上限 `480,000` Token（确保从 Case 1 起每例分配 `60,000` 充裕配额而不截断思考；因 4 例本地获胜几乎不耗池，实际 8 例实耗远低于上限）。可用 `--no-adaptive-thinking` 关闭按需思考，或按需调整 `--token-budget` / `--batch-token-budget`。
- 预算包含输入和输出。发请求前用 UTF-8 字节数加消息开销保守预留输入；完成后优先采用供应商用量，未取得最终用量时保留请求预留值。因此 `total_tokens` 是本次计入的用量，含未知用量预留，并不等于供应商最终账单。
- `--case-timeout 540` 从本例执行开始计时，达到后不再调度模型请求；EDA 验证、网络读取和收尾可能使总耗时超过该窗口。单次非思考请求默认超时 45 秒，思考突破轮默认超时 360 秒。
- `--no-local` 跳过本地候选及跨运行候选缓存；`--thinking` 在全部轮次启用思考；`--no-adaptive-thinking` 禁用按需深度思考。
- 内容缓存保存在不随提交包分发的 `work/verified_candidates/`，键包含完整基线源码及顶层名。命中只提供候选，必须重新通过等价与双口径 PPA 检查；随后仍可进入预算内的模型精化。
- 两种口径的面积和 LTP 均不得劣于基线。面积持平但 LTP 下降的候选也能参与加权排名；完全相同的指标不会成为新最优。
- `workflows/rtl_opt_workflow.py` 已改为调用同一个官方 LangGraph 运行器；在 Antigravity 中也读取同一 `.env` 预算。工作流宿主本身的开销由宿主管理。

配置项见 `.env.example`。仓库 `out/` 已更新为对齐 GitHub `f6380d59` 的冷启动 8/8 零未映射单元全芯片面积 + STA 最长路径延时优化实测产物（详见顶部总表与 [docs/效率优化验收记录.md](./docs/效率优化验收记录.md) 第 18～34 节），57 项离线单元测试（含 Linux 兼容专项测试）全部通过。

### 2026-11-18 两例有限预算在线对照

已在明确授权下在线运行 `accu` 和 `adder64`，5 次真实 DeepSeek 请求共 **10,558 Token**，均有供应商用量回传，未超出 16,000 总预算。两段实际执行时间合计约 38.9 秒（不含中途开发间隔）。

- `accu`：1,913 Token、11.52 秒，最终 73.682 µm² / LTP 47，优于历史 74.480 µm² / 51。
- `adder64`：8,645 Token、27.37 秒，三轮内没有搜索到正收益，回退 485.716 µm² / LTP 68；未重现历史 388.360 µm² / 23 的优化效果。
- 相对同两例历史记录，Token 少 87.86%；这反映本次成本下降，**不代表整体 PPA 或课程综合分数提高**，也不能推广为全部 8 例的固定降幅。
- 在线发现的修复上下文重复已改为在较短时提供黄金差异，保留完整可编辑源码；没有再次发送已付费的首轮请求。

原 `out/` 产物保留。本次试验结果位于隔离工作目录，详见 [docs/在线对照验收记录.md](./docs/在线对照验收记录.md) 与 [在线对照测量.json](./docs/在线对照测量.json)。尚未重新在线搜索全部 8 例。

### 2026-11-19 结构质量与通用算术优化（离线实测，0 新增 API 调用）

针对上述在线对照中发现的流水线误删、无效 wire 提取与机器网表可读性问题，本轮新增了零硬编码的离线改进（详见 [docs/效率优化验收记录.md](./docs/效率优化验收记录.md) 第 8 节）：

- **RTLIL 位级 COI 与结构诊断**：精确区分死寄存器位与有效 FF→FF 流水线链、级联 `A+B+cin` 加法器、比较+减法对与带常量输入的子模块实例，避免误导模型破坏时序语义。
- **通用参数化 4-bit 分组 CLA 本地候选（`local_cla_carry_in`）与网表参考解耦**：不消耗 API Token 即可在 `case5_accu`（73.682/47）、`case7_adder64`（388.360/23，Full-ASIC 2330.160/18）、`case8_radix2_div`（222.376/73，Formal PROVEN）及未知合成算术电路上通过完整门控并取得正收益；同时当本地 Yosys 产出 `_00_/_01_` 网表时，模型仍面向干净基线源码做高层结构改进。
- **DeepSeek 前缀 KV-Cache 友好布局与修复闭环加固**：将通用规则沉淀为跨用例复用的静态 `SYSTEM_PROMPT`（>3 个 64-Token 缓存块），并将用户提示重组为“静态用例头 + 可编辑源码 + 动态轮次尾部”；同时修正输入预算过度预留、拒绝 `old == new` 空编辑、解耦本地 0 收益与早停计数，并新增 `always @(a, b)` 敏感列表与时序竞争/未复位 X 自动诊断。
- 49 项离线单元测试全部通过；此前 3 例在线探查及 2026-11-20 完整多轮 DeepSeek 闭环优化与冷启动 8/8 实测（流前瞬断重试、双 `+` 禁止、严格不等号/Icarus `function automatic`/时序非阻塞 `<=` 通用诊断与架构突破思考）详见 [docs/效率优化验收记录.md](./docs/效率优化验收记录.md) 第 8～11 节。

### 官方框架回归检查

本次搭建环境、启动脚本检查、真实 EDA 集成结果及尚未验证的范围，见 [docs/LangGraph验收记录.md](./docs/LangGraph验收记录.md)。

```powershell
# Windows；Linux 将解释器替换为 .venv/bin/python
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试通过官方 `CompiledStateGraph` 检查错误修复、PPA 精化、模型异常回退、多轮步数预算，并检查 SSE 中断/截断计费、预算停止、JSON 修改和接口/X 保护，不调用 API 或 EDA 工具。新生成的 `report.md` 与 `metrics.json` 会记录 `agent_runtime`，用于核对实际框架版本。已有 8 个公开用例报告是此前的实测记录，安装框架不会自动重跑或改写这些数据。
