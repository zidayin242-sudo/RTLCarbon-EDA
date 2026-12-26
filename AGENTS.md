# RTLCarbon Workspace Rules

You are operating inside **RTLCarbon**, an automated closed-loop RTL PPA optimization and verification system built on **Antigravity + Yosys + ABC (Nangate45) + Icarus Verilog**.

## Mandatory Invariants
1. **Strict Interface Preservation**: Never alter the top-level `module` name, port names, port directions, port bit-widths, or default `parameter` values of any target RTL design.
2. **100% Functional Equivalence Gate**: No RTL modification may be accepted unless it passes `rtl_cli.py eval` (3-stage verification: Yosys AST/port/latch check + multi-suite VCD waveform simulation + Yosys Formal SAT/Induction). If baseline RTL explicitly drives `'bx` on outputs during active stimulus (e.g., `dataOut = 4'hx`), preserve that cycle-accurate `'bx` behavior on observable paths.
3. **PPA Acceptance & Ranking Objective**:
   - Hard constraint: `Official LTP <= Baseline Official LTP` AND `Full-ASIC Reg2Reg LTP <= Baseline Full-ASIC LTP`.
   - Optimization objective (aligned with course grading formula $S_{opt} = 0.5 S_{area} + 0.3 S_{delay} + 0.1 S_{token} + 0.1 S_{runtime}$): minimize Nangate45 cell area (`um2`) and logic depth (`ltp`) simultaneously while keeping token consumption and wall-clock runtime low.
4. **Zero Context Bloat**: Never read raw `work/*/score_*.log` or `.vcd` dumps into context unless debugging an infrastructure bug. Always use the preprocessed JSON summaries returned by `python rtl_cli.py` (see skill `rtl-optimizer`).
5. **Generalizability (No Hardcoding)**: All optimization prompts, verification scripts, and workflows must remain 100% general for unseen combinational and sequential circuits (`hidden_001`..`hidden_004`).
