#!/usr/bin/env python3
"""Deterministic Yosys Structural Profiler & Dual-Metric Nangate45 PPA Evaluator.

Implements PDF Page 3 Tips 1 & 2:
- Preprocesses verbose Yosys/ABC logs into ultra-compact (~15-line) structured metrics.
- Executes deterministic RTLIL operator profiling, port/reset/clock analysis, and synthesis locally.
"""

import json
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from .env import EDAToolchain, read_clean_text, resolve_toolchain, to_eda_path, write_clean_text

SEQ_CELL_PREFIXES = ("$dff", "$adff", "$sdff", "$dffe", "$adffe", "$sdffe", "$dffsr", "$dffsre", "$_DFF")
LATCH_CELL_PREFIXES = ("$dlatch", "$_DLATCH")
_LIB_POWER_CACHE: Dict[str, Dict[str, Tuple[float, float]]] = {}


def load_liberty_power_table(lib_file: str) -> Dict[str, Tuple[float, float]]:
    """Parse & cache `{cell_name: (cell_leakage_power_nw, input_pin_capacitance_ff)}` from Liberty `.lib`."""
    if not lib_file or not os.path.isfile(lib_file):
        return {}
    abs_lib = os.path.abspath(lib_file)
    cached = _LIB_POWER_CACHE.get(abs_lib)
    if cached is not None:
        return cached
    try:
        lib_txt = read_clean_text(abs_lib)
    except OSError:
        return {}
    table: Dict[str, Tuple[float, float]] = {}
    for chunk in re.split(r"\bcell\s*\(", lib_txt)[1:]:
        cname = chunk.split(")", 1)[0].strip().strip('"')
        ml = re.search(r"\bcell_leakage_power\s*:\s*([0-9.eE+-]+)\s*;", chunk)
        leak = float(ml.group(1)) if ml else 0.0
        in_cap = 0.0
        for pchunk in re.split(r"\bpin\s*\(", chunk)[1:]:
            body = pchunk.split("{", 1)[1] if "{" in pchunk else ""
            top_attr = re.split(r"\b(?:timing|internal_power|ff|latch)\s*\(", body, maxsplit=1)[0]
            if re.search(r"\bdirection\s*:\s*\"?(?:input|inout)\"?\s*;", top_attr):
                mc = re.search(r"\bcapacitance\s*:\s*([0-9.eE+-]+)\s*;", top_attr)
                if mc:
                    in_cap += float(mc.group(1))
        table[cname] = (leak, round(in_cap, 6))
    _LIB_POWER_CACHE[abs_lib] = table
    return table


def autodetect_top_module(rtl_text: str) -> str:
    """Detect top module name (matches opti_demo convention: first module, refined if instantiated)."""
    clean = re.sub(r"//.*?$|/\*.*?\*/", "", rtl_text, flags=re.M | re.S)
    mods = re.findall(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)\b", clean)
    if not mods:
        return ""
    if len(mods) == 1:
        return mods[0]
    # Check which modules are instantiated inside other modules
    instantiated = set()
    for m in mods:
        if len(re.findall(r"\b" + re.escape(m) + r"\s*(?:#\s*\(.*?\)\s*)?[A-Za-z_][A-Za-z0-9_]*\s*\(", clean, flags=re.S)) > 0:
            instantiated.add(m)
    roots = [m for m in mods if m not in instantiated]
    return roots[0] if roots else mods[0]


def _detect_reset_polarity(rtl_text: str, port_name: str) -> str:
    """Inspect RTL text + port naming to determine active_low vs active_high reset."""
    low_name = port_name.lower()
    clean = re.sub(r"//.*?$|/\*.*?\*/", "", rtl_text, flags=re.M | re.S)
    esc = re.escape(port_name)
    if re.search(rf"\bnegedge\s+{esc}\b", clean):
        return "active_low"
    if re.search(rf"\bposedge\s+{esc}\b", clean):
        return "active_high"
    if re.search(rf"\bif\s*\(\s*[!~]\s*{esc}\b", clean) or re.search(rf"\bif\s*\(\s*{esc}\s*==\s*1'?b?0\b", clean):
        return "active_low"
    if re.search(rf"\bif\s*\(\s*{esc}\s*(?:==\s*1'?b?1)?\s*\)", clean):
        return "active_high"
    if low_name.endswith(("n", "_n", "b", "_b", "_low")) or "rstn" in low_name or "resetn" in low_name:
        return "active_low"
    return "active_high"


def analyze_rtl(
    rtl_path: str,
    top: str = "",
    toolchain: Optional[EDAToolchain] = None,
) -> Dict[str, Any]:
    """Run fast Yosys RTLIL analysis to extract ports, clock/reset protocol, and operator counts."""
    tc = toolchain or resolve_toolchain()
    src = read_clean_text(rtl_path)
    top_mod = top or autodetect_top_module(src)
    if not top_mod:
        return {"ok": False, "error": "No Verilog `module` declaration found."}

    with tempfile.TemporaryDirectory(prefix="rtlcarbon_ana_") as td:
        local_env = dict(tc.env_vars)
        local_env["TEMP"] = local_env["TMP"] = local_env["TMPDIR"] = td
        staged_v = os.path.join(td, "design.v")
        write_clean_text(staged_v, src)
        json_out = os.path.join(td, "rtlil.json")
        v_arg = to_eda_path(staged_v)
        j_arg = to_eda_path(json_out)

        ys = (
            f"read_verilog -sv {v_arg}; "
            f"hierarchy -check -top {top_mod}; "
            f"proc; opt_expr; opt_clean; check; stat; "
            f"write_json {j_arg}"
        )
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [tc.yosys_bin, "-p", ys],
                capture_output=True,
                text=True,
                env=local_env,
                cwd=td,
                timeout=30.0,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "top": top_mod,
                "error": "Yosys RTLIL analysis timed out after 30.0s.",
                "elapsed_sec": round(time.perf_counter() - t0, 3),
            }
        elapsed = time.perf_counter() - t0
        full_log = (proc.stdout or "") + "\n" + (proc.stderr or "")

        if proc.returncode != 0 or not os.path.isfile(json_out):
            err_lines = [
                ln.strip()
                for ln in full_log.splitlines()
                if ("ERROR:" in ln or "syntax error" in ln.lower())
            ]
            short_err = "\n".join(err_lines[-6:]) if err_lines else full_log[-500:]
            return {
                "ok": False,
                "top": top_mod,
                "error": short_err,
                "elapsed_sec": round(elapsed, 3),
            }

        data = json.loads(read_clean_text(json_out))

    modules = data.get("modules", {})
    mod_data = modules.get(top_mod, {})
    if not mod_data:
        return {"ok": False, "top": top_mod, "error": f"Top module `{top_mod}` missing in Yosys JSON."}

    ports: Dict[str, Dict[str, Any]] = {}
    for pname, pinfo in mod_data.get("ports", {}).items():
        ports[pname] = {
            "direction": pinfo["direction"],
            "width": len(pinfo.get("bits", [])),
        }

    # Aggregate operator & sequential element counts across all modules in design
    op_counts: Dict[str, int] = {}
    reg_bits = 0
    latch_bits = 0
    submodules: List[str] = []
    for mname, mbody in modules.items():
        if mname != top_mod:
            submodules.append(mname)
        for _cname, cinfo in mbody.get("cells", {}).items():
            ctype = cinfo.get("type", "")
            op_counts[ctype] = op_counts.get(ctype, 0) + 1
            params = cinfo.get("parameters", {})
            w_str = params.get("WIDTH", "")
            width = int(w_str, 2) if (isinstance(w_str, str) and w_str and set(w_str) <= {"0", "1"}) else 1
            if ctype.startswith(SEQ_CELL_PREFIXES):
                reg_bits += width
            elif ctype.startswith(LATCH_CELL_PREFIXES):
                latch_bits += width

    # Identify clocks, resets, and handshake signals
    clocks: List[str] = []
    resets: List[Dict[str, str]] = []
    handshakes: List[str] = []
    for pname, pmeta in ports.items():
        if pmeta["direction"] != "input":
            continue
        low = pname.lower()
        if low in ("clk", "clock", "clk_i", "i_clk", "aclk") or (pmeta["width"] == 1 and "clk" in low):
            clocks.append(pname)
        elif pmeta["width"] == 1 and (low.startswith(("rst", "reset", "arst", "srst")) or low.endswith(("_rst", "_rst_n", "rstn", "resetn"))):
            resets.append({"name": pname, "polarity": _detect_polarity_safe(src, pname)})
        elif pmeta["width"] == 1 and any(tok in low for tok in ("valid", "ready", "en", "start", "go", "rw", "push", "pop", "wr", "rd")):
            handshakes.append(pname)

    is_seq = bool(clocks) or reg_bits > 0
    has_x_assign = bool(re.search(r"\b\d*'[bhod][xX]\b", re.sub(r"//.*?$|/\*.*?\*/", "", src, flags=re.M | re.S)))
    struct_info = _analyze_rtlil_structure(mod_data, top_mod, modules)
    warnings = [
        ln.strip()
        for ln in full_log.splitlines()
        if ln.strip().startswith("Warning:") and "SCL conversion" not in ln
    ][:5]

    return {
        "ok": True,
        "top": top_mod,
        "submodules": sorted(submodules),
        "line_count": len([ln for ln in src.splitlines() if ln.strip()]),
        "circuit_type": "sequential" if is_seq else "combinational",
        "ports": ports,
        "parameter_defaults": mod_data.get("parameter_default_values", {}),
        "clocks": clocks,
        "resets": resets,
        "handshakes": handshakes,
        "reg_bits": reg_bits,
        "latch_bits": latch_bits,
        "has_x_assign": has_x_assign,
        "operators": dict(sorted(op_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "dead_reg_bits": struct_info["dead_reg_bits"],
        "dead_regs": struct_info["dead_regs"],
        "pipe_chain_bits": struct_info["pipe_chain_bits"],
        "serial_carry_in_adds": struct_info["serial_carry_in_adds"],
        "wide_add_count": struct_info["wide_add_count"],
        "wide_sub_count": struct_info["wide_sub_count"],
        "wide_inc_1bit": struct_info["wide_inc_1bit"],
        "compare_sub_pairs": struct_info["compare_sub_pairs"],
        "const_submod_insts": struct_info["const_submod_insts"],
        "signed_arith": struct_info["signed_arith"],
        "net_widths": struct_info["net_widths"],
        "warnings": warnings,
        "elapsed_sec": round(elapsed, 3),
    }


def _bit_eff_width(bits: List[Any]) -> int:
    last = 0
    for i, b in enumerate(bits):
        if isinstance(b, int) or b == "1":
            last = i + 1
    return last


def _param_int(val: Any) -> int:
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val and set(val) <= {"0", "1"}:
        return int(val, 2)
    return 0


def _analyze_rtlil_structure(
    mod_data: Dict[str, Any],
    top_mod: str,
    modules: Dict[str, Any],
) -> Dict[str, Any]:
    """Deterministic RTLIL structural diagnostics (0 API tokens, general for any circuit)."""
    cells = mod_data.get("cells", {})
    submod_set = {m for m in modules.keys() if m != top_mod}

    # 1. Bit-precise backward Cone-of-Influence (COI) from module outputs
    bit_driver_detail: Dict[int, List[Tuple[str, str, int]]] = {}
    for cname, cinfo in cells.items():
        pdirs = cinfo.get("port_directions", {})
        for pname, bits in cinfo.get("connections", {}).items():
            if pdirs.get(pname) == "output":
                for idx, b in enumerate(bits):
                    if isinstance(b, int):
                        bit_driver_detail.setdefault(b, []).append((cname, pname, idx))

    live_bits: set = set()
    queue: List[int] = []
    for _pname, pinfo in mod_data.get("ports", {}).items():
        if pinfo.get("direction") in ("output", "inout"):
            for b in pinfo.get("bits", []):
                if isinstance(b, int) and b not in live_bits:
                    live_bits.add(b)
                    queue.append(b)

    bitwise_seq = ("$dff", "$adff", "$sdff", "$dffe", "$adffe", "$sdffe", "$dffsr", "$dffsre")
    visited_cell_all: set = set()
    while queue:
        b = queue.pop()
        for cname, pname, idx in bit_driver_detail.get(b, ()):
            cinfo = cells[cname]
            ctype = cinfo.get("type", "")
            conns = cinfo.get("connections", {})
            pdirs = cinfo.get("port_directions", {})
            if ctype in bitwise_seq and pname == "Q":
                for in_p, in_bits in conns.items():
                    if pdirs.get(in_p) == "output":
                        continue
                    if in_p == "D":
                        if idx < len(in_bits) and isinstance(in_bits[idx], int) and in_bits[idx] not in live_bits:
                            live_bits.add(in_bits[idx])
                            queue.append(in_bits[idx])
                    else:
                        for ib in in_bits:
                            if isinstance(ib, int) and ib not in live_bits:
                                live_bits.add(ib)
                                queue.append(ib)
            elif ctype == "$mux" and pname == "Y":
                for in_p in ("A", "B"):
                    in_bits = conns.get(in_p, [])
                    if idx < len(in_bits) and isinstance(in_bits[idx], int) and in_bits[idx] not in live_bits:
                        live_bits.add(in_bits[idx])
                        queue.append(in_bits[idx])
                for ib in conns.get("S", []):
                    if isinstance(ib, int) and ib not in live_bits:
                        live_bits.add(ib)
                        queue.append(ib)
            elif ctype == "$pmux" and pname == "Y":
                a_bits = conns.get("A", [])
                if idx < len(a_bits) and isinstance(a_bits[idx], int) and a_bits[idx] not in live_bits:
                    live_bits.add(a_bits[idx])
                    queue.append(a_bits[idx])
                w = max(len(conns.get("Y", [])), 1)
                b_bits = conns.get("B", [])
                for k in range(idx, len(b_bits), w):
                    if isinstance(b_bits[k], int) and b_bits[k] not in live_bits:
                        live_bits.add(b_bits[k])
                        queue.append(b_bits[k])
                for ib in conns.get("S", []):
                    if isinstance(ib, int) and ib not in live_bits:
                        live_bits.add(ib)
                        queue.append(ib)
            else:
                if cname in visited_cell_all:
                    continue
                visited_cell_all.add(cname)
                for in_p, in_bits in conns.items():
                    if pdirs.get(in_p) != "output":
                        for ib in in_bits:
                            if isinstance(ib, int) and ib not in live_bits:
                                live_bits.add(ib)
                                queue.append(ib)

    # Public net widths & bit->name map
    bit_names: Dict[int, str] = {}
    net_widths: Dict[str, int] = {}
    for nname, ninfo in mod_data.get("netnames", {}).items():
        if ninfo.get("hide_name"):
            continue
        bits = ninfo.get("bits", [])
        net_widths[nname] = len(bits)
        for b in bits:
            if isinstance(b, int):
                bit_names.setdefault(b, nname)
    for pname, pinfo in mod_data.get("ports", {}).items():
        net_widths[pname] = len(pinfo.get("bits", []))

    # Dead register bits & direct FF->FF pipeline chain bits
    dead_by_reg: Dict[str, int] = {}
    reg_q_bits: set = set()
    for cname, cinfo in cells.items():
        if not cinfo.get("type", "").startswith(SEQ_CELL_PREFIXES):
            continue
        for b in cinfo.get("connections", {}).get("Q", []):
            if isinstance(b, int):
                reg_q_bits.add(b)
                if b not in live_bits:
                    rname = bit_names.get(b, cname)
                    dead_by_reg[rname] = dead_by_reg.get(rname, 0) + 1

    pipe_chain_bits = 0
    for cname, cinfo in cells.items():
        if not cinfo.get("type", "").startswith(SEQ_CELL_PREFIXES):
            continue
        own_q = {b for b in cinfo.get("connections", {}).get("Q", []) if isinstance(b, int)}
        for b in cinfo.get("connections", {}).get("D", []):
            if isinstance(b, int) and b in reg_q_bits and b not in own_q and b in live_bits:
                pipe_chain_bits += 1

    # 2. Arithmetic & hierarchy diagnostics
    serial_carry_in_adds = 0
    wide_add_count = 0
    wide_sub_count = 0
    wide_inc_1bit = False
    wide_cmp_count = 0
    const_submod_insts = 0
    signed_arith = False
    cmp_types = {"$lt", "$gt", "$le", "$ge"}

    for cname, cinfo in cells.items():
        ctype = cinfo.get("type", "")
        conns = cinfo.get("connections", {})
        params = cinfo.get("parameters", {})
        if ctype in ("$add", "$sub"):
            if _param_int(params.get("A_SIGNED")) or _param_int(params.get("B_SIGNED")):
                signed_arith = True
            a_bits = conns.get("A", [])
            b_bits = conns.get("B", [])
            wa, wb = _bit_eff_width(a_bits), _bit_eff_width(b_bits)
            if max(wa, wb) >= 6:
                if ctype == "$add":
                    wide_add_count += 1
                    if max(wa, wb) >= 12 and min(wa, wb) == 1:
                        wide_inc_1bit = True
                else:
                    wide_sub_count += 1
            # Serial carry-in: one operand driven by another $add/$sub while other is narrow (<=2b)
            for main_b, other_w in ((a_bits, wb), (b_bits, wa)):
                if other_w <= 2 and any(
                    isinstance(x, int) and any(cells[dc]["type"] in ("$add", "$sub") for dc, _, _ in bit_driver_detail.get(x, ()))
                    for x in main_b
                ):
                    serial_carry_in_adds += 1
                    break
        elif ctype in cmp_types:
            wa = _bit_eff_width(conns.get("A", []))
            wb = _bit_eff_width(conns.get("B", []))
            if max(wa, wb) >= 6:
                wide_cmp_count += 1
        elif ctype in submod_set:
            pdirs = cinfo.get("port_directions", {})
            has_const_in = any(
                any(b in ("0", "1") for b in bits)
                for pname, bits in conns.items()
                if pdirs.get(pname) != "output"
            )
            if has_const_in:
                const_submod_insts += 1

    top_dead = dict(sorted(dead_by_reg.items(), key=lambda kv: (-kv[1], kv[0]))[:6])
    return {
        "dead_reg_bits": sum(dead_by_reg.values()),
        "dead_regs": top_dead,
        "pipe_chain_bits": pipe_chain_bits,
        "serial_carry_in_adds": serial_carry_in_adds,
        "wide_add_count": wide_add_count,
        "wide_sub_count": wide_sub_count,
        "wide_inc_1bit": wide_inc_1bit,
        "compare_sub_pairs": bool(wide_sub_count >= 1 and wide_cmp_count >= 1),
        "const_submod_insts": const_submod_insts,
        "signed_arith": signed_arith,
        "net_widths": net_widths,
    }


def _detect_polarity_safe(src: str, pname: str) -> str:
    return _detect_reset_polarity(src, pname)


def _parse_stat_and_ltp(
    log_text: str,
    top: str,
    lib_power: Optional[Dict[str, Tuple[float, float]]] = None,
) -> Dict[str, Any]:
    """Extract concise area, power proxies, cell breakdown, and critical path endpoints from Yosys stat+ltp log."""
    # Area extraction: top module area (hierarchical) or single module area
    top_area_matches = re.findall(r"Chip area for top module '[^']*':\s*([0-9.]+)", log_text)
    mod_area_matches = re.findall(r"Chip area for module '[^']*':\s*([0-9.]+)", log_text)
    demo_raw_area = float(mod_area_matches[-1]) if mod_area_matches else None
    if top_area_matches:
        area_um2 = float(top_area_matches[-1])
    elif mod_area_matches:
        area_um2 = float(mod_area_matches[-1])
    elif "Printing statistics." in log_text:
        # Pure wire/unmapped-DFF design with 0 mapped Liberty cells
        area_um2 = 0.0
    else:
        area_um2 = None

    seq_matches = re.findall(r"of which used for sequential elements:\s*([0-9.]+)", log_text)
    seq_area_um2 = float(seq_matches[-1]) if seq_matches else 0.0

    # LTP depth for top module specifically, fallback to last length=...
    top_ltp_pat = re.compile(
        rf"Longest topological path in {re.escape(top)} \(length=([0-9]+)\):(.*?)(?:\n\n|\nLongest|\nWarnings:|\Z)",
        re.S,
    )
    m_ltp = top_ltp_pat.search(log_text)
    crit_start, crit_end = "", ""
    if m_ltp:
        ltp_depth = int(m_ltp.group(1))
        body_lines = [ln.strip() for ln in m_ltp.group(2).strip().splitlines() if ln.strip()]
        if body_lines:
            crit_start = re.sub(r"^\d+:\s*", "", body_lines[0]).split(" (via")[0]
            crit_end = re.sub(r"^\d+:\s*", "", body_lines[-1]).split(" (via")[0]
    else:
        all_lens = re.findall(r"\(length=([0-9]+)\)", log_text)
        ltp_depth = int(all_lens[-1]) if all_lens else 0

    # Extract standard cell breakdown from the last stat block
    stat_blocks = log_text.split("Printing statistics.")
    last_stat = stat_blocks[-1] if stat_blocks else log_text
    cell_rows: List[Tuple[str, int, float]] = []
    unmapped_cells = 0
    in_cells = False
    for ln in last_stat.splitlines():
        if re.search(r"(?:\bcells\s*$|Number of cells\s*:)", ln.strip()):
            in_cells = True
            continue
        if in_cells:
            if "Chip area" in ln or "submodules" in ln or ln.startswith("==="):
                in_cells = False
                continue
            m = re.match(r"^\s*([0-9]+)\s+([0-9.]+|-)\s+([A-Za-z0-9_$_]+)\s*$", ln)
            if m:
                cnt = int(m.group(1))
                raw_a = m.group(2)
                cname = m.group(3)
                c_area = float(raw_a) if raw_a != "-" else 0.0
                if raw_a == "-" and not cname.startswith("$scopeinfo"):
                    unmapped_cells += cnt
                cell_rows.append((cname, cnt, c_area))

    cell_rows.sort(key=lambda x: (-x[2], -x[1], x[0]))
    total_cells = sum(c[1] for c in cell_rows)
    top_cells = [
        {"cell": c, "count": n, "area": round(a, 3)}
        for c, n, a in cell_rows[:8]
    ]

    leakage_power_nw: Optional[float] = None
    switching_cap_ff: Optional[float] = None
    if lib_power and area_um2 is not None:
        leak_sum = 0.0
        cap_sum = 0.0
        for cname, cnt, _ca in cell_rows:
            lk, cp = lib_power.get(cname, (0.0, 0.0))
            leak_sum += cnt * lk
            cap_sum += cnt * cp
        leakage_power_nw = round(leak_sum, 3)
        switching_cap_ff = round(cap_sum, 3)

    loop_warnings = len(re.findall(r"Warning: Detected loop", log_text))

    all_ltp_pairs = re.findall(r"Longest topological path in ([^\s(]+) \(length=([0-9]+)\):", log_text)
    sub_ltps = [int(ln_v) for mod_n, ln_v in all_ltp_pairs if mod_n.lstrip("\\") != top]
    max_sub_ltp = max(sub_ltps) if sub_ltps else 0

    delay_matches = re.findall(r"Delay\s*=\s*([0-9.]+)\s*ps", log_text)
    delay_ps = round(max(float(x) for x in delay_matches), 2) if delay_matches else None

    return {
        "area_um2": round(area_um2, 4) if area_um2 is not None else None,
        "demo_raw_area_um2": round(demo_raw_area, 4) if demo_raw_area is not None else None,
        "seq_area_um2": round(seq_area_um2, 4),
        "comb_area_um2": round((area_um2 - seq_area_um2), 4) if area_um2 is not None else None,
        "ltp_depth": ltp_depth,
        "max_sub_ltp": max_sub_ltp,
        "delay_ps": delay_ps,
        "leakage_power_nw": leakage_power_nw,
        "switching_cap_ff": switching_cap_ff,
        "unmapped_cells": unmapped_cells,
        "total_cells": total_cells,
        "top_cells": top_cells,
        "crit_path_endpoints": f"{crit_start} -> {crit_end}" if (crit_start or crit_end) else "0 (pure wire/reg)",
        "loop_warnings": loop_warnings,
    }


def synthesize_ppa(
    rtl_path: str,
    top: str = "",
    toolchain: Optional[EDAToolchain] = None,
    save_log_dir: Optional[str] = None,
    tag: str = "cand",
) -> Dict[str, Any]:
    """Run Official (opti_demo) and Full-ASIC (flatten+dfflibmap+STA) synthesis concurrently."""
    tc = toolchain or resolve_toolchain()
    src = read_clean_text(rtl_path)
    top_mod = top or autodetect_top_module(src)
    lib_arg = tc.yosys_lib_arg()
    lib_power = load_liberty_power_table(tc.lib_file)

    with tempfile.TemporaryDirectory(prefix="rtlcarbon_syn_") as td:
        td_off = os.path.join(td, "off")
        td_asic = os.path.join(td, "asic")
        os.makedirs(td_off, exist_ok=True)
        os.makedirs(td_asic, exist_ok=True)

        v_off = os.path.join(td_off, "design.v")
        v_asic = os.path.join(td_asic, "design.v")
        write_clean_text(v_off, src)
        write_clean_text(v_asic, src)
        v_off_arg = to_eda_path(v_off)
        v_asic_arg = to_eda_path(v_asic)

        t0 = time.perf_counter()
        ys_official = (
            f"read_verilog -sv {v_off_arg}; "
            f"read_liberty -lib {lib_arg}; "
            f"hierarchy -top {top_mod}; "
            f"proc; opt; techmap; opt; "
            f"abc -liberty {lib_arg}; "
            f"stat -liberty {lib_arg}; ltp"
        )
        abc_sta_script = "+strash;&get,-n;&fraig,-x;&put;scorr;dc2;dretime;strash;&get,-n;&dch,-f;&nf;&put;stime"
        ys_asic = (
            f"read_verilog -sv {v_asic_arg}; "
            f"read_liberty -lib {lib_arg}; "
            f"synth -top {top_mod}; "
            f"flatten; opt; "
            f"ltp -noff; "
            f"dfflibmap -liberty {lib_arg}; "
            f"abc -liberty {lib_arg} -script \"{abc_sta_script}\"; opt_clean; "
            f"stat -liberty {lib_arg}"
        )

        def _run_yosys(script: str, sub_td: str) -> Tuple[int, str]:
            local_env = dict(tc.env_vars)
            local_env["TEMP"] = local_env["TMP"] = local_env["TMPDIR"] = sub_td
            try:
                p = subprocess.run(
                    [tc.yosys_bin, "-p", script],
                    capture_output=True,
                    text=True,
                    env=local_env,
                    cwd=sub_td,
                    timeout=90.0,
                )
                return p.returncode, (p.stdout or "") + "\n" + (p.stderr or "")
            except subprocess.TimeoutExpired:
                return 124, "ERROR: Yosys synthesis timed out after 90.0s."

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_off = pool.submit(_run_yosys, ys_official, td_off)
            f_asic = pool.submit(_run_yosys, ys_asic, td_asic)
            rc_off, off_log = f_off.result()
            rc_asic, asic_log = f_asic.result()

        if save_log_dir:
            os.makedirs(save_log_dir, exist_ok=True)
            write_clean_text(os.path.join(save_log_dir, f"score_{tag}.log"), off_log)

        if rc_off != 0:
            err_lines = [ln.strip() for ln in off_log.splitlines() if "ERROR:" in ln]
            return {
                "ok": False,
                "top": top_mod,
                "error": "\n".join(err_lines[-6:]) if err_lines else off_log[-500:],
                "elapsed_sec": round(time.perf_counter() - t0, 3),
            }

        official = _parse_stat_and_ltp(off_log, top_mod, lib_power=lib_power)
        if save_log_dir:
            write_clean_text(os.path.join(save_log_dir, f"asic_{tag}.log"), asic_log)

        asic = _parse_stat_and_ltp(asic_log, top_mod, lib_power=lib_power) if rc_asic == 0 else official
        elapsed = time.perf_counter() - t0

    return {
        "ok": True,
        "top": top_mod,
        "official": official,
        "asic_full": asic,
        "elapsed_sec": round(elapsed, 3),
    }


def format_preprocessed_profile(profile: Dict[str, Any], ppa: Dict[str, Any]) -> str:
    """Format an ultra-compact (~15-line) summary for LLM context (PDF Page 3 Tip 1)."""
    off = ppa["official"]
    asic = ppa["asic_full"]
    ports_str = ", ".join(
        f"{n}:{m['direction']}[{m['width']}]" for n, m in profile["ports"].items()
    )
    ops_str = ", ".join(f"{k}:{v}" for k, v in list(profile["operators"].items())[:10]) or "none"
    cells_str = ", ".join(
        f"{c['cell']}x{c['count']}({c['area']}um2)" for c in asic["top_cells"][:6]
    )
    rst_str = ", ".join(f"{r['name']}({r['polarity']})" for r in profile["resets"]) or "none"
    pwr_str = ""
    if asic.get("leakage_power_nw") is not None and asic.get("switching_cap_ff") is not None:
        pwr_str = f" | Leakage = {asic['leakage_power_nw']:.2f} nW | SwCap = {asic['switching_cap_ff']:.2f} fF"

    lines = [
        f"- Top: `{profile['top']}` | Type: {profile['circuit_type']} | Lines: {profile['line_count']} | Submodules: {profile['submodules'] or 'none'}",
        f"- Ports ({len(profile['ports'])}): {ports_str}",
        f"- Clocks: {profile['clocks'] or 'none'} | Resets: {rst_str} | Handshakes: {profile['handshakes'] or 'none'} | Explicit X-assign: {profile['has_x_assign']}",
        f"- RTLIL Operators (pre-map): {ops_str} | Reg bits: {profile['reg_bits']} | Latch bits: {profile['latch_bits']}",
        f"- Official Synthesis (opti_demo): Area = {off['area_um2']:.3f} um2 | LTP Depth = {off['ltp_depth']} | Path: {off['crit_path_endpoints']}",
        f"- Full-ASIC Synthesis (flatten+DFF+STA): Total Area = {asic['area_um2']:.3f} um2 (Comb={asic['comb_area_um2']:.3f}, Seq={asic['seq_area_um2']:.3f}) | Reg2Reg LTP = {asic['ltp_depth']} | Longest Path Delay = {asic.get('delay_ps', 'n/a')} ps{pwr_str}",
        f"- Dominant Nangate45 Cells: {cells_str}",
    ]
    if profile.get("warnings"):
        lines.append(f"- Warnings: {'; '.join(profile['warnings'][:2])}")
    return "\n".join(lines)
