# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:36  
基线: `E:\大三上\EDA\RTLCarbon\case\case3\rtl.v`  (top=`fixed_point_subtractor`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 426.132 | 363.356 | -14.73% |
| 逻辑深度 (ltp, 越小越快) [Official] | 32 | 32 | +0.00% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 434.644 | 359.100 | -17.38% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 62 | 62 | +0.00% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 1240.17 | 1024.85 | -17.36% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 9827.47 | 8323.40 | -15.30% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 1470.56 | 1380.60 | -6.12% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 -14.73%、逻辑深度变化 +0.00%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **15.64**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case3_fixed_sub\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: Max-Area at STA<=-20.13% verified (Area -17.38%, STA -17.36%, OLTP 32<=32, S53=13.90)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **10532** tokens（输入 6319 + 输出 4213）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **20.97 s**（LLM 推理 14.49 s + EDA 综合验证 6.47 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 426.132 | 32 | 434.644 | 62 | 1240.17 | BASE |
| 1 | Area-Minimized [14,2,15] Tiny-Middle | PASS | 363.356 | 32 | 359.100 | 62 | 1024.85 | BEST |
