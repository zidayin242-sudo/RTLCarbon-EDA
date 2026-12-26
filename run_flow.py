#!/usr/bin/env python3
"""run_flow.py —— 使用官方 LangGraph 的单用例/批量闭环入口。

在项目虚拟环境安装 requirements.txt，并配置 .env 中的模型 API 后运行：
- 单用例: python run_flow.py --baseline case/case4/rtl.v --outdir out/case4_div16
- 全部 8 个公开用例: python run_flow.py --all-public
"""

import argparse
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtlcarbon.env import PROJECT_ROOT
from rtlcarbon.llm_client import positive_int, BudgetedLLM, add_efficiency_arguments, apply_efficiency_arguments, allocate_case_budget, resolve_llm_config
from rtlcarbon.report import generate_batch_summary
from rtlcarbon.langgraph_agent import build_rtl_optimization_graph, invoke_rtl_optimization_graph

PUBLIC_CASES = [
    ("case1_barrel", "case/case1/rtl.v", "barrel_shifter"),
    ("case2_fp_round", "case/case2/rtl.v", "fp_rounding"),
    ("case3_fixed_sub", "case/case3/rtl.v", "fixed_point_subtractor"),
    ("case4_div16", "case/case4/rtl.v", "div_16bit"),
    ("case5_accu", "case/case5/rtl.v", "verified_accu"),
    ("case6_lifo", "case/case6/rtl.v", "LIFObuffer"),
    ("case7_adder64", "case/case7/rtl.v", "verified_adder_64bit"),
    ("case8_radix2_div", "case/case8/rtl.v", "verified_radix2_div"),
]


def run_single_case(baseline: str, outdir: str, top: str, max_rounds: int, cfg: dict, tb_file: str = "") -> dict:
    case_name = os.path.basename(os.path.abspath(outdir))
    workdir = os.path.join(PROJECT_ROOT, "work", case_name)
    resolved_tb = os.path.abspath(tb_file) if (tb_file and os.path.isfile(tb_file)) else ""
    graph = build_rtl_optimization_graph(
        llm_caller=BudgetedLLM(cfg),
        log_fn=lambda message: print(message, flush=True),
    )
    result = invoke_rtl_optimization_graph(graph, {
        "baseline_path": baseline,
        "outdir": outdir,
        "workdir": workdir,
        "top": top,
        "preset_tb": resolved_tb,
        "max_rounds": max_rounds,
    })
    metrics = result["final_metrics"]
    d_info = (
        f", STA {metrics['baseline_asic_delay_ps']:.2f} -> {metrics['optimized_asic_delay_ps']:.2f} ps ({metrics.get('asic_delay_delta_pct', 0.0):+.2f}%)"
        if (metrics.get("baseline_asic_delay_ps") is not None and metrics.get("optimized_asic_delay_ps") is not None)
        else ""
    )
    print(
        f"[{case_name}] DONE -> Best R{metrics['best_round']}: "
        f"Full-ASIC Area {metrics['baseline_asic_area']:.3f} -> {metrics['optimized_asic_area']:.3f} um2 "
        f"({metrics['asic_area_delta_pct']:+.2f}%){d_info} | "
        f"Off Area {metrics['baseline_official_area']:.3f} -> {metrics['optimized_official_area']:.3f} um2 "
        f"({metrics['official_area_delta_pct']:+.2f}%), LTP {metrics['baseline_official_ltp']} -> {metrics['optimized_official_ltp']}"
    )
    return metrics


def main() -> None:
    ap = argparse.ArgumentParser(description="RTLCarbon Closed-Loop Standalone Runner")
    ap.add_argument("--baseline", default="", help="Single RTL file to optimize")
    ap.add_argument("--outdir", default="", help="Output directory for single case")
    ap.add_argument("--top", default="", help="Top module name (optional)")
    ap.add_argument("--tb-file", default="", help="Custom preset testbench file (optional)")
    ap.add_argument("--all-public", action="store_true", help="Run all 8 public benchmark cases")
    ap.add_argument("--max-rounds", type=positive_int, default=5)
    ap.add_argument("--env-file", default=".env")
    add_efficiency_arguments(ap)
    args = ap.parse_args()

    cfg = apply_efficiency_arguments(resolve_llm_config(args.env_file), args)
    if args.all_public:
        results = []
        remaining = cfg.get("batch_token_budget", 480000)
        for index, (cname, rel_rtl, top) in enumerate(PUBLIC_CASES):
            bpath = os.path.join(PROJECT_ROOT, rel_rtl)
            odir = os.path.join(PROJECT_ROOT, "out", cname)
            case_cfg = allocate_case_budget(cfg, remaining, len(PUBLIC_CASES) - index)
            metrics = run_single_case(bpath, odir, top, args.max_rounds, case_cfg)
            remaining = max(0, remaining - metrics["total_tokens"])
            results.append(metrics)
        summary_md = os.path.join(PROJECT_ROOT, "out", "summary_report.md")
        print("\n" + generate_batch_summary(results, summary_md))
    elif args.baseline:
        stem = os.path.splitext(os.path.basename(args.baseline))[0]
        odir = args.outdir or os.path.join(PROJECT_ROOT, "out", stem)
        run_single_case(args.baseline, odir, args.top, args.max_rounds, cfg, tb_file=args.tb_file)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
