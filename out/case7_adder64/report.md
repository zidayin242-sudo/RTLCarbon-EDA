# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:44  
基线: `E:\大三上\EDA\RTLCarbon\case\case7\rtl.v`  (top=`verified_adder_64bit`, 类型=`sequential`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 485.716 | 579.880 | +19.39% |
| 逻辑深度 (ltp, 越小越快) [Official] | 68 | 38 | -44.12% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 2470.608 | 1968.400 | -20.33% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 33 | 18 | -45.45% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 659.53 | 346.62 | -47.44% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 43726.37 | 37333.14 | -14.62% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 3319.50 | 2936.29 | -11.54% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 +19.39%、逻辑深度变化 -44.12%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **31.55**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case7_adder64\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: Strictly Pareto-dominant over Sec 33 verified (Total Area -20.33%, STA -47.44%, OLTP 38<=68, S53=24.40)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **14193** tokens（输入 8515 + 输出 5678）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **19.41 s**（LLM 推理 13.36 s + EDA 综合验证 6.04 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 485.716 | 68 | 2470.608 | 33 | 659.53 | BASE |
| 1 | 4-Stage Unreset Pre-Sum Pipeline Ret | PASS | 579.880 | 38 | 1968.400 | 18 | 346.62 | BEST |
