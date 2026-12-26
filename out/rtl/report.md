# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-11-19 23:39:42  
基线: `E:\大三上\EDA\RTLCarbon\case\rtl\opt_top.v`  (top=`opt_top`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 767.144 | 400.862 | -47.75% |
| 逻辑深度 (ltp, 越小越快) [Official] | 19 | 17 | -10.53% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 767.144 | 400.862 | -47.75% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 19 | 17 | -10.53% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 -47.75%、逻辑深度变化 -10.53%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **33.79**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\rtl\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **2** 轮（最优解出于第 **1** 轮，收敛原因: Major architectural reduction (-47.7% area) converged）
- 大模型调用次数: **2** 次
- 累计计入 Token: **1128** tokens（输入 996 + 输出 132）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{'token_budget': 12000, 'max_tokens': 3072, 'case_timeout': 120, 'enable_thinking': False, 'local_search': True}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **5.34 s**（LLM 推理 1.88 s + EDA 综合验证 3.42 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | Status |
|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 767.144 | 19 | 767.144 | 19 | BASE |
| 1 | share_muxed_multiplier | PASS | 400.862 | 17 | 400.862 | 17 | BEST |
| 2 | share_muxed_multiplier | FAIL | — | — | — | — | FAIL |
