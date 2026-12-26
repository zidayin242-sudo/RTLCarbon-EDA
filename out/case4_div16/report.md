# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:38  
基线: `E:\大三上\EDA\RTLCarbon\case\case4\rtl.v`  (top=`div_16bit`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 794.010 | 628.292 | -20.87% |
| 逻辑深度 (ltp, 越小越快) [Official] | 61 | 61 | +0.00% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 779.912 | 605.416 | -22.37% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 114 | 115 | +0.88% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 3015.88 | 2796.95 | -7.26% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 17958.28 | 14267.64 | -20.55% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 2904.63 | 2298.63 | -20.86% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 2 最优解)**：通过等价性门控，面积变化 -20.87%、逻辑深度变化 +0.00%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **16.07**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case4_div16\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **4** 轮（最优解出于第 **2** 轮，收敛原因: Two PPA refinement attempts without material gain）
- 大模型调用次数: **3** 次
- 累计计入 Token: **9670** tokens（输入 6964 + 输出 2706）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{'token_budget': 75000, 'max_tokens': 3072, 'case_timeout': 540, 'enable_thinking': False, 'adaptive_thinking': True, 'local_search': True}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **44.34 s**（LLM 推理 9.58 s + EDA 综合验证 34.60 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 794.010 | 61 | 779.912 | 114 | 3015.88 | BASE |
| 1 | local_yosys_opt_share | PASS | 800.660 | 61 | 796.936 | 118 | 3188.58 | PASS |
| 2 | generate-loop restoring divider with | PASS | 628.292 | 61 | 605.416 | 115 | 2796.95 | BEST |
| 3 | round_3_opt | PASS | 628.824 | 64 | 610.736 | 110 | 2950.90 | PASS |
| 4 | shared-compare-fold-tighten | CACHED | 628.292 | 61 | 605.416 | 115 | — | CACHED |
