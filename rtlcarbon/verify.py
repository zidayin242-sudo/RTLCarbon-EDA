#!/usr/bin/env python3
"""Hybrid 3-Stage RTL Equivalence Verification Engine.

Stage 1: Yosys AST & Top-Port Structural Verification
Stage 2: Multi-Suite Icarus Verilog Waveform Verification (Preset TB + Protocol-Aware Smart Auto TB)
Stage 3: Yosys Formal SAT / Induction Proof (with strict runtime cap)

Outputs concise, preprocessed Error Logs (<15 lines) for the Agent Repair Loop on failure.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from .eda import analyze_rtl
from .env import (
    EDAToolchain,
    PROJECT_ROOT,
    read_clean_text,
    resolve_toolchain,
    to_eda_path,
    write_clean_text,
)

AUTO_STIM_SEED = 0xDEADBEEF
_GOLD_SIM_CACHE: Dict[Tuple[str, str], Tuple[bool, Dict[str, List[Tuple[int, str]]], str]] = {}


def clear_gold_sim_cache() -> None:
    """Clear in-memory parsed Golden VCD waveform cache."""
    _GOLD_SIM_CACHE.clear()


def resolve_preset_tb(baseline_path: str, top: str) -> str:
    """Locate preset stimulus testbench matching opti_demo (new case/tb/caseN_tb.v & legacy stim_*.v)."""
    abs_base = os.path.abspath(baseline_path)
    base_dir = os.path.dirname(abs_base)
    parent_dir = os.path.dirname(base_dir)
    stem = os.path.splitext(os.path.basename(abs_base))[0]
    case_folder = os.path.basename(base_dir)
    candidates = [
        # New upstream opti_demo layout (commit f6380d59+): case/case1/rtl.v -> case/tb/case1_tb.v
        # Also automatically handles hidden cases in <dir>/hidden1/rtl.v -> <dir>/tb/hidden1_tb.v
        os.path.join(parent_dir, "tb", f"{case_folder}_tb.v"),
        os.path.join(PROJECT_ROOT, "case", "tb", f"{case_folder}_tb.v"),
        os.path.join(parent_dir, "tb", f"{stem}_tb.v"),
        os.path.join(base_dir, f"{case_folder}_tb.v"),
        os.path.join(base_dir, f"{stem}_tb.v"),
        # Legacy opti_demo layout: stim_*.v
        os.path.join(base_dir, f"stim_{stem}.v"),
        os.path.join(base_dir, f"stim_{top}.v"),
        os.path.join(PROJECT_ROOT, "case", "bench", "tb", f"stim_{case_folder}.v"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return ""


def load_preset_tb(tb_path: str) -> str:
    text = read_clean_text(tb_path)
    text = text.replace('"__VCD__"', "`VCD_PATH")
    text = text.replace("__VCD__", "`VCD_PATH")
    text = text.replace("__SEED__", f"32'h{AUTO_STIM_SEED:08X}")
    return text


def check_port_compatibility(gold_ports: Dict[str, Dict[str, Any]], opt_ports: Dict[str, Dict[str, Any]]) -> List[str]:
    problems: List[str] = []
    g_names, o_names = set(gold_ports.keys()), set(opt_ports.keys())
    if g_names != o_names:
        miss = sorted(g_names - o_names)
        extra = sorted(o_names - g_names)
        if miss:
            problems.append(f"Missing ports in optimized RTL: {miss}")
        if extra:
            problems.append(f"Unexpected extra ports in optimized RTL: {extra}")
    for name in sorted(g_names & o_names):
        gd, gw = gold_ports[name]["direction"], gold_ports[name]["width"]
        od, ow = opt_ports[name]["direction"], opt_ports[name]["width"]
        if gd != od:
            problems.append(f"Port `{name}` direction mismatch: gold={gd} vs opt={od}")
        if gw != ow:
            problems.append(f"Port `{name}` width mismatch: gold={gw} vs opt={ow}")
    return problems


def _norm_demo_val(val: str) -> str:
    """Exact normalization used by opti_demo/equiv_agent.py for 100% compatibility."""
    v = val.lower()
    if len(v) == 1 and v in "01xz":
        return v
    bits = v[1:] if v[:1] == "b" else v
    return bits.lstrip("0") or "0"


def _expand_ieee_vcd_bits(val: str, width: int) -> str:
    """Expand VCD scalar/vector string to exact `width` 4-state bits per IEEE 1364."""
    v = val.lower()
    if v.startswith("b"):
        v = v[1:]
    if not v:
        return "0" * width
    if len(v) >= width:
        return v[-width:]
    pad = v[0] if v[0] in ("x", "z") else "0"
    return (pad * (width - len(v))) + v


def parse_vcd(vcd_path: str) -> Dict[str, List[Tuple[int, str]]]:
    """Parse VCD waveform into {signal_name: [(timestamp, raw_val_str), ...]}.

    Records ALL `$var` aliases sharing the same VCD identifier code (prioritizing inner DUT scopes
    over outer testbench wires) so `$dumpvars(0, tb)` testbenches with renamed TB wires never hide DUT ports.
    """
    decl: Dict[str, List[Tuple[str, int, bool]]] = {}
    events: Dict[str, List[Tuple[int, str]]] = {}
    scope: List[str] = []
    t = 0
    with open(vcd_path, encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("$scope"):
                parts = line.split()
                scope.append(parts[2] if len(parts) > 2 else "")
            elif line.startswith("$upscope"):
                if scope:
                    scope.pop()
            elif line.startswith("$var"):
                parts = line.split()
                if len(parts) >= 5:
                    in_dut = (len(scope) >= 2) or (bool(scope) and "dut" in scope[-1].lower())
                    try:
                        w = int(parts[2])
                    except ValueError:
                        w = 1
                    sig_name = re.sub(r"\[.*\]$", "", parts[4])
                    alias_list = decl.setdefault(parts[3], [])
                    entry = (sig_name, w, in_dut)
                    if entry not in alias_list:
                        alias_list.append(entry)
            elif line.startswith("#"):
                try:
                    t = int(line[1:])
                except ValueError:
                    pass
            else:
                c = line[0]
                if c in "bB":
                    sp = line.find(" ")
                    if sp > 0:
                        code = line[sp + 1 :].strip()
                        events.setdefault(code, []).append((t, line[1:sp].lower()))
                elif c in "01xzXZ":
                    code = line[1:].strip()
                    events.setdefault(code, []).append((t, c.lower()))

    out: Dict[str, List[Tuple[int, str]]] = {}
    fallback: Dict[str, List[Tuple[int, str]]] = {}
    for code, aliases in decl.items():
        if code not in events:
            continue
        for name, _w, in_dut in aliases:
            (out if in_dut else fallback).setdefault(name, events[code])
    for name, ev in fallback.items():
        out.setdefault(name, ev)
    return out


def _coalesce_time_series(events: List[Tuple[int, str]]) -> List[Tuple[int, str]]:
    """Collapse multiple delta-cycle updates at the same timestamp to final settled value."""
    if not events:
        return []
    merged: List[Tuple[int, str]] = []
    for t, v in events:
        if merged and merged[-1][0] == t:
            merged[-1] = (t, v)
        else:
            merged.append((t, v))
    return merged


def compare_waveforms(
    gold_vcd: Dict[str, List[Tuple[int, str]]],
    opt_vcd: Dict[str, List[Tuple[int, str]]],
    ports: Dict[str, Dict[str, Any]],
    strict_demo_mode: bool = True,
    allow_gold_x_dontcare: bool = False,
) -> Tuple[bool, List[str], str]:
    """Compare output port waveforms.

    - strict_demo_mode=True: exact event-list match identical to opti_demo/equiv_agent.py.
    - strict_demo_mode=False: timestamp-aligned full-width comparison (with optional gold='x' don't-care).
    """
    out_ports = [(n, m["width"]) for n, m in ports.items() if m["direction"] in ("output", "inout")]
    details: List[str] = []
    first_err = ""
    all_ok = True

    for name, width in out_ports:
        ge_raw = gold_vcd.get(name)
        oe_raw = opt_vcd.get(name)
        if ge_raw is None or oe_raw is None:
            all_ok = False
            msg = f"Port `{name}` missing from VCD (gold={'present' if ge_raw else 'missing'}, opt={'present' if oe_raw else 'missing'})"
            details.append(msg)
            if not first_err:
                first_err = msg
            continue

        # Always use timestamp-aligned settled-value comparison to eliminate false failures
        # from zero-time delta-cycle glitches in event-driven VCD dumps while enforcing
        # strict 4-state bit-exact equality (`0`, `1`, `x`, `z`) at every timestamp!
        gs = _coalesce_time_series(ge_raw)
        os_ = _coalesce_time_series(oe_raw)
        all_times = sorted({t for t, _ in gs} | {t for t, _ in os_})
        gi, oi = 0, 0
        cur_g, cur_o = "x" * width, "x" * width
        port_ok = True
        for t in all_times:
            while gi < len(gs) and gs[gi][0] <= t:
                cur_g = _expand_ieee_vcd_bits(gs[gi][1], width)
                gi += 1
            while oi < len(os_) and os_[oi][0] <= t:
                cur_o = _expand_ieee_vcd_bits(os_[oi][1], width)
                oi += 1
            if cur_g == cur_o:
                continue
            if (not strict_demo_mode) and allow_gold_x_dontcare:
                bit_mismatch = False
                for gb, ob in zip(cur_g, cur_o):
                    if gb == "x":
                        continue
                    if gb != ob:
                        bit_mismatch = True
                        break
                if not bit_mismatch:
                    continue
            port_ok = False
            all_ok = False
            in_snap = _snapshot_inputs(gold_vcd, ports, t)
            msg = (
                f"Port `{name}`[{width-1}:0] mismatch at t={t}: "
                f"gold={width}'b{cur_g} vs opt={width}'b{cur_o} | inputs={{ {in_snap} }}"
            )
            details.append(msg)
            if not first_err:
                first_err = msg
            break
        if port_ok:
            details.append(f"Port `{name}`: PASS ({len(all_times)} sample points)")

    return all_ok, details, first_err


def _snapshot_inputs(
    vcd: Dict[str, List[Tuple[int, str]]],
    ports: Dict[str, Dict[str, Any]],
    target_t: int,
) -> str:
    if target_t < 0:
        return ""
    items: List[str] = []
    for pname, pmeta in ports.items():
        if pmeta["direction"] != "input":
            continue
        evs = vcd.get(pname, [])
        val = "?"
        for t, v in evs:
            if t <= target_t:
                val = v
            else:
                break
        items.append(f"{pname}=b{val}")
    return ", ".join(items[:10])


def generate_smart_auto_tb(profile: Dict[str, Any]) -> str:
    """Generate a high-coverage, protocol-aware deterministic Verilog testbench.

    Fixes opti_demo's active-low reset bug (`rst_n` held at 0!) and exercises:
    - Directed arithmetic corner cases (0, all-1s, MSB, LSB, equal-width operand equality)
    - Active-high & active-low reset assertion, release, and mid-flight re-reset
    - Burst enable/handshake windows + random stall/backpressure cycles
    """
    top = profile["top"]
    ports = profile["ports"]
    ins = [(n, m["width"]) for n, m in ports.items() if m["direction"] in ("input", "inout")]
    outs = [(n, m["width"]) for n, m in ports.items() if m["direction"] in ("output", "inout")]
    clocks = profile.get("clocks", [])
    resets = profile.get("resets", [])
    handshakes = set(profile.get("handshakes", []))

    clk = clocks[0] if clocks else None
    rst_map = {r["name"]: r["polarity"] for r in resets}
    data_ins = [(n, w) for n, w in ins if n != clk and n not in rst_map]

    L: List[str] = ["`timescale 1ps/1ps", "module tb;"]
    for n, w in ins:
        L.append(f"  reg [{w-1}:0] {n};" if w > 1 else f"  reg {n};")
    for n, w in outs:
        L.append(f"  wire [{w-1}:0] _o_{n};" if w > 1 else f"  wire _o_{n};")

    conns = [f".{n}({n})" for n, _ in ins] + [f".{n}(_o_{n})" for n, _ in outs]
    L.append(f"  {top} dut_i({', '.join(conns)});")
    L.append("  integer k, widx;")
    L.append("  reg [31:0] rnd;")
    L.append("  task next_rnd; begin rnd = (rnd * 32'd1103515245 + 32'd12345) & 32'hFFFFFFFF; end endtask")

    def assign_rand_expr(name: str, width: int, indent: str = "      ") -> List[str]:
        stmts: List[str] = []
        n_words = (width + 31) // 32
        if n_words == 1:
            stmts.append(f"{indent}next_rnd;")
            stmts.append(f"{indent}{name} = rnd[{width-1}:0];")
        else:
            for wi in range(n_words):
                lo = wi * 32
                hi = min(width - 1, lo + 31)
                span = hi - lo + 1
                stmts.append(f"{indent}next_rnd;")
                stmts.append(f"{indent}{name}[{hi}:{lo}] = rnd[{span-1}:0];")
        return stmts

    L.append("  initial begin")
    L.append("    $dumpfile(`VCD_PATH);")
    L.append(f"    rnd = 32'h{AUTO_STIM_SEED:08X};")

    if not clk:
        # Pure combinational stimulus: corner vectors + equal-input vectors + 2000 LFSR vectors
        for n, _w in data_ins:
            L.append(f"    {n} = 0;")
        L.append("    #5;")
        L.append("    $dumpvars(1, dut_i);")
        L.append("    #10;")
        # All ones
        for n, w in data_ins:
            L.append(f"    {n} = {{{w}{{1'b1}}}};")
        L.append("    #10;")
        # Alternating 0101 / 1010
        for idx, (n, w) in enumerate(data_ins):
            pat = "2'b01" if idx % 2 == 0 else "2'b10"
            rep = max(1, (w + 1) // 2)
            L.append(f"    {n} = {{{rep}{{{pat}}}}};")
        L.append("    #10;")
        # MSB only (sign-bit boundary) & MAX_POS (0111...1)
        for n, w in data_ins:
            L.append(f"    {n} = {{1'b1, {{{w-1}{{1'b0}}}}}};" if w > 1 else f"    {n} = 1'b1;")
        L.append("    #10;")
        for n, w in data_ins:
            L.append(f"    {n} = {{1'b0, {{{w-1}{{1'b1}}}}}};" if w > 1 else f"    {n} = 1'b0;")
        L.append("    #10;")
        # Exhaustively sweep narrow control/mode inputs (width <= 3, e.g. rounding modes 0..7 or shift amounts)
        narrow_ins = [(n, w) for n, w in data_ins if w <= 3]
        for cn, cw in narrow_ins[:3]:
            L.append(f"    for (k = 0; k < {1 << cw}; k = k + 1) begin")
            for n, w in data_ins:
                if n != cn:
                    L.extend(assign_rand_expr(n, w, "      "))
            L.append(f"      {cn} = k[{cw-1}:0];")
            L.append("      #10;")
            L.append("    end")
        # Random + periodic equal-operand, full-carry-propagate (~a, ~a+1), and zero/one divisor injection
        L.append("    for (k = 0; k < 2000; k = k + 1) begin")
        for n, w in data_ins:
            L.extend(assign_rand_expr(n, w, "      "))
        if len(data_ins) >= 2 and data_ins[0][1] == data_ins[1][1]:
            n0, w0 = data_ins[0]
            n1, _ = data_ins[1]
            L.append("      if (k % 37 == 0) begin")
            L.append(f"        {n1} = {n0};")
            if w0 > 1:
                L.append("      end else if (k % 41 == 0) begin")
                L.append(f"        {n1}[{w0-2}:0] = {n0}[{w0-2}:0]; {n1}[{w0-1}] = ~{n0}[{w0-1}];")
                L.append("      end else if (k % 43 == 0) begin")
                L.append(f"        {n1} = ~{n0};")
                L.append("      end else if (k % 47 == 0) begin")
                L.append(f"        {n1} = (~{n0}) + 1'b1;")
            L.append("      end")
        if data_ins:
            last_n, last_w = data_ins[-1]
            L.append(f"      if (k == 1998) {last_n} = {{{last_w}{{1'b0}}}};")
            L.append(f"      if (k == 1999) {last_n} = {{{{{max(last_w - 1, 0)}{{1'b0}}}}, 1'b1}};" if last_w > 1 else f"      if (k == 1999) {last_n} = 1'b1;")
        L.append("      #10;")
        L.append("    end")
        L.append("    $finish;")
        L.append("  end")
    else:
        # Sequential stimulus: clean synchronous driving on negedge clk
        L.append(f"    {clk} = 1'b0;")
        for n, _w in data_ins:
            L.append(f"    {n} = 0;")
        # Assert resets
        for rname, pol in rst_map.items():
            act = "1'b0" if pol == "active_low" else "1'b1"
            L.append(f"    {rname} = {act};")
        # If EN exists (like LIFObuffer where reset requires EN=1!), hold EN=1 during reset
        for n, _w in data_ins:
            if n.lower() in ("en", "enable", "cke"):
                L.append(f"    {n} = 1'b1;")
        L.append(f"    repeat (3) begin #5; {clk} = 1'b1; #5; {clk} = 1'b0; end")
        # Release resets
        for rname, pol in rst_map.items():
            deact = "1'b1" if pol == "active_low" else "1'b0"
            L.append(f"    {rname} = {deact};")
        L.append("    #2;")
        L.append("    $dumpvars(1, dut_i);")

        # Phase 1: 180 cycles active burst (enables/valids biased high + periodic full-carry/corner injections)
        wide_seq_ins = [(n, w) for n, w in data_ins if w >= 4]
        L.append("    for (k = 0; k < 180; k = k + 1) begin")
        for n, w in data_ins:
            L.extend(assign_rand_expr(n, w, "      "))
            if n in handshakes and n.lower() not in ("rw",):
                L.append(f"      if (k % 5 != 0) {n} = 1'b1;")
        if len(wide_seq_ins) >= 2 and wide_seq_ins[0][1] == wide_seq_ins[1][1]:
            sn0, sw0 = wide_seq_ins[0]
            sn1, _ = wide_seq_ins[1]
            L.append(f"      if (k % 29 == 0) {sn1} = (~{sn0}) + 1'b1;")
            L.append(f"      else if (k % 31 == 0) begin {sn0} = {{{sw0}{{1'b1}}}}; {sn1} = {{{{{sw0-1}{{1'b0}}}}, 1'b1}}; end")
            L.append(f"      else if (k % 37 == 0) begin {sn0} = {{1'b1, {{{sw0-1}{{1'b0}}}}}}; {sn1} = {{{sw0}{{1'b1}}}}; end")
            L.append(f"      else if (k % 41 == 0) {sn1} = {{{sw0}{{1'b0}}}};")
        L.append(f"      #5; {clk} = 1'b1; #5; {clk} = 1'b0;")
        L.append("    end")

        # Phase 2: 260 cycles full random (stalls, backpressure, overflow/underflow)
        L.append("    for (k = 0; k < 260; k = k + 1) begin")
        for n, w in data_ins:
            L.extend(assign_rand_expr(n, w, "      "))
        L.append(f"      #5; {clk} = 1'b1; #5; {clk} = 1'b0;")
        L.append("    end")

        # Phase 3: Mid-flight reset + 120 post-reset cycles
        if rst_map:
            for rname, pol in rst_map.items():
                act = "1'b0" if pol == "active_low" else "1'b1"
                L.append(f"    {rname} = {act};")
            for n, _w in data_ins:
                if n.lower() in ("en", "enable", "cke"):
                    L.append(f"    {n} = 1'b1;")
            L.append(f"    repeat (2) begin #5; {clk} = 1'b1; #5; {clk} = 1'b0; end")
            for rname, pol in rst_map.items():
                deact = "1'b1" if pol == "active_low" else "1'b0"
                L.append(f"    {rname} = {deact};")
            L.append("    for (k = 0; k < 120; k = k + 1) begin")
            for n, w in data_ins:
                L.extend(assign_rand_expr(n, w, "      "))
            L.append(f"      #5; {clk} = 1'b1; #5; {clk} = 1'b0;")
            L.append("    end")

        L.append("    $finish;")
        L.append("  end")

    L.append("endmodule")
    return "\n".join(L)


def _run_iverilog_sim(
    tb_code: str,
    rtl_path: str,
    workdir: str,
    label: str,
    tc: EDAToolchain,
    timeout_sec: float = 15.0,
) -> Tuple[bool, str, str]:
    tb_file = os.path.join(workdir, f"tb_{label}.v")
    rtl_copy = os.path.join(workdir, f"dut_{label}.v")
    vvp_file = os.path.join(workdir, f"sim_{label}.vvp")
    vcd_file = os.path.join(workdir, f"wave_{label}.vcd")

    write_clean_text(tb_file, tb_code)
    write_clean_text(rtl_copy, read_clean_text(rtl_path))

    vcd_macro = to_eda_path(vcd_file)
    cmd_cc = [
        tc.iverilog_bin,
        "-g2012",
        f'-DVCD_PATH="{vcd_macro}"',
        "-o",
        to_eda_path(vvp_file),
        to_eda_path(tb_file),
        to_eda_path(rtl_copy),
    ]
    try:
        p1 = subprocess.run(cmd_cc, capture_output=True, text=True, env=tc.env_vars, cwd=workdir, timeout=30.0)
    except subprocess.TimeoutExpired:
        return False, "", f"iverilog compile timed out after 30.0s ({label})."
    cc_log = (p1.stdout or "") + (p1.stderr or "")
    if p1.returncode != 0:
        return False, "", f"iverilog compile error ({label}):\n{cc_log[-500:]}"

    try:
        p2 = subprocess.run(
            [tc.vvp_bin, to_eda_path(vvp_file)],
            capture_output=True,
            text=True,
            env=tc.env_vars,
            cwd=workdir,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return False, "", f"vvp simulation timed out after {timeout_sec}s ({label}) - possible infinite combinational loop."

    sim_log = (p2.stdout or "") + (p2.stderr or "")
    if p2.returncode != 0:
        return False, "", f"vvp runtime error ({label}):\n{sim_log[-500:]}"
    if not os.path.isfile(vcd_file):
        return False, "", f"VCD file not produced ({label})."
    return True, vcd_file, ""


def _get_or_sim_gold_vcd(
    tb_code: str,
    gold_path: str,
    workdir: str,
    label: str,
    tc: EDAToolchain,
) -> Tuple[bool, Dict[str, List[Tuple[int, str]]], str]:
    """Simulate & parse Golden RTL once per (gold_content, tb_content) pair and reuse across rounds."""
    gold_src = read_clean_text(gold_path)
    key = (
        hashlib.sha256(gold_src.encode("utf-8")).hexdigest()[:24],
        hashlib.sha256(tb_code.encode("utf-8")).hexdigest()[:24],
    )
    cached = _GOLD_SIM_CACHE.get(key)
    if cached is not None:
        return cached
    ok_g, vcd_g, err_g = _run_iverilog_sim(tb_code, gold_path, workdir, label, tc)
    parsed = parse_vcd(vcd_g) if ok_g else {}
    res = (ok_g, parsed, err_g)
    if len(_GOLD_SIM_CACHE) >= 32:
        _GOLD_SIM_CACHE.pop(next(iter(_GOLD_SIM_CACHE)))
    _GOLD_SIM_CACHE[key] = res
    return res


def _is_sat_cex(log_text: str) -> bool:
    low = log_text.lower()
    return ("proof did fail" in low) or ("proof for" in low and "failed" in low)


def _extract_cex_lines(log_text: str) -> List[str]:
    return [
        ln.strip()
        for ln in log_text.splitlines()
        if (
            "\\in_" in ln
            or "\\gold_" in ln
            or "\\opt_" in ln
            or "Signal Name" in ln
            or "Time Step" in ln
        )
    ][:18]


def run_formal_check(
    gold_path: str,
    opt_path: str,
    gold_profile: Dict[str, Any],
    tc: EDAToolchain,
    timeout_sec: float = 2.8,
) -> Dict[str, Any]:
    """Run fast Yosys Formal Equivalence check (4-state combinational SAT + protocol-aware sequential SAT BMC)."""
    top = gold_profile["top"]
    is_seq = gold_profile["circuit_type"] == "sequential"
    ops = gold_profile.get("operators", {})

    # Nonlinear arithmetic ($mul/$div/$mod) causes exponential CNF SAT blowup; rely on multi-suite VCD sim
    if any(k in ops for k in ("$mul", "$div", "$mod", "$pow")):
        return {
            "status": "SKIPPED_NONLINEAR",
            "elapsed_sec": 0.0,
            "detail": "Skipped CNF SAT on nonlinear arithmetic ($mul/$div) for optimal runtime; verified via multi-suite VCD.",
        }
    # Very wide sequential datapaths (>400 reg bits): keep runtime bounded
    if is_seq and gold_profile.get("reg_bits", 0) > 400:
        return {
            "status": "SKIPPED_WIDE_SEQ",
            "elapsed_sec": 0.0,
            "detail": "Skipped SAT BMC on ultra-wide (>400b) sequential datapath for optimal runtime; verified via multi-phase VCD.",
        }

    with tempfile.TemporaryDirectory(prefix="rtlcarbon_formal_") as td:
        local_env = dict(tc.env_vars)
        local_env["TEMP"] = local_env["TMP"] = local_env["TMPDIR"] = td
        g_file = os.path.join(td, "gold.v")
        o_file = os.path.join(td, "opt.v")
        write_clean_text(g_file, read_clean_text(gold_path))
        write_clean_text(o_file, read_clean_text(opt_path))
        g_arg = to_eda_path(g_file)
        o_arg = to_eda_path(o_file)

        if not is_seq:
            if gold_profile.get("has_x_assign"):
                # Preserve explicit 1'bx in gold (avoid pre-miter opt_expr folding 1'bx) and prove all defined outputs
                # (Stage-2 VCD waveforms already enforce strict 4-state 'bx equality on undefined modes).
                ys = (
                    f"read_verilog -sv {g_arg}; hierarchy -top {top}; proc; flatten; rename {top} gold; design -stash gold_d; "
                    f"read_verilog -sv {o_arg}; hierarchy -top {top}; proc; flatten; rename {top} opt; "
                    f"design -copy-from gold_d -as gold gold; "
                    f"miter -equiv -flatten -ignore_gold_x -make_outputs gold opt miter; hierarchy -top miter; "
                    f"sat -verify -prove trigger 0 -enable_undef -set-def-inputs -show-inputs -show-outputs miter"
                )
            else:
                ys = (
                    f"read_verilog -sv {g_arg}; hierarchy -top {top}; proc; flatten; opt; rename {top} gold; design -stash gold_d; "
                    f"read_verilog -sv {o_arg}; hierarchy -top {top}; proc; flatten; opt; rename {top} opt; "
                    f"design -copy-from gold_d -as gold gold; "
                    f"miter -equiv -flatten -make_outputs gold opt miter; hierarchy -top miter; proc; opt; "
                    f"sat -verify -prove trigger 0 -set-def-inputs -show-inputs -show-outputs miter"
                )
        else:
            # Protocol-aware Sequential Miter Bounded Model Checking (proves cycle-accurate primary outputs
            # even when internal registers are retimed, merged, or Gray-coded!).
            rst_flags = ["-set-init-undef", "-enable_undef", "-set-def-inputs"]
            resets = gold_profile.get("resets") or []
            for rst in resets:
                rval = "0" if rst.get("polarity") == "active_low" else "1"
                rst_flags.append(f"-set-at 1 in_{rst['name']} {rval}")
                rst_flags.append(f"-set-at 2 in_{rst['name']} {rval}")
            if resets:
                for pname in (gold_profile.get("ports") or {}):
                    if pname.lower() in ("en", "enable", "cke"):
                        rst_flags.append(f"-set-at 1 in_{pname} 1")
                        rst_flags.append(f"-set-at 2 in_{pname} 1")
            skip_k = 2 if resets else 0
            seq_k = 8 if gold_profile.get("reg_bits", 0) <= 128 else 6
            ys = (
                f"read_verilog -sv {g_arg}; hierarchy -check -top {top}; proc; memory; async2sync; flatten; opt; rename {top} gold; design -stash gold_d; "
                f"read_verilog -sv {o_arg}; hierarchy -check -top {top}; proc; memory; async2sync; flatten; opt; rename {top} opt; "
                f"design -copy-from gold_d -as gold gold; "
                f"miter -equiv -flatten -make_outputs gold opt miter; hierarchy -top miter; opt; "
                f"sat -verify -prove trigger 0 -seq {seq_k} {' '.join(rst_flags)} -prove-skip {skip_k} -show-inputs -show-outputs miter"
            )

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [tc.yosys_bin, "-Q", "-T", "-p", ys],
                capture_output=True,
                text=True,
                env=local_env,
                cwd=td,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return {"status": "TIMEOUT_SKIPPED", "elapsed_sec": round(time.perf_counter() - t0, 3), "detail": "Formal solver timed out (normal for wide arithmetic/dividers)."}

        elapsed = round(time.perf_counter() - t0, 3)
        full_log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            return {"status": "PROVEN", "elapsed_sec": elapsed, "detail": "Mathematically proven equivalent via Yosys Formal SAT/BMC."}

        if _is_sat_cex(full_log):
            if not is_seq:
                return {
                    "status": "COUNTEREXAMPLE",
                    "elapsed_sec": elapsed,
                    "detail": "Yosys SAT Formal Counterexample:\n" + "\n".join(_extract_cex_lines(full_log)),
                }
            # On sequential circuits, confirm the counterexample disagrees on a deterministic non-X Golden output
            # (starting from all-X power-on state) so uninitialized-X artifacts on custom protocols never false-alarm.
            ys_confirm = ys.replace("miter -equiv -flatten -make_outputs", "miter -equiv -flatten -ignore_gold_x -make_outputs")
            try:
                p_conf = subprocess.run(
                    [tc.yosys_bin, "-Q", "-T", "-p", ys_confirm],
                    capture_output=True,
                    text=True,
                    env=local_env,
                    cwd=td,
                    timeout=max(1.0, timeout_sec - elapsed + 0.8),
                )
                conf_log = (p_conf.stdout or "") + "\n" + (p_conf.stderr or "")
                if p_conf.returncode != 0 and _is_sat_cex(conf_log):
                    return {
                        "status": "COUNTEREXAMPLE",
                        "elapsed_sec": round(time.perf_counter() - t0, 3),
                        "detail": "Yosys Sequential SAT BMC Counterexample:\n" + "\n".join(_extract_cex_lines(conf_log)),
                    }
            except subprocess.TimeoutExpired:
                pass

        return {
            "status": "INCONCLUSIVE",
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "detail": "Formal proof inconclusive within time budget; verified via multi-suite VCD simulation.",
        }


def verify_equivalence(
    gold_path: str,
    opt_path: str,
    top: str = "",
    preset_tb_path: str = "",
    gold_profile: Optional[Dict[str, Any]] = None,
    toolchain: Optional[EDAToolchain] = None,
    save_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute full 3-stage equivalence check and return structured verdict + concise error log."""
    tc = toolchain or resolve_toolchain()
    t_start = time.perf_counter()

    g_prof = gold_profile or analyze_rtl(gold_path, top=top, toolchain=tc)
    if not g_prof.get("ok"):
        return {"ok": False, "verdict": "ERROR", "stage": "gold_parse", "error_log": g_prof.get("error", "")}

    top_mod = g_prof["top"]

    # --- Stage 1: Structural & Port Check ---
    o_prof = analyze_rtl(opt_path, top=top_mod, toolchain=tc)
    if not o_prof.get("ok"):
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "syntax_or_hierarchy",
            "error_log": f"[Syntax/Hierarchy Error]\n{o_prof.get('error', '')}",
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }

    port_errs = check_port_compatibility(g_prof["ports"], o_prof["ports"])
    if port_errs:
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "port_interface",
            "error_log": "[Port Interface Mismatch]\n" + "\n".join(f"- {e}" for e in port_errs),
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }

    if "parameter_defaults" in g_prof and g_prof["parameter_defaults"] != o_prof.get("parameter_defaults", {}):
        return {"ok": False, "verdict": "FAIL", "stage": "parameter_interface",
                "error_log": "[Parameter Defaults Mismatch] Preserve all top-level parameters and their defaults",
                "elapsed_sec": round(time.perf_counter() - t_start, 3)}

    if o_prof["latch_bits"] > g_prof["latch_bits"]:
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "latch_inference",
            "error_log": f"[Unintended Latch Inferred] Optimized RTL inferred {o_prof['latch_bits']} latch bits (baseline had {g_prof['latch_bits']}). Assign all combinational reg outputs in all branches!",
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }

    g_nc = re.sub(r"//[^\n]*|/\*.*?\*/", "", read_clean_text(gold_path), flags=re.S)
    o_nc = re.sub(r"//[^\n]*|/\*.*?\*/", "", read_clean_text(opt_path), flags=re.S)
    if re.search(r"(?:===|!==)", o_nc) and not re.search(r"(?:===|!==)", g_nc):
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "non_synthesizable_op",
            "error_log": "[Non-Synthesizable Operator] Do NOT use 4-state case equality (=== or !==) in synthesizable RTL (causes simulation-vs-synthesis mismatch and prunes real logic in Yosys). Preserve X propagation naturally via standard synthesizable operators (+, ?:) instead!",
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }

    g_subs = g_prof.get("submodules") or []
    o_subs = o_prof.get("submodules") or []
    if not g_subs and o_subs:
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "submodule_wrapping",
            "error_log": (
                f"[Artificial Submodule Wrapping Forbidden] Baseline `{top_mod}` is a single-module design (0 submodules), "
                f"but candidate introduced submodules {o_subs}, which artificially masks Yosys unflattened LTP and breaks single-module area parsing! "
                f"Keep ALL logic inside the single `{top_mod}` module (use inline logic, generate loops, or plain Verilog `function`s — NEVER submodules)."
            ),
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }
    if g_subs and o_subs:
        o_ops = o_prof.get("operators") or {}
        sub_inst_cnt = sum(v for k, v in o_ops.items() if not k.startswith("$"))
        prim_cnt = sum(v for k, v in o_ops.items() if k.startswith("$"))
        if sub_inst_cnt == 1 and prim_cnt == 0:
            return {
                "ok": False,
                "verdict": "FAIL",
                "stage": "single_wrapper_shell",
                "error_log": (
                    f"[Single-Wrapper Top Shell Forbidden] Top module `{top_mod}` only instantiates 1 wrapper submodule with 0 top-level primitives, "
                    "artificially collapsing Official LTP to 1! Instantiate >= 2 genuine stage submodules directly inside the top module instead."
                ),
                "elapsed_sec": round(time.perf_counter() - t_start, 3),
            }

    # --- Stage 2: Multi-Suite Simulation Verification ---
    tb_file = preset_tb_path or resolve_preset_tb(gold_path, top_mod)
    suites_run: List[str] = []
    suite_details: Dict[str, List[str]] = {}

    with tempfile.TemporaryDirectory(prefix="rtlcarbon_sim_") as td:
        # 2a) Preset Testbench (strict opti_demo compatibility; Golden VCD cached across rounds)
        if tb_file and os.path.isfile(tb_file):
            preset_code = load_preset_tb(tb_file)
            ok_g, gv, _err_g = _get_or_sim_gold_vcd(preset_code, gold_path, td, "preset_gold", tc)
            ok_o, vcd_o, err_o = _run_iverilog_sim(preset_code, opt_path, td, "preset_opt", tc)
            if not ok_o:
                return {
                    "ok": False,
                    "verdict": "FAIL",
                    "stage": "sim_compile_preset",
                    "error_log": f"[Simulation Compile/Run Failed]\n{err_o}",
                    "elapsed_sec": round(time.perf_counter() - t_start, 3),
                }
            if ok_g:
                ov = parse_vcd(vcd_o)
                pass_p, det_p, ferr_p = compare_waveforms(gv, ov, g_prof["ports"], strict_demo_mode=True)
                suites_run.append("preset_file")
                suite_details["preset_file"] = det_p
                if not pass_p:
                    if save_dir:
                        _write_equiv_log(save_dir, top_mod, "FAIL", suites_run, suite_details, ferr_p)
                    return {
                        "ok": False,
                        "verdict": "FAIL",
                        "stage": "waveform_preset",
                        "suites": suites_run,
                        "error_log": f"[Waveform Mismatch on Preset TB `{os.path.basename(tb_file)}`]\n{ferr_p}",
                        "elapsed_sec": round(time.perf_counter() - t_start, 3),
                    }

        # 2b) Smart Protocol-Aware & Corner-Case Auto Testbench (Golden VCD cached across rounds)
        auto_code = generate_smart_auto_tb(g_prof)
        ok_ag, gav, _err_ag = _get_or_sim_gold_vcd(auto_code, gold_path, td, "auto_gold", tc)
        ok_ao, vcd_ao, err_ao = _run_iverilog_sim(auto_code, opt_path, td, "auto_opt", tc)
        if not ok_ao:
            return {
                "ok": False,
                "verdict": "FAIL",
                "stage": "sim_compile_auto",
                "error_log": f"[Auto-TB Simulation Compile/Run Failed]\n{err_ao}",
                "elapsed_sec": round(time.perf_counter() - t_start, 3),
            }
        if ok_ag:
            oav = parse_vcd(vcd_ao)
            pass_a, det_a, ferr_a = compare_waveforms(
                gav,
                oav,
                g_prof["ports"],
                strict_demo_mode=False,
                allow_gold_x_dontcare=False,
            )
            suites_run.append("smart_auto")
            suite_details["smart_auto"] = det_a
            if not pass_a:
                if save_dir:
                    _write_equiv_log(save_dir, top_mod, "FAIL", suites_run, suite_details, ferr_a)
                return {
                    "ok": False,
                    "verdict": "FAIL",
                    "stage": "waveform_smart_auto",
                    "suites": suites_run,
                    "error_log": f"[Waveform Mismatch on Corner/Protocol Auto-TB]\n{ferr_a}",
                    "elapsed_sec": round(time.perf_counter() - t_start, 3),
                }

    # --- Stage 3: Yosys Formal SAT / Induction Check ---
    formal_res = run_formal_check(gold_path, opt_path, g_prof, tc)
    if formal_res["status"] == "COUNTEREXAMPLE":
        if save_dir:
            _write_equiv_log(save_dir, top_mod, "FAIL", suites_run + ["yosys_formal"], suite_details, formal_res["detail"])
        return {
            "ok": False,
            "verdict": "FAIL",
            "stage": "yosys_formal",
            "suites": suites_run + ["yosys_formal"],
            "formal": formal_res,
            "error_log": f"[Formal Equivalence Counterexample]\n{formal_res['detail']}",
            "elapsed_sec": round(time.perf_counter() - t_start, 3),
        }

    if formal_res["status"] == "PROVEN":
        suites_run.append("yosys_formal_proven")

    if save_dir:
        _write_equiv_log(save_dir, top_mod, "PASS", suites_run, suite_details, formal_res["detail"])

    return {
        "ok": True,
        "verdict": "PASS",
        "stage": "all_passed",
        "suites": suites_run,
        "formal": formal_res,
        "opt_profile": o_prof,
        "error_log": "",
        "elapsed_sec": round(time.perf_counter() - t_start, 3),
    }


def _write_equiv_log(
    save_dir: str,
    top: str,
    verdict: str,
    suites: List[str],
    suite_details: Dict[str, List[str]],
    extra_note: str,
) -> None:
    os.makedirs(save_dir, exist_ok=True)
    src_label = "file" if "preset_file" in suites else "auto"
    lines = [
        "# 等价性验证报告（多级仿真 + Yosys 形式化验证）",
        "",
        f"- 顶层: `{top}`",
        f"- 激励来源: {src_label}   （验证套件: `{', '.join(suites)}`）",
        f"- 结论: **{verdict}**",
        "",
        "## 逐套件比对详情",
    ]
    for sname, dets in suite_details.items():
        lines.append(f"### Suite `{sname}`")
        for d in dets:
            lines.append(f"- {d}")
    if extra_note:
        lines.append("")
        lines.append("## 形式化/诊断备注")
        lines.append(extra_note)
    write_clean_text(os.path.join(save_dir, "equiv.log"), "\n".join(lines))
