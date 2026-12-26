#!/usr/bin/env python3
"""Closed-Loop Optimization Session State, Candidate Cache, Prompt Builder & Convergence Guard.

Implements the two-loop state machine from PDF Page 1:
  RTL -> Optimize -> Equiv? --No--> Error Log -> Optimize
                       |--Yes--> Yosys Synth & Eval -> Converged? --No--> PPA Report -> Optimize
                                                           |--Yes--> Final RTL + Report

And enforces PDF Page 3 Token Efficiency & Page 4 Scoring Formula:
  S_opt = 0.5 * S_area + 0.3 * S_delay + 0.1 * S_token + 0.1 * S_runtime
"""

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .eda import analyze_rtl, synthesize_ppa
from .env import EDAToolchain, read_clean_text, resolve_toolchain, write_clean_text
from .verify import resolve_preset_tb, verify_equivalence
from .efficiency import compact_prompt, compact_rtl, materialize_candidate


def normalize_rtl_for_hash(rtl_text: str) -> str:
    no_comments = compact_rtl(rtl_text)
    # Preserve string literals and escaped identifiers (which end at whitespace);
    # normalize spacing around Verilog operators/punctuators so formatting-only reverts hit cache.
    token_re = re.compile(
        r'"(?:\\.|[^"\\])*"|\\[^\s]+\s?|<=|>=|==|!=|&&|\|\||[;,()\[\]{}=+\-*&|^~?:<>]|\s+'
    )
    out: List[str] = []
    pos = 0
    for m in token_re.finditer(no_comments):
        if m.start() > pos:
            out.append(no_comments[pos:m.start()])
        tok = m.group(0)
        if tok.isspace():
            if out and not out[-1].endswith(" "):
                out.append(" ")
        elif tok.startswith(('"', '\\')):
            out.append(tok)
        else:
            if out and out[-1] == " ":
                out.pop()
            out.append(tok)
        pos = m.end()
    if pos < len(no_comments):
        out.append(no_comments[pos:])
    collapsed = "".join(out).strip()
    collapsed = re.sub(
        r'("(?:\\.|[^"\\])*"|\\[^\s]+\s?)|(?<=<=|>=|==|!=|&&|\|\|)\s+|(?<=[;,()\[\]{}=+\-*&|^~?:<>])\s+',
        lambda m: m.group(1) if m.group(1) else "",
        collapsed,
    )
    return hashlib.sha256(collapsed.encode("utf-8")).hexdigest()[:16]


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, int(ascii_chars / 3.8 + non_ascii * 0.65))


def extract_verilog_code(response_text: str, expected_top: str = "") -> str:
    blocks = re.findall(r"```(?:verilog|systemverilog|sv|v)?\s*\n(.*?)```", response_text, flags=re.S | re.I)
    if blocks:
        # Prefer block defining expected_top
        if expected_top:
            for b in reversed(blocks):
                if re.search(rf"\bmodule\s+{re.escape(expected_top)}\b", b):
                    return b.strip()
        return blocks[-1].strip()
    return response_text.strip()


def _primary_area(ppa: Optional[Dict[str, Any]]) -> Optional[float]:
    """Return Full-ASIC Total Area (Comb+DFF) when available, else Official Area."""
    if not ppa:
        return None
    asic_a = (ppa.get("asic_full") or {}).get("area_um2")
    if asic_a is not None:
        return asic_a
    return (ppa.get("official") or {}).get("area_um2")


def compute_composite_score(base_ppa: Dict[str, Any], cand_ppa: Dict[str, Any]) -> Tuple[float, Dict[str, float]]:
    """Compute composite optimization gain aligned with PDF Page 4 (5:3 Area:Delay ratio)
    and full-chip Yosys STA evaluation (Comb+DFF Total Area + Longest Path Delay ps + Power tie-breaker)."""
    bo, ba = base_ppa["official"], base_ppa["asic_full"]
    co, ca = cand_ppa["official"], cand_ppa["asic_full"]

    g_area_off = (bo["area_um2"] - co["area_um2"]) / max(bo["area_um2"], 1e-6)
    g_ltp_off = (bo["ltp_depth"] - co["ltp_depth"]) / max(bo["ltp_depth"], 1)
    g_area_asic = (ba["area_um2"] - ca["area_um2"]) / max(ba["area_um2"], 1e-6)
    g_ltp_asic = (ba["ltp_depth"] - ca["ltp_depth"]) / max(ba["ltp_depth"], 1)

    bd = ba.get("delay_ps")
    cd = ca.get("delay_ps")
    has_delay = (bd is not None and cd is not None and bd > 0)
    g_delay_asic = ((bd - cd) / max(bd, 1e-6)) if has_delay else g_ltp_asic

    bl = ba.get("leakage_power_nw")
    cl = ca.get("leakage_power_nw")
    bc = ba.get("switching_cap_ff")
    cc = ca.get("switching_cap_ff")
    has_leak = (bl is not None and cl is not None and bl > 0)
    has_cap = (bc is not None and cc is not None and bc > 0)
    g_leak = ((bl - cl) / max(bl, 1e-6)) if has_leak else 0.0
    g_cap = ((bc - cc) / max(bc, 1e-6)) if has_cap else 0.0

    # Exact 0.5 : 0.3 (0.625 : 0.375) Area:Delay weighting aligned with final Yosys Full-ASIC + STA grading,
    # with a bounded 2% Liberty Power (static leakage + dynamic switching capacitance) tie-breaker when measured.
    is_seq = (ba.get("seq_area_um2") or 0.0) > 1e-6
    asic_score = 0.625 * g_area_asic + 0.375 * g_delay_asic
    if is_seq:
        composite = 0.90 * asic_score + 0.10 * (0.50 * g_ltp_asic + 0.50 * g_ltp_off)
    else:
        off_score = 0.625 * g_area_off + 0.375 * g_ltp_off
        composite = 0.80 * asic_score + 0.20 * off_score
    if has_leak or has_cap:
        pwr_gain = (0.5 * g_leak + 0.5 * g_cap) if (has_leak and has_cap) else (g_leak if has_leak else g_cap)
        composite = 0.98 * composite + 0.02 * pwr_gain
    return round(composite * 100.0, 4), {
        "off_area_pct": round(-g_area_off * 100.0, 2),
        "off_ltp_pct": round(-g_ltp_off * 100.0, 2),
        "asic_area_pct": round(-g_area_asic * 100.0, 2),
        "asic_ltp_pct": round(-g_ltp_asic * 100.0, 2),
        "asic_delay_pct": round(-g_delay_asic * 100.0, 2) if has_delay else 0.0,
        "leakage_power_pct": round(-g_leak * 100.0, 2) if has_leak else 0.0,
        "switching_cap_pct": round(-g_cap * 100.0, 2) if has_cap else 0.0,
    }


def check_candidate_acceptance(
    base_ppa: Dict[str, Any],
    best_score: float,
    cand_ppa: Dict[str, Any],
    equiv_ok: bool,
) -> Tuple[bool, bool, float, str]:
    """Return (meets_constraints, is_new_best, composite_score, verdict_reason)."""
    if not equiv_ok:
        return False, False, -999.0, "Equivalence check failed"

    bo, ba = base_ppa["official"], base_ppa["asic_full"]
    co, ca = cand_ppa["official"], cand_ppa["asic_full"]
    is_seq = (ba.get("seq_area_um2") or 0.0) > 1e-6

    # Reject any candidate that introduces unmapped internal cells (which report 0 Liberty area) or combinational loops
    if ca.get("unmapped_cells", 0) > ba.get("unmapped_cells", 0):
        return False, False, -120.0, f"Introduced unmapped cells in Full-ASIC flow ({ca.get('unmapped_cells')} > {ba.get('unmapped_cells', 0)})"
    if not is_seq and co.get("unmapped_cells", 0) > bo.get("unmapped_cells", 0):
        return False, False, -120.0, f"Introduced unmapped cells in Official flow ({co.get('unmapped_cells')} > {bo.get('unmapped_cells', 0)})"
    if ca.get("loop_warnings", 0) > ba.get("loop_warnings", 0) or co.get("loop_warnings", 0) > bo.get("loop_warnings", 0):
        return False, False, -110.0, "Introduced combinational logic loop (Warning: Detected loop)"

    # Guard real Nangate45 Longest Path Delay (STA ps) on ALL circuits (comb & seq)
    bd, cd = ba.get("delay_ps"), ca.get("delay_ps")
    if bd is not None and cd is not None and bd > 0 and cd > bd + 0.05:
        return False, False, -80.0, f"Longest Path Delay worsened ({cd:.2f} ps > baseline {bd:.2f} ps)"

    # Guard Full-ASIC Total Silicon Area (Comb + DFF) on ALL circuits (comb & seq)
    if ca["area_um2"] > ba["area_um2"] + 1e-4:
        return False, False, -40.0, f"Full-ASIC Total Area increased ({ca['area_um2']:.3f} > baseline {ba['area_um2']:.3f})"

    # On combinational circuits, also enforce mapped Official LTP safety gate
    # (Full-ASIC Total Area & STA Longest Path Delay ps under canonical `synth->flatten->dfflibmap->abc`
    # already guard real silicon area & timing; do NOT let legacy non-`synth` area block genuine Full-ASIC+STA wins).
    if not is_seq:
        if co["ltp_depth"] > bo["ltp_depth"]:
            return False, False, -100.0, f"Official LTP worsened ({co['ltp_depth']} > baseline {bo['ltp_depth']})"
        if (bd is None or cd is None) and ca["ltp_depth"] > ba["ltp_depth"]:
            return False, False, -90.0, f"Full-ASIC LTP worsened ({ca['ltp_depth']} > baseline {ba['ltp_depth']})"
        if (bd is None or cd is None) and co["area_um2"] > bo["area_um2"] + 1e-4:
            return False, False, -50.0, f"Official Area increased ({co['area_um2']:.3f} > baseline {bo['area_um2']:.3f})"

    score, deltas = compute_composite_score(base_ppa, cand_ppa)
    is_new_best = score > (best_score + 0.05)
    delay_str = f", Delay {deltas['asic_delay_pct']:+.1f}%" if (bd is not None and cd is not None and bd > 0) else ""
    reason = (
        f"PASS & IMPROVED (ASIC Area {deltas['asic_area_pct']:+.1f}%{delay_str}, Off Area {deltas['off_area_pct']:+.1f}%, Off LTP {deltas['off_ltp_pct']:+.1f}%, Score={score:.2f})"
        if is_new_best
        else f"Valid candidate (Score={score:.2f} vs Best={best_score:.2f})"
    )
    return True, is_new_best, score, reason


def init_session(
    baseline_path: str,
    outdir: str,
    workdir: str,
    top: str = "",
    preset_tb: str = "",
    toolchain: Optional[EDAToolchain] = None,
) -> Dict[str, Any]:
    """Initialize optimization session: profile & score baseline RTL once and persist compact state."""
    tc = toolchain or resolve_toolchain()
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(workdir, exist_ok=True)

    t0 = time.perf_counter()
    started_wall = time.time()
    abs_base = os.path.abspath(baseline_path)
    base_src = read_clean_text(abs_base)

    profile = analyze_rtl(abs_base, top=top, toolchain=tc)
    if not profile.get("ok"):
        raise RuntimeError(f"Baseline RTL analysis failed: {profile.get('error')}")

    top_mod = profile["top"]
    ppa = synthesize_ppa(abs_base, top=top_mod, toolchain=tc, save_log_dir=workdir, tag="baseline")
    if not ppa.get("ok"):
        raise RuntimeError(f"Baseline synthesis failed: {ppa.get('error')}")

    tb_resolved = preset_tb or resolve_preset_tb(abs_base, top_mod)
    best_v_path = os.path.join(workdir, "best.v")
    write_clean_text(best_v_path, base_src)
    write_clean_text(os.path.join(outdir, "optimized.v"), base_src)

    base_hash = normalize_rtl_for_hash(base_src)
    init_elapsed = round(time.perf_counter() - t0, 3)

    state: Dict[str, Any] = {
        "case_name": os.path.basename(os.path.abspath(outdir)),
        "baseline_path": abs_base,
        "outdir": os.path.abspath(outdir),
        "workdir": os.path.abspath(workdir),
        "top": top_mod,
        "preset_tb": os.path.abspath(tb_resolved) if tb_resolved else "",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_perf": started_wall,
        "baseline_profile": profile,
        "baseline_ppa": ppa,
        "best_ppa": ppa,
        "best_profile": profile,
        "best_score": 0.0,
        "best_round": 0,
        "best_rtl_path": best_v_path,
        "converged": False,
        "convergence_reason": "",
        "no_improve_streak": 0,
        "total_prompt_tokens": 0,
        "total_completion_tokens": 0,
        "total_llm_calls": 0,
        "total_eda_sec": init_elapsed,
        "total_llm_sec": 0.0,
        "seen_hashes": {
            base_hash: {
                "round": 0,
                "verdict": "BASELINE",
                "score": 0.0,
                "off_area": ppa["official"]["area_um2"],
                "off_ltp": ppa["official"]["ltp_depth"],
            }
        },
        "rounds": [],
        "last_failed_rtl": "",
        "last_error_log": "",
        "near_miss": None,
    }
    save_session(state)
    return state


def session_file_path(workdir: str) -> str:
    return os.path.join(workdir, "session.json")


def save_session(state: Dict[str, Any]) -> None:
    write_clean_text(session_file_path(state["workdir"]), json.dumps(state, ensure_ascii=False, indent=2))


def load_session(workdir: str) -> Dict[str, Any]:
    return json.loads(read_clean_text(session_file_path(workdir)))


def evaluate_candidate_step(
    state: Dict[str, Any],
    candidate_rtl: str,
    strategy_summary: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    llm_sec: float = 0.0,
    max_rounds: int = 5,
    toolchain: Optional[EDAToolchain] = None,
    source: str = "model",
    precomputed_ppa: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Execute atomic Verify + Synthesize + Update-Best + Convergence Check for one candidate."""
    tc = toolchain or resolve_toolchain()
    round_idx = len(state["rounds"]) + 1
    workdir = state["workdir"]
    outdir = state["outdir"]
    top = state["top"]

    state["total_prompt_tokens"] += prompt_tokens
    state["total_completion_tokens"] += completion_tokens
    if prompt_tokens > 0 or completion_tokens > 0 or llm_sec > 0:
        state["total_llm_calls"] += 1
    state["total_llm_sec"] = round(state["total_llm_sec"] + llm_sec, 3)

    cand_path = os.path.join(workdir, f"cand_r{round_idx}.v")
    try:
        resolved = materialize_candidate(candidate_rtl, state)
        clean_v = extract_verilog_code(resolved, expected_top=top)
    except (ValueError, TypeError, KeyError) as exc:
        error = f"[Candidate Patch Error] {exc}"
        state["last_error_log"] = error
        state["last_failed_rtl"] = ""
        if source != "local":
            state["no_improve_streak"] += 1
        rec = {"round": round_idx, "source": source, "strategy": strategy_summary or "patch", "equiv": "FAIL",
               "fail_stage": "candidate_patch", "off_area": None, "off_ltp": None,
               "asic_area": None, "asic_ltp": None, "accepted": False, "score": -999.0,
               "reason": error, "error_log": error, "prompt_tokens": prompt_tokens,
               "completion_tokens": completion_tokens, "llm_sec": round(llm_sec, 3), "eda_sec": 0.0}
        state["rounds"].append(rec)
        _update_convergence(state, max_rounds)
        save_session(state)
        return rec
    write_clean_text(cand_path, clean_v)

    t_eda0 = time.perf_counter()
    code_hash = normalize_rtl_for_hash(clean_v)

    # Check SHA-256 deduplication cache (PDF Page 3 Tip 4: avoid duplicate tool runs)
    if code_hash in state["seen_hashes"]:
        prev = state["seen_hashes"][code_hash]
        eda_sec = round(time.perf_counter() - t_eda0, 3)
        failed_cache = prev.get("verdict") == "EQUIV_FAIL"
        state["last_failed_rtl"] = clean_v if failed_cache else ""
        state["last_error_log"] = prev.get("error_log", "") if failed_cache else ""
        if source != "local":
            state["no_improve_streak"] += 1
        state["total_eda_sec"] = round(state["total_eda_sec"] + eda_sec, 3)
        rec = {
            "round": round_idx,
            "source": source,
            "strategy": strategy_summary or "duplicate_candidate",
            "cached_from_round": prev["round"],
            "equiv": "FAIL" if failed_cache else "CACHED",
            "error_log": state["last_error_log"],
            "off_area": prev.get("off_area"),
            "off_ltp": prev.get("off_ltp"),
            "asic_area": prev.get("asic_area"),
            "asic_ltp": prev.get("asic_ltp"),
            "asic_delay_ps": prev.get("asic_delay_ps"),
            "score": prev.get("score", 0.0),
            "accepted": False,
            "reason": f"Identical normalized RTL to round {prev['round']} (cache hit)",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "llm_sec": round(llm_sec, 3),
            "eda_sec": eda_sec,
        }
        state["rounds"].append(rec)
        _update_convergence(state, max_rounds)
        save_session(state)
        return rec

    # Step A: 3-Stage Equivalence Verification
    eq_dir = os.path.join(workdir, f"equiv_r{round_idx}")
    eq_res = verify_equivalence(
        gold_path=state["baseline_path"],
        opt_path=cand_path,
        top=top,
        preset_tb_path=state["preset_tb"],
        gold_profile=state["baseline_profile"],
        toolchain=tc,
        save_dir=eq_dir,
    )

    if not eq_res["ok"]:
        eda_sec = round(time.perf_counter() - t_eda0, 3)
        state["total_eda_sec"] = round(state["total_eda_sec"] + eda_sec, 3)
        if source != "local":
            state["no_improve_streak"] += 1
        if "module " in clean_v and "endmodule" in clean_v:
            state["last_failed_rtl"] = clean_v
            state["last_error_log"] = eq_res["error_log"]
            state["seen_hashes"][code_hash] = {
                "round": round_idx,
                "verdict": "EQUIV_FAIL",
                "error_log": eq_res["error_log"],
                "score": -999.0,
                "off_area": None,
                "off_ltp": None,
            }
        else:
            # Truncated / empty LLM output: do not pollute repair RTL or seen_hashes cache
            state["last_failed_rtl"] = ""
            state["last_error_log"] = ""
        rec = {
            "round": round_idx,
            "source": source,
            "strategy": strategy_summary or "candidate",
            "equiv": "FAIL",
            "fail_stage": eq_res.get("stage", ""),
            "off_area": None,
            "off_ltp": None,
            "asic_area": None,
            "asic_ltp": None,
            "score": -999.0,
            "accepted": False,
            "reason": eq_res["error_log"].splitlines()[0] if eq_res["error_log"] else "Equivalence failed",
            "error_log": eq_res["error_log"],
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "llm_sec": round(llm_sec, 3),
            "eda_sec": eda_sec,
        }
        state["rounds"].append(rec)
        _update_convergence(state, max_rounds)
        save_session(state)
        return rec

    # Step B: Equivalence Passed -> Clear repair state & Run Dual-Metric Yosys Synthesis (or reuse pre-screened PPA)
    state["last_failed_rtl"] = ""
    state["last_error_log"] = ""

    ppa = precomputed_ppa if (precomputed_ppa and precomputed_ppa.get("ok")) else synthesize_ppa(
        cand_path, top=top, toolchain=tc, save_log_dir=workdir, tag=f"r{round_idx}"
    )
    eda_sec = round(time.perf_counter() - t_eda0, 3)
    state["total_eda_sec"] = round(state["total_eda_sec"] + eda_sec, 3)

    if not ppa.get("ok"):
        state["last_failed_rtl"] = clean_v
        state["last_error_log"] = f"[Yosys Synthesis Failed]\n{ppa.get('error', '')}"
        if source != "local":
            state["no_improve_streak"] += 1
        rec = {
            "round": round_idx,
            "source": source,
            "strategy": strategy_summary or "candidate",
            "equiv": "PASS",
            "off_area": None,
            "off_ltp": None,
            "asic_area": None,
            "asic_ltp": None,
            "score": -500.0,
            "accepted": False,
            "reason": "Synthesis failed",
            "error_log": state["last_error_log"],
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "llm_sec": round(llm_sec, 3),
            "eda_sec": eda_sec,
        }
        state["rounds"].append(rec)
        _update_convergence(state, max_rounds)
        save_session(state)
        return rec

    meets_gate, is_new_best, score, reason = check_candidate_acceptance(
        base_ppa=state["baseline_ppa"],
        best_score=state["best_score"],
        cand_ppa=ppa,
        equiv_ok=True,
    )
    opt_prof = eq_res.get("opt_profile") or {}
    if not meets_gate and opt_prof.get("serial_carry_in_adds", 0) > state["baseline_profile"].get("serial_carry_in_adds", 0):
        reason += " [Cause: introduced cascaded A+B+cin double-adder; fold cin into ONE {A,1'b1}+{B,cin} or sel?(A-B):(A+B)]"

    off_area = ppa["official"]["area_um2"]
    off_ltp = ppa["official"]["ltp_depth"]
    asic_area = ppa["asic_full"]["area_um2"]
    asic_ltp = ppa["asic_full"]["ltp_depth"]
    asic_delay = ppa["asic_full"].get("delay_ps")

    state["seen_hashes"][code_hash] = {
        "round": round_idx,
        "verdict": "ACCEPTED" if is_new_best else ("VALID" if meets_gate else "REJECTED_PPA"),
        "score": score,
        "off_area": off_area,
        "off_ltp": off_ltp,
        "asic_area": asic_area,
        "asic_ltp": asic_ltp,
        "asic_delay_ps": asic_delay,
    }

    if is_new_best:
        prev_best_score = state["best_score"]
        state["best_score"] = score
        state["best_round"] = round_idx
        state["best_ppa"] = ppa
        state["best_profile"] = eq_res.get("opt_profile", state["best_profile"])
        write_clean_text(state["best_rtl_path"], clean_v)
        write_clean_text(os.path.join(outdir, "optimized.v"), clean_v)
        # Copy winning equiv.log & score_optimized.log to canonical locations
        eq_log_src = os.path.join(eq_dir, "equiv.log")
        if os.path.isfile(eq_log_src):
            canon_eq_dir = os.path.join(workdir, "equiv")
            os.makedirs(canon_eq_dir, exist_ok=True)
            write_clean_text(os.path.join(canon_eq_dir, "equiv.log"), read_clean_text(eq_log_src))
        r_score_log = os.path.join(workdir, f"score_r{round_idx}.log")
        if os.path.isfile(r_score_log):
            write_clean_text(os.path.join(workdir, "score_optimized.log"), read_clean_text(r_score_log))

        if (score - prev_best_score) < 0.8 and round_idx >= 2:
            state["no_improve_streak"] += 1
        else:
            state["no_improve_streak"] = 0
        state["near_miss"] = None
    else:
        if source != "local":
            state["no_improve_streak"] += 1
        bo_area = state["baseline_ppa"]["official"]["area_um2"]
        bo_ltp = state["baseline_ppa"]["official"]["ltp_depth"]
        ba_full = state["baseline_ppa"].get("asic_full") or {}
        ba_area = ba_full.get("area_um2")
        ba_delay = ba_full.get("delay_ps")
        ba_ltp = ba_full.get("ltp_depth")
        # Capture genuine near-misses anchored on Full-ASIC Total Area / STA Delay (falling back to Official
        # only when asic_full is absent) so sequential retiming wins (-20% Full-ASIC Area) are never dropped
        # and worse-Full-ASIC-area candidates never hijack the next round's editable reference.
        if ba_area is not None and asic_area is not None:
            delay_improved = (
                (ba_delay is not None and asic_delay is not None and asic_delay < ba_delay - 0.05)
                or (ba_delay is None and ba_ltp is not None and asic_ltp is not None and asic_ltp < ba_ltp)
            )
            is_genuine_nm = (asic_area < ba_area - 1e-4) or (delay_improved and asic_area <= ba_area + 1e-4)
        else:
            is_genuine_nm = (
                (off_area is not None and off_area < bo_area - 1e-4)
                or (off_ltp is not None and off_ltp < bo_ltp and off_area is not None and off_area <= bo_area + 1e-4)
            )
        if is_genuine_nm:
            prev_nm = state.get("near_miss")
            cur_nm_a = asic_area if asic_area is not None else off_area
            prev_nm_a = (
                (prev_nm.get("asic_area") if prev_nm.get("asic_area") is not None else prev_nm.get("off_area", 1e9))
                if prev_nm else 1e9
            )
            cur_nm_t = asic_delay if asic_delay is not None else (asic_ltp if asic_ltp is not None else off_ltp)
            prev_nm_t = (
                (
                    prev_nm.get("asic_delay_ps")
                    if prev_nm.get("asic_delay_ps") is not None
                    else (prev_nm.get("asic_ltp") if prev_nm.get("asic_ltp") is not None else prev_nm.get("off_ltp", 1e9))
                )
                if prev_nm else 1e9
            )
            better_nm = (
                not prev_nm
                or (cur_nm_a is not None and cur_nm_a < prev_nm_a - 1e-4)
                or (
                    cur_nm_a is not None
                    and abs(cur_nm_a - prev_nm_a) <= 1e-4
                    and cur_nm_t is not None
                    and cur_nm_t < prev_nm_t
                )
            )
            if better_nm:
                state["near_miss"] = {
                    "round": round_idx,
                    "rtl": clean_v,
                    "off_area": off_area,
                    "off_ltp": off_ltp,
                    "asic_area": asic_area,
                    "asic_ltp": asic_ltp,
                    "asic_delay_ps": asic_delay,
                    "crit_path": ppa["official"].get("crit_path_endpoints", ""),
                    "asic_crit_path": ppa["asic_full"].get("crit_path_endpoints", ""),
                    "reason": reason,
                }

    rec = {
        "round": round_idx,
        "source": source,
        "strategy": strategy_summary or "candidate",
        "equiv": "PASS",
        "suites": eq_res.get("suites", []),
        "formal_status": (eq_res.get("formal") or {}).get("status", ""),
        "off_area": off_area,
        "off_ltp": off_ltp,
        "asic_area": asic_area,
        "asic_ltp": asic_ltp,
        "asic_delay_ps": asic_delay,
        "asic_leakage_nw": ppa["asic_full"].get("leakage_power_nw"),
        "asic_cap_ff": ppa["asic_full"].get("switching_cap_ff"),
        "score": score,
        "meets_constraints": meets_gate,
        "accepted": is_new_best,
        "reason": reason,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "llm_sec": round(llm_sec, 3),
        "eda_sec": eda_sec,
    }
    state["rounds"].append(rec)
    _update_convergence(state, max_rounds)
    save_session(state)
    return rec


def _update_convergence(state: Dict[str, Any], max_rounds: int) -> None:
    n_rounds = len(state["rounds"])
    model_rounds = [r for r in state["rounds"] if r.get("source") != "local"]
    n_model_rounds = len(model_rounds)
    # Mandatory LLM Participation: never terminate with 0 model calls (even if max_rounds == 1 after a local round).
    if n_model_rounds == 0:
        return
    if n_model_rounds >= max_rounds:
        state["converged"] = True
        state["convergence_reason"] = f"Reached max model rounds ({max_rounds})"
        return
    # Smart Local-Win Early Stop (only AFTER at least 1 real model round has been evaluated):
    # Area holds the largest grading weight (0.5 Area > 0.3 Delay), anchored on Full-ASIC Total Area.
    if state["best_round"] == 1 and state["rounds"] and state["rounds"][0].get("source") == "local":
        base_a = _primary_area(state.get("baseline_ppa")) or 1.0
        cur_a = _primary_area(state.get("best_ppa"))
        area_gain_pct = ((base_a - cur_a) / base_a * 100.0) if cur_a is not None else 0.0
        if state["best_score"] >= 15.0 and area_gain_pct >= 18.0:
            state["converged"] = True
            state["convergence_reason"] = f"Local structural candidate achieved major PPA gain (Score={state['best_score']:.2f}) after model check"
            return
        if state["best_score"] >= 10.0 and area_gain_pct >= 14.5 and state["no_improve_streak"] >= 1:
            state["converged"] = True
            state["convergence_reason"] = f"Local structural win (Score={state['best_score']:.2f}) unbeaten after refinement check"
            return
    tail = model_rounds[-2:]
    # Reserve scheduled thinking escalation + follow-up polish when still at best_round == 0
    # (R3 thinking #1, R4 fast repair/polish, R5 thinking #2).
    escalation_limit = max_rounds if max_rounds <= 5 else 5
    escalation_pending = (state["best_round"] == 0 and n_model_rounds < escalation_limit)
    nm = state.get("near_miss")
    best_area_now = _primary_area(state.get("best_ppa") or state.get("baseline_ppa"))
    nm_area_now = (nm.get("asic_area") if nm.get("asic_area") is not None else nm.get("off_area")) if nm else None
    big_nm = bool(nm and nm_area_now is not None and best_area_now is not None and nm_area_now < best_area_now * 0.90)
    fresh_near_miss = bool(
        nm
        and nm.get("round") == n_rounds
        and (state["best_round"] == 0 or big_nm)
    )
    if fresh_near_miss:
        return
    if len(tail) == 2 and all(r.get("cached_from_round") is not None for r in tail):
        if not escalation_pending:
            state["converged"] = True
            state["convergence_reason"] = "Repeated candidates; no additional tool/model work justified"
            return
    if len(tail) == 2 and all(r.get("equiv") == "FAIL" for r in tail):
        if state["best_round"] > 0:
            state["converged"] = True
            state["convergence_reason"] = "Two consecutive failed refinement attempts after verified win"
            return
        errors = [r.get("error_log", r.get("reason", ""))[:200] for r in tail]
        if errors[0] and errors[0] == errors[1] and not escalation_pending:
            state["converged"] = True
            state["convergence_reason"] = "Repeated identical verification error after repair"
            return
    if state["best_round"] > 0 and state["no_improve_streak"] >= 2:
        state["converged"] = True
        state["convergence_reason"] = "Two PPA refinement attempts without material gain"
        return
    if state["best_round"] == 0 and n_model_rounds >= 4 and not escalation_pending and all(
        r.get("equiv") in ("PASS", "CACHED") and not r.get("accepted")
        for r in model_rounds[-4:]
    ):
        state["converged"] = True
        state["convergence_reason"] = "Four equivalent model candidates without feasible PPA gain"
        return
    # If Round 1+ already achieved a massive >=35% Full-ASIC Total Area reduction, stop after >=2 model rounds
    base_area = _primary_area(state.get("baseline_ppa")) or 1.0
    best_area = _primary_area(state.get("best_ppa"))
    if state["best_round"] > 0 and best_area is not None and n_model_rounds >= 2:
        if (base_area - best_area) / base_area >= 0.35:
            state["converged"] = True
            state["convergence_reason"] = f"Major architectural reduction (-{(base_area - best_area)/base_area*100:.1f}% area) converged"
            return
        if best_area <= 15.0:
            state["converged"] = True
            state["convergence_reason"] = f"Near-minimal physical cell area ({best_area:.2f} um2) reached"


def format_history_table(state: Dict[str, Any]) -> str:
    """Compressed 1-line-per-round history table (PDF Page 3 Tip 3: prevent multi-turn bloat)."""
    bo = state["baseline_ppa"]["official"]
    ba = state["baseline_ppa"]["asic_full"]
    bd_str = f"{ba['delay_ps']:.2f}" if ba.get("delay_ps") is not None else "—"
    rows = [
        "| Rnd | Strategy | Equiv | Off Area (um2) | Off LTP | ASIC Area (um2) | ASIC LTP | STA Delay (ps) | Status |",
        "|---|---|---|---|---|---|---|---|---|",
        f"| 0 | Baseline | — | {bo['area_um2']:.3f} | {bo['ltp_depth']} | {ba['area_um2']:.3f} | {ba['ltp_depth']} | {bd_str} | BASE |",
    ]
    for r in state["rounds"][-6:]:
        oa = f"{r['off_area']:.3f}" if r.get("off_area") is not None else "—"
        ol = str(r["off_ltp"]) if r.get("off_ltp") is not None else "—"
        aa = f"{r['asic_area']:.3f}" if r.get("asic_area") is not None else "—"
        al = str(r["asic_ltp"]) if r.get("asic_ltp") is not None else "—"
        ad = f"{r['asic_delay_ps']:.2f}" if r.get("asic_delay_ps") is not None else "—"
        st = "BEST" if r.get("accepted") else ("VALID" if r.get("meets_constraints") else r.get("equiv", "FAIL"))
        strat = (r.get("strategy") or "")[:36].replace("|", "/")
        rows.append(f"| {r['round']} | {strat} | {r['equiv']} | {oa} | {ol} | {aa} | {al} | {ad} | {st} |")
    return "\n".join(rows)


def build_closed_loop_prompt(state: Dict[str, Any], json_mode: bool = False) -> str:
    """Bounded, source-aware context, with exact edits for small refinements."""
    return compact_prompt(state, json_mode=json_mode)
