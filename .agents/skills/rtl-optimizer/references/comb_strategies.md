# Combinational RTL PPA Synthesis Strategies (Yosys + ABC + Nangate45)

1. **Fused Comparison + Subtraction (Restoring Division & Magnitude Diff)**:
   - Anti-pattern: computing `gt = (B < A)` AND `diff = A - B` separately instantiates two carry chains per stage (`$lt` + `$sub`).
   - Optimal pattern: compute a single `(W+1)`-bit difference `wire [W:0] sub = {1'b0, A} - {1'b0, B};` (or `A - B` when comparing `A >= B`).
     - `~sub[W]` means `A >= B`; if testing strict `A > B` (`B < A`), compute `wire [W:0] sub = {1'b0, B} - {1'b0, A};` where **`sub[W]` (borrow) IS literally `B < A`**, and when `B < A`, `A - B` wait — even cleaner: compute `wire [W:0] diff = {1'b0, A} + {1'b0, ~B} + 1'b1;` or `wire [W:0] diff = {1'b0, A} - {1'b0, B};`! Wait: if `A > B` is needed AND `A - B` is needed:
       - Note `A >= B` (`~diff[W]`) vs `A > B`: in restoring division, check carefully whether baseline tests `B < cand` (`cand > B`, strictly greater!) or `cand >= B`!
       - If baseline tests `B < cand` (`cand >= B + 1`) AND computes `cand - B`: notice `cand - B` has borrow `0` when `cand >= B`, NOT `cand > B`! To get BOTH `cand > B` AND `cand - B` from ONE carry chain, either check if `cand > B` vs `cand >= B` matters, OR observe: `wire [W:0] d = {1'b0, cand} + {1'b0, ~B};` (carry-in = `0` instead of `1`!!):
         - `{1'b0, cand} + {1'b0, ~B}` = `cand + (2^W - 1 - B) = 2^W + (cand - B - 1)`!
         - Carry-out `d[W] == 1` **iff `cand - B - 1 >= 0` iff `cand > B` (`B < cand`)**!!
         - Wait: if `d = cand + ~B`, then `cand - B = d[W-1:0] + 1'b1` (which would need `+1`) — OR instead: compute `wire [W:0] diff = {1'b0, cand} - {1'b0, B};` (1 carry chain) + zero-detect? No, zero-detect adds logic; check whether ABC shares `cand - B` and `B < cand`, or factor common `~B` inverter and `B != 0` logic! Always verify with `rtl_cli.py eval`!

2. **Resource Sharing Across Mutually Exclusive Branches**:
   - Anti-pattern: instantiating `a + b` in one `if` branch, `b + a` in an `else` branch, and `a - b` in another branch, plus `a > b` comparator!
   - Optimal pattern: hoist ONE shared adder `sum = a_mag + b_mag` and ONE shared signed/magnitude subtractor `diff = {1'b0, a_mag} - {1'b0, b_mag}` (where borrow `diff[W]` gives `a_mag < b_mag` and `diff[W-1:0] == 0` gives equality!), eliminating 3–5 redundant 31-bit carry chains at once AND cutting critical path depth!

3. **Hierarchy Awareness in Official Yosys Recipe**:
   - Official `opti_demo` script runs `hierarchy -top <top>; proc; opt; techmap; opt; abc -liberty <lib>; stat -liberty <lib>; ltp` (NO `flatten`).
   - Unflattened leaf submodules prevent constant propagation (`in1 = 1'b0` stays a `MUX2_X1` instead of `AND2_X1`), BUT in `ltp` each submodule instance counts as 1 topological hop in `<top>`. Always verify BOTH `Official LTP` and `Full-ASIC LTP` via `rtl_cli.py eval`!
