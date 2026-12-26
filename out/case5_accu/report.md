# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-12-20 19:17:40  
基线: `E:\大三上\EDA\RTLCarbon\case\case5\rtl.v`  (top=`verified_accu`, 类型=`sequential`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 76.342 | 75.012 | -1.74% |
| 逻辑深度 (ltp, 越小越快) [Official] | 51 | 51 | +0.00% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 151.620 | 140.980 | -7.02% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 18 | 17 | -5.56% |
| 最长路径延时 (STA Delay, ps) [Flatten+STA] | 332.22 | 330.06 | -0.65% |
| 静态漏电功耗 (Leakage Power, nW) [Nangate45] | 3016.78 | 2699.71 | -10.51% |
| 动态翻转电容代理 (Switching Cap, fF) [Nangate45] | 353.31 | 307.85 | -12.87% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 2 最优解)**：通过等价性门控，面积变化 -1.74%、逻辑深度变化 +0.00%，两种口径均满足不退化约束。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **4.59**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\case5_accu\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **3** 轮（最优解出于第 **2** 轮，收敛原因: Reached max rounds (3)）
- 大模型调用次数: **2** 次
- 累计计入 Token: **19169** tokens（输入 4920 + 输出 14249）
- 用量来源：供应商回传优先；未收到最终用量时保守预留。用量未知的请求 **0** 次，保守预留 **0** Token（不等同于实际账单）。
- 成本策略：`{'token_budget': 75000, 'max_tokens': 3072, 'case_timeout': 540, 'enable_thinking': False, 'adaptive_thinking': True, 'local_search': True}`；本地候选也经过完整验证，重跑缓存须重新验收。
- 总耗时 (Runtime): **56.10 s**（LLM 推理 49.85 s + EDA 综合验证 6.19 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |
|---|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 76.342 | 51 | 151.620 | 18 | 332.22 | BASE |
| 1 | revalidate_content_cache | PASS | 75.012 | 51 | 142.842 | 17 | 316.16 | VALID |
| 2 | gray_counter_neg_split_accumulator | PASS | 75.012 | 51 | 140.980 | 17 | 330.06 | BEST |
| 3 | gray_counter_neg_split_accumulator | CACHED | 75.012 | 51 | 140.980 | 17 | — | CACHED |
