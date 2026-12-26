# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:32  
基线: `E:\大三上\EDA\RTLCarbon\case\case1\rtl.v`  (top=`barrel_shifter`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 44.688 | 38.570 | -13.69% |
| 逻辑深度 (ltp, 越小越快) [Official] | 3 | 2 | -33.33% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 39.368 | 34.048 | -13.51% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 3 | 5 | +66.67% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 169.35 | 149.91 | -11.48% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 813.33 | 828.95 | +1.92% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 103.89 | 126.67 | +21.93% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 -13.69%、逻辑深度变化 -33.33%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **13.89**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case1_barrel\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: Strictly Pareto-dominant Area & STA verified (ASIC Area -13.51%, STA -11.48%, Off Area -13.69%, OLTP 2<=3)）
- 大模型调用次数: **4** 次
- 累计计入 Token: **11126** tokens（输入 8609 + 输出 2517）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{'token_budget': 75000, 'max_tokens': 3072, 'case_timeout': 540, 'enable_thinking': False, 'adaptive_thinking': True, 'local_search': True}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **24.61 s**（LLM 推理 9.49 s + EDA 综合验证 14.90 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 44.688 | 3 | 39.368 | 3 | 169.35 | BASE |
| 2 | 1->4-2 Two-Stage Polarity-Alternatin | PASS | 38.570 | 2 | 34.048 | 5 | 149.91 | BEST |
