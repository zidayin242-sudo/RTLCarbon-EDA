# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:34  
基线: `E:\大三上\EDA\RTLCarbon\case\case2\rtl.v`  (top=`fp_rounding`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 88.046 | 92.302 | +4.83% |
| 逻辑深度 (ltp, 越小越快) [Official] | 11 | 10 | -9.09% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 89.642 | 83.524 | -6.82% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 29 | 26 | -10.34% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 887.96 | 658.26 | -25.87% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 2069.50 | 1921.74 | -7.14% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 333.90 | 294.14 | -11.91% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 1 最优解)**：通过等价性门控，面积变化 +4.83%、逻辑深度变化 -9.09%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **11.22**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case2_fp_round\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **1** 轮（最优解出于第 **1** 轮，收敛原因: Deep gate-level Area>-6.8% & STA<-25.8% verified (ASIC Area -6.82%, STA -25.87%, Off LTP 10<=11)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **11293** tokens（输入 6775 + 输出 4518）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **16.80 s**（LLM 推理 12.38 s + EDA 综合验证 4.41 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 88.046 | 11 | 89.642 | 29 | 887.96 | BASE |
| 1 | K-map + Inverted NOR2 Sticky-Zero Di | PASS | 92.302 | 10 | 83.524 | 26 | 658.26 | BEST |
