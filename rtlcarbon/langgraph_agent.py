#!/usr/bin/env python3
"""Official LangGraph Closed-Loop RTL Optimization State Machine.

Closed-loop graph:
  START -> init_baseline -> local_candidates -> generate_rtl -> verify_and_evaluate
                               ^                  |
                               |--- repair_equiv -|
                               |--- refine_ppa ---|
                                                  v [converged]
                                           finalize_output -> END

The official `langgraph` package is required. Install requirements.txt in the
project virtual environment before starting the optimization agent.
"""

import os
import sys
import inspect
import json
import tempfile
import time
from importlib.metadata import version
from typing import Any, Callable, Dict, List, TypedDict

from .eda import synthesize_ppa
from .env import write_clean_text
from .report import finalize_case_report
from .efficiency import iter_local_candidates, local_candidate, remember_candidate
from .llm_client import BudgetExhausted, LLMRequestError
from .session import (
    _primary_area,
    build_closed_loop_prompt,
    check_candidate_acceptance,
    evaluate_candidate_step,
    init_session,
    normalize_rtl_for_hash,
    save_session,
)

try:
    from langgraph.graph import END, START, StateGraph
except ImportError as exc:
    raise ImportError(
        "RTLCarbon requires the official LangGraph package. "
        "Install it with the SAME Python interpreter: "
        "python -m pip install -r requirements.txt. "
        "For the project .venv, use .venv/Scripts/python.exe on Windows "
        "or .venv/bin/python on Linux."
    ) from exc

USING_OFFICIAL_LANGGRAPH = True


def get_agent_runtime_info() -> Dict[str, Any]:
    """Identify the actual framework and interpreter used by this process."""
    return {
        "framework": "langgraph",
        "version": version("langgraph"),
        "official": USING_OFFICIAL_LANGGRAPH,
        "state_graph_class": f"{StateGraph.__module__}.{StateGraph.__name__}",
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
    }


class RTLOptGraphState(TypedDict, total=False):
    baseline_path: str
    outdir: str
    workdir: str
    top: str
    preset_tb: str
    equiv_tb: str
    max_rounds: int
    session: Dict[str, Any]
    current_prompt: str
    candidate_response: str
    candidate_strategy: str
    prompt_tokens: int
    completion_tokens: int
    llm_sec: float
    last_eval: Dict[str, Any]
    raw_responses: List[str]
    final_metrics: Dict[str, Any]
    call_info: Dict[str, Any]


def build_rtl_optimization_graph(
    llm_caller: Callable[[str], tuple],
    log_fn: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr),
):
    """Construct & compile the closed-loop RTL optimization StateGraph."""

    # Detect callback arity without catching TypeError from inside an actual call.
    try:
        inspect.signature(llm_caller).bind("prompt", False)
        accepts_thinking = True
    except (TypeError, ValueError):
        accepts_thinking = False

    def account_call(sess, info):
        sess["total_prompt_tokens"] = sess.get("total_prompt_tokens", 0) + info.get("prompt_tokens", 0)
        sess["total_completion_tokens"] = sess.get("total_completion_tokens", 0) + info.get("completion_tokens", 0)
        sess["total_llm_calls"] = sess.get("total_llm_calls", 0) + 1
        sess["total_llm_sec"] = round(sess.get("total_llm_sec", 0) + info.get("llm_sec", 0), 3)
        sess.setdefault("llm_usage", []).append(info)

    def node_init_baseline(state: RTLOptGraphState) -> Dict[str, Any]:
        sess = init_session(
            baseline_path=state["baseline_path"],
            outdir=state["outdir"],
            workdir=state["workdir"],
            top=state.get("top", ""),
            preset_tb=state.get("preset_tb", ""),
        )
        if state.get("equiv_tb") == "auto":
            sess["preset_tb"] = ""
        bo = sess["baseline_ppa"]["official"]
        ba = sess["baseline_ppa"].get("asic_full") or bo
        sess["agent_runtime"] = get_agent_runtime_info()
        sess["llm_usage"] = []
        if hasattr(llm_caller, "cfg"):
            sess["efficiency_policy"] = {key: llm_caller.cfg.get(key) for key in
                ("token_budget", "max_tokens", "case_timeout", "enable_thinking", "adaptive_thinking", "local_search")}
        engine_tag = f"Official LangGraph {sess['agent_runtime']['version']} StateGraph"
        leak_str = f", Leak={ba['leakage_power_nw']:.1f} nW" if ba.get("leakage_power_nw") is not None else ""
        log_fn(
            f"[RTLCarbon][{engine_tag}] 基线剖析 `{sess['top']}` ({sess['baseline_profile']['circuit_type']}): "
            f"Full-ASIC Area={ba['area_um2']:.3f} um2 (Seq={ba.get('seq_area_um2', 0.0):.1f}), "
            f"STA Delay={ba.get('delay_ps', 'n/a')} ps{leak_str} | Off Area={bo['area_um2']:.3f}, LTP={bo['ltp_depth']}"
        )
        return {"session": sess, "raw_responses": []}

    def node_local_candidates(state: RTLOptGraphState) -> Dict[str, Any]:
        sess = state["session"]
        if not getattr(llm_caller, "local_search", False):
            return {"session": sess}
        last_status = "no_local_gain"
        for candidate, strategy in iter_local_candidates(sess):
            last_status = strategy
            if not candidate:
                break
            if normalize_rtl_for_hash(candidate) in (sess.get("seen_hashes") or {}):
                last_status = f"{strategy}_duplicate_baseline"
                continue
            pre_ppa = None
            if strategy != "revalidate_content_cache":
                t_pre = time.perf_counter()
                with tempfile.TemporaryDirectory(prefix="rtlcarbon_lpre_") as td:
                    cand_tmp = os.path.join(td, "local_pre.v")
                    write_clean_text(cand_tmp, candidate)
                    pre_ppa = synthesize_ppa(cand_tmp, top=sess["top"])
                sess["total_eda_sec"] = round(sess.get("total_eda_sec", 0.0) + (time.perf_counter() - t_pre), 3)
                if not pre_ppa.get("ok"):
                    last_status = f"{strategy}_synth_failed"
                    continue
                _meets, is_better, _sc, rsn = check_candidate_acceptance(
                    sess["baseline_ppa"], sess.get("best_score", 0.0), pre_ppa, equiv_ok=True
                )
                if not is_better:
                    last_status = f"{strategy}_prescreen_skipped"
                    log_fn(f"[RTLCarbon] 本地预筛跳过 `{strategy}`: {rsn} (省去冗余仿真且不占用模型轮次)")
                    continue
            rec = evaluate_candidate_step(
                sess,
                candidate,
                strategy_summary=strategy,
                max_rounds=state["max_rounds"],
                source="local",
                precomputed_ppa=pre_ppa,
            )
            log_fn(f"[RTLCarbon] 本地候选: {strategy}, Equiv={rec['equiv']}, {rec['reason']} (0 API Token)")
            if rec.get("accepted"):
                last_status = strategy
                break
        sess["local_candidate_status"] = last_status
        if "workdir" in sess:
            save_session(sess)
        return {"session": sess}

    def node_generate_rtl(state: RTLOptGraphState) -> Dict[str, Any]:
        sess = state["session"]
        prompt = build_closed_loop_prompt(sess, json_mode=False)
        r_idx = len(sess["rounds"]) + 1
        model_r_idx = sum(1 for r in sess["rounds"] if r.get("source") != "local") + 1
        max_r = int(state["max_rounds"])
        # Escalate to thinking when:
        #   1) Still stuck at best_round == 0: model R3 (Thinking #1) and model R5 (Thinking #2 if max_r >= 5), OR
        #   2) Model R3 architectural breakthrough on heavy-mux sequential / cascaded compare-sub circuits
        #      where R1-R2 only achieved a small (<18%) model-driven Full-ASIC area reduction (never on strong local wins).
        stuck = (sess.get("best_round", 0) == 0)
        prof = sess.get("baseline_profile") or {}
        base_ops = prof.get("operators") or {}
        mux_cnt = sum(v for k, v in base_ops.items() if "mux" in k)
        major_arch = (
            (mux_cnt > 20 and prof.get("reg_bits", 0) > 0)
            or (prof.get("wide_sub_count", 0) >= 4 and bool(prof.get("compare_sub_pairs")))
            or (prof.get("wide_add_count", 0) >= 1 and prof.get("wide_sub_count", 0) >= 1)
            or (prof.get("serial_carry_in_adds", 0) >= 2)
            or (
                prof.get("reg_bits", 0) > 0
                and prof.get("wide_add_count", 0) == 1
                and base_ops.get("$add", 0) >= 2
                and "$eq" in base_ops
                and base_ops.get("$not", 0) < 3
                and not prof.get("serial_carry_in_adds", 0)
            )
        )
        best_r = sess.get("best_round", 0)
        ba_area = _primary_area(sess.get("baseline_ppa")) or 1.0
        cur_area = _primary_area(sess.get("best_ppa") or sess.get("baseline_ppa"))
        area_red = ((ba_area - cur_area) / ba_area) if cur_area is not None else 0.0
        best_is_strong_local = bool(
            best_r > 0
            and sess.get("rounds")
            and len(sess["rounds"]) >= best_r
            and sess["rounds"][best_r - 1].get("source") == "local"
            and area_red >= 0.145
        )
        nm = sess.get("near_miss")
        bo_ltp = (sess.get("baseline_ppa") or {}).get("official", {}).get("ltp_depth")
        ba_ltp = (sess.get("baseline_ppa") or {}).get("asic_full", {}).get("ltp_depth")
        nm_small_ltp_polish = False
        nm_area = (nm.get("asic_area") if nm.get("asic_area") is not None else nm.get("off_area")) if nm else None
        if nm and cur_area is not None and nm_area is not None and nm_area < cur_area * 0.90:
            off_gap = (nm.get("off_ltp") - bo_ltp) if (nm.get("off_ltp") is not None and bo_ltp is not None) else 0
            asic_gap = (nm.get("asic_ltp") - ba_ltp) if (nm.get("asic_ltp") is not None and ba_ltp is not None) else 0
            if 0 < max(off_gap, asic_gap) <= 4:
                nm_small_ltp_polish = True
        want_arch_breakthrough = (
            model_r_idx == 3
            and max_r >= 3
            and not stuck
            and not best_is_strong_local
            and major_arch
            and area_red < 0.18
            and not nm_small_ltp_polish
        )
        want_thinking = (
            stuck and ((model_r_idx == 3 and max_r >= 3) or (max_r >= 5 and model_r_idx == max_r))
        ) or want_arch_breakthrough
        # Progressive diversity temperature to break duplicate/stagnant greedy plateaus.
        if hasattr(llm_caller, "next_temperature") and sess.get("rounds"):
            last_r = sess["rounds"][-1]
            streak = sess.get("no_improve_streak", 0)
            if last_r.get("cached_from_round") is not None or streak >= 2:
                llm_caller.next_temperature = 0.55
            elif streak == 1 and last_r.get("source") != "local":
                llm_caller.next_temperature = 0.40
        tag = " [深度思考突破]" if want_thinking and getattr(llm_caller, "cfg", {}).get("adaptive_thinking") else ""
        log_fn(f"[RTLCarbon] 第 {model_r_idx}/{max_r} 模型轮 (总 R{r_idx}){tag}，已计入 {sess.get('total_prompt_tokens',0)+sess.get('total_completion_tokens',0)} tokens")
        try:
            if accepts_thinking:
                response, pt, ct, elapsed = llm_caller(prompt, want_thinking)
            else:
                response, pt, ct, elapsed = llm_caller(prompt)
        except Exception as exc:
            info = getattr(llm_caller, "last_call_info", None)
            if info:
                account_call(sess, info)
            err_msg = str(exc)
            err_low = err_msg.lower()
            is_auth_err = any(k in err_low for k in ("401", "403", "unauthorized", "api_key", "llm_api_key"))
            recoverable = (
                isinstance(exc, LLMRequestError)
                and not isinstance(exc, BudgetExhausted)
                and not is_auth_err
                and model_r_idx < max_r
                and any(
                    k in err_low
                    for k in (
                        "length", "incomplete", "timeout", "timed out", "empty model response",
                        "connection", "remote", "reset", "eof", "urlopen", "ssl", "interrupted",
                        "429", "500", "502", "503", "504",
                    )
                )
                and not (sess.get("rounds") and sess["rounds"][-1].get("strategy") == "request_error")
            )
            if recoverable:
                sess["rounds"].append({
                    "round": r_idx,
                    "source": "model",
                    "strategy": "request_error",
                    "equiv": "FAIL",
                    "off_area": None,
                    "off_ltp": None,
                    "asic_area": None,
                    "asic_ltp": None,
                    "score": -999.0,
                    "accepted": False,
                    "reason": err_msg[:180],
                    "prompt_tokens": (info or {}).get("prompt_tokens", 0),
                    "completion_tokens": (info or {}).get("completion_tokens", 0),
                    "llm_sec": (info or {}).get("llm_sec", 0.0),
                    "eda_sec": 0.0,
                })
                if "workdir" in sess:
                    save_session(sess)
                log_fn(f"[RTLCarbon] 第 {r_idx} 轮请求受限/瞬时中断，保留计费并继续下一轮: {exc}")
                return {"session": sess, "current_prompt": prompt, "candidate_response": "", "call_info": {}}
            sess["converged"] = True
            sess["convergence_reason"] = (
                err_msg[:250]
                if isinstance(exc, BudgetExhausted)
                else f"Model request failed ({err_msg[:140]}); preserved best verified RTL"
            )
            log_fn(f"[RTLCarbon] 结束模型迭代: {exc}")
            return {"session": sess, "current_prompt": prompt, "candidate_response": "", "call_info": {}}

        info = getattr(llm_caller, "last_call_info", None) or {
            "prompt_tokens": pt, "completion_tokens": ct, "llm_sec": elapsed, "usage_source": "caller"}
        if response.strip() == "NO_CHANGE":
            account_call(sess, info)
            sess["converged"] = True
            sess["convergence_reason"] = "Model reports no distinct useful refinement"
            return {"session": sess, "candidate_response": "", "call_info": info}
        strategy = f"round_{r_idx}_opt"
        try:
            payload = response.strip()
            if payload.startswith("```json"):
                payload = payload[7:-3].strip()
            if payload.startswith("{"):
                strategy = str(json.loads(payload).get("strategy", strategy))[:64]
        except ValueError:
            pass
        for line in response.splitlines()[:10]:
            if line.strip().lower().startswith("strategy:"):
                strategy = line.split(":", 1)[1].strip()[:64]
                break
        raw = list(state.get("raw_responses") or [])
        raw.append(f"## Round {r_idx} ({pt}+{ct} tokens)\n\n{response}")
        return {"session": sess, "current_prompt": prompt, "candidate_response": response,
                "candidate_strategy": strategy, "prompt_tokens": pt, "completion_tokens": ct,
                "llm_sec": elapsed, "raw_responses": raw, "call_info": info}

    def node_verify_and_evaluate(state: RTLOptGraphState) -> Dict[str, Any]:
        sess = state["session"]
        if sess.get("converged") and not state.get("candidate_response"):
            return {"session": sess, "last_eval": {}}
        rec = evaluate_candidate_step(
            state=sess,
            candidate_rtl=state["candidate_response"],
            strategy_summary=state.get("candidate_strategy", ""),
            prompt_tokens=state.get("prompt_tokens", 0),
            completion_tokens=state.get("completion_tokens", 0),
            llm_sec=state.get("llm_sec", 0.0),
            max_rounds=state["max_rounds"],
        )
        rec["source"] = "model"
        info = state.get("call_info") or {}
        rec["usage_source"] = info.get("usage_source", "caller")
        sess.setdefault("llm_usage", []).append(info)
        if "workdir" in sess:
            save_session(sess)
        asic_msg = (
            f"ASIC={rec.get('asic_area')} um2/{rec.get('asic_delay_ps', 'n/a')} ps | "
            if rec.get("asic_area") is not None else ""
        )
        log_fn(
            f"[RTLCarbon] 第 {rec['round']} 轮评估结果: Equiv={rec['equiv']} | "
            f"{asic_msg}Off={rec.get('off_area')} um2/LTP {rec.get('off_ltp')} | "
            f"采纳新最优={'是' if rec['accepted'] else '否'} ({rec['reason']})"
        )
        return {"session": sess, "last_eval": rec}

    def route_after_evaluation(state: RTLOptGraphState) -> str:
        sess = state["session"]
        last_ev = state.get("last_eval") or {}
        if sess.get("converged"):
            return "converged"
        if last_ev.get("equiv") == "FAIL":
            return "repair_equiv"
        return "refine_ppa"

    def node_finalize_output(state: RTLOptGraphState) -> Dict[str, Any]:
        sess = state["session"]
        if "baseline_path" in sess:
            remember_candidate(sess)
            save_session(sess)
        metrics = finalize_case_report(sess)
        asic_tail = ""
        if metrics.get("baseline_asic_area") is not None and metrics.get("optimized_asic_area") is not None:
            d_str = ""
            if metrics.get("baseline_asic_delay_ps") is not None and metrics.get("optimized_asic_delay_ps") is not None:
                d_str = (
                    f", STA {metrics['baseline_asic_delay_ps']:.2f} -> {metrics['optimized_asic_delay_ps']:.2f} ps "
                    f"({metrics.get('asic_delay_delta_pct', 0.0):+.2f}%)"
                )
            asic_tail = (
                f"Full-ASIC {metrics['baseline_asic_area']:.3f} -> {metrics['optimized_asic_area']:.3f} um2 "
                f"({metrics.get('asic_area_delta_pct', 0.0):+.2f}%){d_str} | "
            )
        log_fn(
            f"[RTLCarbon] 闭环收敛完成 (最优解来自 R{metrics['best_round']}): "
            f"{asic_tail}Off Area {metrics['baseline_official_area']:.3f} -> {metrics['optimized_official_area']:.3f} um2 "
            f"({metrics['official_area_delta_pct']:+.2f}%), "
            f"LTP {metrics['baseline_official_ltp']} -> {metrics['optimized_official_ltp']} "
            f"| 累计 Tokens={metrics['total_tokens']}, 耗时={metrics['total_runtime_sec']:.2f}s"
        )
        return {"final_metrics": metrics}

    graph = StateGraph(RTLOptGraphState)
    graph.add_node("init_baseline", node_init_baseline)
    graph.add_node("local_candidates", node_local_candidates)
    graph.add_node("generate_rtl", node_generate_rtl)
    graph.add_node("verify_and_evaluate", node_verify_and_evaluate)
    graph.add_node("finalize_output", node_finalize_output)

    graph.add_edge(START, "init_baseline")
    graph.add_edge("init_baseline", "local_candidates")
    graph.add_conditional_edges("local_candidates",
        lambda s: "done" if s["session"].get("converged") else "generate",
        {"done": "finalize_output", "generate": "generate_rtl"})
    graph.add_conditional_edges("generate_rtl",
        lambda s: "done" if s["session"].get("converged") and not s.get("candidate_response")
                  else ("retry" if not s.get("candidate_response") else "verify"),
        {"done": "finalize_output", "retry": "generate_rtl", "verify": "verify_and_evaluate"})
    graph.add_conditional_edges(
        "verify_and_evaluate",
        route_after_evaluation,
        {
            "repair_equiv": "generate_rtl",
            "refine_ppa": "generate_rtl",
            "converged": "finalize_output",
        },
    )
    graph.add_edge("finalize_output", END)
    return graph.compile()


def invoke_rtl_optimization_graph(graph, initial_state: RTLOptGraphState) -> RTLOptGraphState:
    """Run the official graph with a step budget matching the requested rounds."""
    state = dict(initial_state)
    rounds = int(state.get("max_rounds", 5))
    if rounds < 1:
        raise ValueError("max_rounds must be at least 1")
    state["max_rounds"] = rounds
    # init + two nodes per round + finalization, including LangGraph's stop step.
    return graph.invoke(state, config={"recursion_limit": 2 * rounds + 8})
