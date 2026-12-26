# Sequential RTL PPA Synthesis Strategies (Yosys + ABC + Nangate45)

1. **Duplicate / Shadow Register Elimination**:
   - Check if multiple registers store identical values or state transitions (e.g., `data_out_reg` mirroring `data_out`, or pipeline control flags duplicating shift-register bits). Delete dead/shadow registers and merge identical state bits.

2. **Two's-Complement Negator & Adder Sharing**:
   - Anti-pattern: computing `~X + 1'b1` (`-X`) independently on multiple wide vectors (`dividend`, `divisor`, `REMAINER`, `QUOTIENT`), or computing redundant bit-widths (e.g., 9-bit subtractor when MSB is known).
   - Optimal pattern: simplify conditional negation `neg ? -x : x` as `(x ^ {W{neg}}) + neg` (single XOR array + carry-in `neg`!), share adders across idle/active phases if timing allows, and trim unused register bits (e.g., if a bit of a register is constant after load or derivable from another register).

3. **Pointer / Counter & Status Flag Simplification**:
   - In FIFOs/LIFOs/accumulators: avoid updating flags (`FULL`, `EMPTY`) via repeated ternary comparisons before and after `SP +/- 1`. Precompute next pointer `sp_next` with ONE adder/inc-dec block and derive `EMPTY`/`FULL` directly from minimal bits of `sp_next`.
   - **CRITICAL**: If baseline RTL assigns `'bx` (`dataOut = 4'hx`) on push/idle cycles, preserve `4'hx` on those exact cycles so strict VCD waveform comparison (`preset_file`) matches 100%, while letting Yosys treat `'bx` as hardware don't-care during synthesis!

4. **Pipeline Register & Recirculation Mux Optimization**:
   - Explicit `else q <= q;` with enable `if (en)` synthesizes a 2:1 `MUX2_X1` (`1.862 um2/bit` in Nangate45, since Nangate45 has no native clock-enabled `DFFE` cell!).
   - Check whether downstream logic or output ports observe intermediate registers during `en == 0`. Never remove enable gating on registers directly driving observable outputs when `en == 0` stalls the output in baseline, UNLESS proven cycle-by-cycle equivalent by `rtl_cli.py eval`!
   - Check whether operand pipeline shift registers (`a_ff`, `b_ff`) vs sum shift registers can be reorganized ONLY if latency & cycle-by-cycle output `result` and `o_en` remain 100% identical on every clock cycle (including `i_en == 0` bubbles!).
