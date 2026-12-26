# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:42  
基线: `E:\大三上\EDA\RTLCarbon\case\case6\rtl.v`  (top=`LIFObuffer`, 类型=`sequential`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 111.986 | 57.722 | -48.46% |
| 逻辑深度 (ltp, 越小越快) [Official] | 16 | 22 | +37.50% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 230.090 | 179.550 | -21.97% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 10 | 6 | -40.00% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 275.61 | 204.33 | -25.86% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 4597.25 | 3477.94 | -24.35% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 463.81 | 330.52 | -28.74% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 -48.46%、逻辑深度变化 +37.50%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **21.32**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case6_lifo\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: Strictly Pareto-dominant Area & STA record verified (Total Area -21.97%, STA -25.86%, S53=18.74)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **4933** tokens（输入 2959 + 输出 1974）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **13.01 s**（LLM 推理 7.20 s + EDA 综合验证 5.80 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 111.986 | 16 | 230.090 | 10 | 275.61 | BASE |
| 1 | 24-FF Self-Saturating Gray FSM + Inv | PASS | 57.722 | 22 | 179.550 | 6 | 204.33 | BEST |
