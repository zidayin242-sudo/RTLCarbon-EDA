# RTL 优化闭环报告 (RTLCarbon Agent System)

生成时间: 2026-11-18 19:38:25  
基线: `E:\大三上\EDA\RTLCarbon\case\bench\barrel\barrel_v1_mux.v`  (top=`barrel_shifter`, 类型=`combinational`)
Agent 运行框架: 官方 LangGraph 1.2.22 (`langgraph.graph.state.StateGraph`)

## 1. 核心评分结果（Yosys 综合 + Nangate45 工艺库映射）

| 指标 | 基线 | 优化后 | 变化 |
|---|---|---|---|
| 面积 (µm²) [Official] | 44.688 | 40.964 | -8.33% |
| 逻辑深度 (ltp, 越小越快) [Official] | 3 | 2 | -33.33% |
| 全芯片总面积 (µm²) [Flatten+DFF] | 39.368 | 38.570 | -2.03% |
| 寄存器级间深度 (ltp -noff) [Flatten+DFF] | 4 | 4 | +0.00% |
| 等价性 (多级仿真 + 形式化) | — | — | **PASS** |

## 2. 验收结论

- ✅ **接受 (Round 5 最优解)**：功能 100% 等价，面积显著下降（-8.33%），逻辑深度未恶化（-33.33%）。
- 综合收益评分 $S_{PPA}$ (5:3 面积/时序加权): **12.78**
- 等价性验证：3 级混合验证（Yosys 端口/锁存器检查 + `iverilog` VCD 波形逐时刻比对 [file+smart_auto] + Yosys Formal SAT/Induction），日志见 `E:\大三上\EDA\RTLCarbon\work\barrel\equiv\equiv.log`。

## 3. 效率与成本统计（Token & Runtime）

- 优化迭代轮数: **5** 轮（最优解出于第 **5** 轮，收敛原因: Reached max rounds (5)）
- 大模型调用次数: **5** 次
- 累计估算 Token 消耗: **15582** tokens（输入 10171 + 输出 5411）
- 总耗时 (Runtime): **37.98 s**（LLM 推理 28.93 s + EDA 综合验证 9.05 s）

## 4. 多轮闭环迭代轨迹

| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | Status |
|---|---|---|---|---|---|---|---|
| 0 | Baseline | — | 44.688 | 3 | 39.368 | 4 | BASE |
| 1 | two-stage submodule partition with c | PASS | 40.964 | 3 | 39.368 | 4 | BEST |
| 2 | fuse sh1+sh2 into a single 4:1-mux s | PASS | 40.698 | 2 | 39.368 | 4 | BEST |
| 3 | single fused 4:1-mux stage (shift 0– | FAIL | — | — | — | — | FAIL |
| 4 | correct 4-bit stage + properly decod | FAIL | — | — | — | — | FAIL |
| 5 | two-stage (4-bit shift + corrected f | PASS | 40.964 | 2 | 38.570 | 4 | BEST |
