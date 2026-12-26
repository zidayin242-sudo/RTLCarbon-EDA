# 官方 LangGraph 搭建验收记录

验收日期：2026-11-18。

## 运行环境与接入范围

- 系统：Windows；Python：3.14.4；项目环境：`.venv`。
- 官方发行包：`langgraph==1.2.22`，依赖由 `requirements.lock.txt` 约束。
- 实际图定义类：`langgraph.graph.state.StateGraph`。
- 实际编译执行类：`langgraph.graph.state.CompiledStateGraph`。
- `run_demo.py`、`llm_agent.py`、`run_flow.py` 统一调用官方状态图；`start_demo.bat`、`run_demo.sh` 转入同一演示入口并优先选择项目虚拟环境。
- 已移除自写 StateGraph 兼容实现。官方包缺失时明确报错并提示安装。
- 新生成的报告和指标写入 `agent_runtime`，记录实际版本、框架类和解释器。

运行框架自检（不调用模型或 EDA）：

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --check-runtime
```

## 已完成检查

| 检查 | 结果 | 验证范围 |
|---|---|---|
| Python 依赖一致性 | PASS | `python -m pip check` 无依赖冲突 |
| 官方状态图回归 | 5 / 5 PASS | 错误修复、PPA 精化、12 轮预算、模型异常收敛、缺包报错、非法轮数拦截 |
| Windows 批处理入口 | PASS | `start_demo.bat --check-runtime` 选择项目 `.venv` 与官方图 |
| Git Bash 语法及入口 | PASS | `bash -n run_demo.sh` 与脚本框架自检 |
| 其他命令行入口 | PASS | `llm_agent.py --help`、`run_flow.py --help` 可正常启动 |
| 原有提交结果完整性 | PASS | 对原有 `out/` 文件逐一核对 SHA-256，内容未改写 |

回归测试复核命令（不调用模型或 EDA）：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

## 官方状态图与真实 EDA 集成验证

由官方图执行基线初始化、候选生成、验证评估、条件分支和报告输出；Yosys / ABC / Icarus Verilog 使用真实本机工具。Yosys 版本为 `0.70+221`（SHA `33177a407`）。候选提供函数使用故意无效的 RTL 与已有保存候选，代替在线模型调用，因此本次 API 调用数和模型 Token 消耗均为 0。

| 用例 | 评估轨迹 | Official 面积 µm²：基线 → 优化 | Official LTP | Full-ASIC Reg2Reg LTP | 验证结论 |
|---|---|---:|---:|---:|---|
| `case1_barrel` | FAIL → PASS → CACHED | 44.688 → 40.964 | 3 → 3 | 4 → 4 | 等价性 PASS；形式化 PROVEN |
| `case6_lifo` | FAIL → PASS，触发原有收益早停 | 111.986 → 63.574 | 16 → 16 | 7 → 7 | 仿真 PASS；形式化 INCONCLUSIVE |

两例均通过项目现有评估门控，面积降低且两项 LTP 均未增加。LIFO 的形式化检查没有完成证明，不能将其记录为形式化已证明。测试输出位于本机隔离的 `work/langgraph_setup/`，未覆盖原有 `out/`。

如需复核提交包已有 LIFO 候选，在配置好 `tools.env` 后可离线执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 rtl_cli.py init --baseline case/bench/lifo/lifo_v1.v --outdir work/verify_lifo
.\.venv\Scripts\python.exe -X utf8 rtl_cli.py eval --workdir work/verify_lifo --cand out/case6_lifo/optimized.v --strategy verify_saved
```

## 验收边界

本次未重新在线运行全部 8 个公开用例。README、方案报告和 `out/` 中的既有面积、深度、Token、耗时为此前保存的实测记录。

本次已验证 Windows 与 Git Bash 启动；未在原生 Linux、WSL 或全新教师机器上完成安装和全流程运行。提交包不包含本机 `.venv`、EDA 二进制、工艺库、真实 API Key 或本机路径配置；解压后须按 README 创建环境、安装依赖并配置工具。

DeepSeek 真实 API 联调尚未执行。该步骤会向已配置的 DeepSeek 服务发送演示 RTL 与优化提示词并消耗 API 额度，待用户明确授权后补测。官方 LangGraph 的安装、状态图执行和真实 EDA 集成已完成上述离线验证。

## 2026-11-18 效率改造补充

后续已加入请求预算、本地候选、JSON 修改和严格 X/参数检查，并以真实 EDA 重验全部 8 份历史候选。新的测试数量、测量值与边界见 [效率优化验收记录.md](./效率优化验收记录.md)；以上原安装验收记录按历史保留。

## 2026-11-18 在线联调补测

随后已取得用户明确授权，完成 accu 和 adder64 两例真实 DeepSeek 联调，5 次请求共 10,558 Token。原有“待授权”描述为前期历史状态；最终结果和限制见 [在线对照验收记录.md](./在线对照验收记录.md)。
