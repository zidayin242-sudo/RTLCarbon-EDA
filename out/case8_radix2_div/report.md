# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:47  
基线: `E:\大三上\EDA\RTLCarbon\case\case8\rtl.v`  (top=`verified_radix2_div`, 类型=`sequential`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 238.602 | 225.568 | -5.46% |
| 逻辑深度 (ltp, 越小越快) [Official] | 80 | 93 | +16.25% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 402.990 | 356.972 | -11.42% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 19 | 19 | +0.00% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 532.00 | 379.05 | -28.75% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 8468.13 | 7408.25 | -12.52% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 994.22 | 890.02 | -10.48% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 -5.46%、逻辑深度变化 +16.25%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **15.24**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case8_radix2_div\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: STA>=20% Area-Optimal Pareto verified (Total Area -11.42%, STA -28.75%, S53=14.33)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **8519** tokens（输入 5111 + 输出 3408）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **16.92 s**（LLM 推理 10.23 s + EDA 综合验证 6.69 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 238.602 | 80 | 402.990 | 19 | 532.00 | BASE |
| 1 | 29-FF Compact FSM + OR2-Propagate Fa | PASS | 225.568 | 93 | 356.972 | 19 | 379.05 | BEST |
