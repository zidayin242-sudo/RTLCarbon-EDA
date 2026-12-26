---
name: rtl-optimizer
description: >-
  Executes automated closed-loop RTL synthesis optimization, 3-stage equivalence
  verification (Yosys Formal + Icarus Verilog waveform comparison), and Nangate45
  PPA evaluation. Activate this skill whenever asked to optimize Verilog/SystemVerilog
  RTL modules, run public or hidden EDA benchmark cases, or generate PPA reports.
---

# Closed-Loop RTL Optimization Skill (`rtl-optimizer`)

Use this skill to optimize one or many Verilog/SystemVerilog modules in a token-efficient closed loop.

## Mode A: Batch / Multi-Case Automated Execution (Recommended)

Use the `run_workflow` tool to execute [rtl_opt_workflow.py](../../../workflows/rtl_opt_workflow.py), which orchestrates parallel per-case closed-loop optimization (`Init -> Generate -> 3-Stage Verify -> [Repair Loop] -> Dual-Metric Yosys Synth -> [PPA Refinement Loop] -> Finalize Report`):

- **Optimize all 8 public cases**:
  Call `run_workflow` with `ScriptPath` pointing to `workflows/rtl_opt_workflow.py` and `Args={"max_rounds": 4}`.
- **Optimize custom / hidden cases** (e.g. `hidden_001.v`..`hidden_004.v`):
  Pass `Args={"cases": [{"name": "hidden_001", "baseline": "path/to/hidden_001.v", "top": ""}], "max_rounds": 4}`.

## Mode B: Interactive Single-Module Step-by-Step Execution

When optimizing a single module directly in conversation without spawning a workflow:

1. **Initialize Baseline & Preprocessed EDA Profile** (0 raw logs):
   ```powershell
   python rtl_cli.py init --baseline <path/to/design.v> --outdir out/<case_name>
   ```
2. **Consult Domain Synthesis Reference (Only as needed)**:
   - Combinational circuits: read [comb_strategies.md](./references/comb_strategies.md)
   - Sequential circuits: read [seq_strategies.md](./references/seq_strategies.md)
3. **Write Candidate & Run Atomic Closed-Loop Step**:
   Save candidate Verilog to `work/<case_name>/draft.v`, then run:
   ```powershell
   python rtl_cli.py eval --workdir work/<case_name> --cand work/<case_name>/draft.v --strategy "<short_tag>"
   ```
   - If `equiv == "FAIL"`: inspect the concise `error_log` field in the JSON output and fix the exact root cause.
   - If `equiv == "PASS"` and `converged == false`: target remaining dominant Nangate45 cells and critical-path endpoints for an orthogonal PPA improvement.
4. **Finalize Output & Report**:
   ```powershell
   python rtl_cli.py finalize --workdir work/<case_name>
   ```
   Outputs verified best RTL to `out/<case_name>/optimized.v`, report to `out/<case_name>/report.md`, and metrics to `out/<case_name>/metrics.json`.
