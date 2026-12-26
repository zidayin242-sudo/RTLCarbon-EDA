#!/usr/bin/env python3
"""Unified Deterministic CLI for RTLCarbon Agent & Dynamic Workflow Orchestration.

Subcommands:
  init          --baseline <v> --outdir <dir> [--workdir <dir>] [--top <mod>] [--tb <v>]
  prompt        --workdir <dir> [--json-mode]
  eval          --workdir <dir> --cand <file.v> [--strategy <str>] [--prompt-tokens N] [--completion-tokens N] [--llm-sec S] [--max-rounds N]
  finalize      --workdir <dir>
  batch-summary --out-root <dir> [--out-file <md>]
"""

import argparse
import glob
import json
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtlcarbon.eda import format_preprocessed_profile
from rtlcarbon.env import PROJECT_ROOT, read_clean_text
from rtlcarbon.report import finalize_case_report, generate_batch_summary
from rtlcarbon.session import (
    build_closed_loop_prompt,
    evaluate_candidate_step,
    init_session,
    load_session,
)

PUBLIC_8_ORDER = [
    "case1_barrel",
    "case2_fp_round",
    "case3_fixed_sub",
    "case4_div16",
    "case5_accu",
    "case6_lifo",
    "case7_adder64",
    "case8_radix2_div",
]


def cmd_init(args: argparse.Namespace) -> None:
    case_name = os.path.basename(os.path.abspath(args.outdir))
    workdir = args.workdir or os.path.join(PROJECT_ROOT, "work", case_name)
    state = init_session(
        baseline_path=args.baseline,
        outdir=args.outdir,
        workdir=workdir,
        top=args.top,
        preset_tb=args.tb,
    )
    summary = {
        "case_name": state["case_name"],
        "top": state["top"],
        "workdir": state["workdir"],
        "outdir": state["outdir"],
        "circuit_type": state["baseline_profile"]["circuit_type"],
        "official_area": state["baseline_ppa"]["official"]["area_um2"],
        "official_ltp": state["baseline_ppa"]["official"]["ltp_depth"],
        "asic_area": state["baseline_ppa"]["asic_full"]["area_um2"],
        "asic_ltp": state["baseline_ppa"]["asic_full"]["ltp_depth"],
        "asic_delay_ps": state["baseline_ppa"]["asic_full"].get("delay_ps"),
        "asic_leakage_nw": state["baseline_ppa"]["asic_full"].get("leakage_power_nw"),
        "asic_cap_ff": state["baseline_ppa"]["asic_full"].get("switching_cap_ff"),
        "preprocessed_profile": format_preprocessed_profile(state["baseline_profile"], state["baseline_ppa"]),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_prompt(args: argparse.Namespace) -> None:
    state = load_session(args.workdir)
    p = build_closed_loop_prompt(state, json_mode=args.json_mode)
    if args.out:
        from rtlcarbon.env import write_clean_text
        write_clean_text(args.out, p)
    else:
        print(p)


def cmd_eval(args: argparse.Namespace) -> None:
    state = load_session(args.workdir)
    cand_src = read_clean_text(args.cand)
    rec = evaluate_candidate_step(
        state=state,
        candidate_rtl=cand_src,
        strategy_summary=args.strategy,
        prompt_tokens=args.prompt_tokens,
        completion_tokens=args.completion_tokens,
        llm_sec=args.llm_sec,
        max_rounds=args.max_rounds,
    )
    out = {
        "round": rec["round"],
        "equiv": rec["equiv"],
        "accepted": rec["accepted"],
        "meets_constraints": rec.get("meets_constraints", False),
        "off_area": rec.get("off_area"),
        "off_ltp": rec.get("off_ltp"),
        "asic_area": rec.get("asic_area"),
        "asic_ltp": rec.get("asic_ltp"),
        "asic_delay_ps": rec.get("asic_delay_ps"),
        "asic_leakage_nw": rec.get("asic_leakage_nw"),
        "asic_cap_ff": rec.get("asic_cap_ff"),
        "score": rec.get("score"),
        "reason": rec.get("reason"),
        "error_log": rec.get("error_log", ""),
        "converged": state["converged"],
        "convergence_reason": state["convergence_reason"],
        "best_round": state["best_round"],
        "best_score": state["best_score"],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_finalize(args: argparse.Namespace) -> None:
    state = load_session(args.workdir)
    metrics = finalize_case_report(state)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


def cmd_batch_summary(args: argparse.Namespace) -> None:
    pattern = os.path.join(args.out_root, "*", "metrics.json")
    found = glob.glob(pattern)
    by_name = {}
    for f in found:
        data = json.loads(read_clean_text(f))
        by_name[data["case_name"]] = data

    ordered = []
    for k in PUBLIC_8_ORDER:
        if k in by_name:
            ordered.append(by_name.pop(k))
    for k in sorted(by_name.keys()):
        ordered.append(by_name[k])

    out_md = args.out_file or os.path.join(args.out_root, "summary_report.md")
    md = generate_batch_summary(ordered, out_md)
    print(md)


def main() -> None:
    ap = argparse.ArgumentParser(description="RTLCarbon Deterministic EDA & Session CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--baseline", required=True)
    p_init.add_argument("--outdir", required=True)
    p_init.add_argument("--workdir", default="")
    p_init.add_argument("--top", default="")
    p_init.add_argument("--tb", default="")
    p_init.set_defaults(func=cmd_init)

    p_pr = sub.add_parser("prompt")
    p_pr.add_argument("--workdir", required=True)
    p_pr.add_argument("--json-mode", action="store_true")
    p_pr.add_argument("--out", default="")
    p_pr.set_defaults(func=cmd_prompt)

    p_ev = sub.add_parser("eval")
    p_ev.add_argument("--workdir", required=True)
    p_ev.add_argument("--cand", required=True)
    p_ev.add_argument("--strategy", default="")
    p_ev.add_argument("--prompt-tokens", type=int, default=0)
    p_ev.add_argument("--completion-tokens", type=int, default=0)
    p_ev.add_argument("--llm-sec", type=float, default=0.0)
    p_ev.add_argument("--max-rounds", type=int, default=4)
    p_ev.set_defaults(func=cmd_eval)

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--workdir", required=True)
    p_fin.set_defaults(func=cmd_finalize)

    p_bs = sub.add_parser("batch-summary")
    p_bs.add_argument("--out-root", default=os.path.join(PROJECT_ROOT, "out"))
    p_bs.add_argument("--out-file", default="")
    p_bs.set_defaults(func=cmd_batch_summary)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
