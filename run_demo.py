#!/usr/bin/env python3
"""run_demo.py —— 与 opti_demo/run_demo.sh 完全一致的跨平台交互式 / 命令行闭环运行入口。

支持：
  1) 交互模式（直接运行不带参数，一路回车即默认跑 case/case1/rtl.v）：
       python run_demo.py
  2) 命令行模式（指定任意公开用例或 Hidden Case）：
       python run_demo.py --baseline case/case6/rtl.v
  3) 批量重跑全部 8 个公开测试用例：
       python run_demo.py --all-public
"""

import argparse
import json
import os
import subprocess
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import ui_text as ui
from rtlcarbon.eda import autodetect_top_module, synthesize_ppa
from rtlcarbon.env import read_clean_text, resolve_toolchain, write_clean_text
from rtlcarbon.langgraph_agent import (
    build_rtl_optimization_graph,
    get_agent_runtime_info,
    invoke_rtl_optimization_graph,
)
from rtlcarbon.llm_client import positive_int, BudgetedLLM, add_efficiency_arguments, apply_efficiency_arguments, allocate_case_budget, resolve_llm_config
from rtlcarbon.report import generate_batch_summary
from rtlcarbon.verify import resolve_preset_tb, verify_equivalence

CASE_MENU_MAP = {
    "1": "case/case1/rtl.v",
    "2": "case/case2/rtl.v",
    "3": "case/case3/rtl.v",
    "4": "case/case4/rtl.v",
    "5": "case/case5/rtl.v",
    "6": "case/case6/rtl.v",
    "7": "case/case7/rtl.v",
    "8": "case/case8/rtl.v",
}

PUBLIC_8_CASES = [
    ("case1_barrel", "case/case1/rtl.v", "barrel_shifter"),
    ("case2_fp_round", "case/case2/rtl.v", "fp_rounding"),
    ("case3_fixed_sub", "case/case3/rtl.v", "fixed_point_subtractor"),
    ("case4_div16", "case/case4/rtl.v", "div_16bit"),
    ("case5_accu", "case/case5/rtl.v", "verified_accu"),
    ("case6_lifo", "case/case6/rtl.v", "LIFObuffer"),
    ("case7_adder64", "case/case7/rtl.v", "verified_adder_64bit"),
    ("case8_radix2_div", "case/case8/rtl.v", "verified_radix2_div"),
]


def _prompt_choice(label: str, default: str) -> str:
    try:
        ans = input(f"{label} [{default}]: ").lstrip("\ufeff").strip()
    except EOFError:
        ans = ""
    return ans if ans else default


def interactive_config() -> dict:
    print(ui.get("demo.interactive.banner"))
    print(ui.get("demo.interactive.hint"))
    print()
    print(ui.get("demo.interactive.case_menu"))
    print(" 10) ★ 一键批量运行全部 8 个大作业 Public Case (case1 ~ case8) 并生成汇总报告")
    idx = _prompt_choice(ui.get("demo.interactive.choice_prompt"), "1")
    if idx in ("10", "17"):
        print(ui.get("demo.interactive.footer"))
        print()
        return {"all_public": True}
    if idx in CASE_MENU_MAP:
        baseline = os.path.join(SCRIPT_DIR, CASE_MENU_MAP[idx])
    elif idx in ("9", "16"):
        baseline = input(ui.get("demo.interactive.case_path_prompt")).strip()
    else:
        print(ui.fill(ui.get("demo.invalid_choice"), choice=idx), file=sys.stderr)
        sys.exit(1)

    print()
    print(ui.get("demo.interactive.tb_menu"))
    m = _prompt_choice(ui.get("demo.interactive.choice_prompt"), "1")
    tb_map = {"1": "file", "2": "llm", "3": "auto"}
    if m not in tb_map:
        print(ui.fill(ui.get("demo.invalid_choice"), choice=m), file=sys.stderr)
        sys.exit(1)
    equiv_tb = tb_map[m]

    print()
    print(ui.get("demo.interactive.equiv_menu"))
    e = _prompt_choice(ui.get("demo.interactive.choice_prompt"), "1")
    equiv_enable = e != "2"

    print()
    top = _prompt_choice(ui.get("demo.interactive.top_prompt"), "")
    default_out = os.path.join(SCRIPT_DIR, "out", os.path.basename(os.path.dirname(os.path.abspath(baseline))))
    outdir = _prompt_choice(ui.get("demo.interactive.outdir_prompt"), default_out)
    print(ui.get("demo.interactive.footer"))
    print()
    return {
        "baseline": baseline,
        "equiv_tb": equiv_tb,
        "equiv_enable": equiv_enable,
        "top": top,
        "outdir": outdir,
    }


def run_one_flow(
    baseline: str,
    top: str = "",
    outdir: str = "",
    equiv_enable: bool = True,
    equiv_tb: str = "file",
    tb_file: str = "",
    max_rounds: int = 5,
    env_file: str = ".env",
    llm_config: dict = None,
) -> dict:
    if not os.path.isfile(baseline):
        cand = os.path.join(SCRIPT_DIR, baseline)
        if os.path.isfile(cand):
            baseline = cand
        else:
            print(f"[demo][ERROR] 找不到基线 RTL: {baseline}", file=sys.stderr)
            sys.exit(1)

    baseline = os.path.abspath(baseline)
    top = top or autodetect_top_module(read_clean_text(baseline))
    if not top:
        print("[demo][ERROR] 无法自动探测顶层模块名，请通过 --top 指定", file=sys.stderr)
        sys.exit(1)

    cfg = dict(llm_config) if llm_config is not None else resolve_llm_config(os.path.join(SCRIPT_DIR, env_file) if not os.path.isabs(env_file) else env_file)
    if cfg["protocol"] != "claude-cli" and not cfg.get("key"):
        print(
            "\n[demo][ERROR] 尚未配置 DeepSeek API Key！\n"
            "  请打开项目根目录下的 `.env` 文件，将 `LLM_API_KEY=sk-your-api-key` 替换为您的 `sk-...` 密钥后再运行。\n",
            file=sys.stderr,
        )
        sys.exit(1)

    outdir = os.path.abspath(outdir or os.path.join(SCRIPT_DIR, "out", os.path.basename(os.path.dirname(baseline))))
    workdir = os.path.join(SCRIPT_DIR, "work", os.path.basename(outdir))
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(workdir, exist_ok=True)

    tc = resolve_toolchain()
    if not tc.yosys_bin or not os.path.isfile(tc.yosys_bin):
        print("[demo][ERROR] 未找到可用的 yosys，请检查 tools.env 中的 YOSYS_BIN 配置", file=sys.stderr)
        sys.exit(1)
    if not tc.lib_file or not os.path.isfile(tc.lib_file):
        print("[demo][ERROR] 未找到标准单元库 .lib，请检查 tools.env 中的 LIB_FILE 配置", file=sys.stderr)
        sys.exit(1)

    print(f"[demo] 工具链就绪: yosys={tc.yosys_bin}  liberty={tc.lib_file}")
    print(f"[demo] 当前用例: {baseline}  (top={top})  out={outdir}")
    print(f"[demo] 大模型配置: backend={cfg['backend']}  endpoint={cfg['base']}  model={cfg['model']}")

    if not equiv_enable:
        print("[demo][NOTICE] 为确保 100% 功能安全性，RTLCarbon 始终强制执行三级等价性验证门控（未通过验证的候选绝不采纳）。", file=sys.stderr)
    resolved_tb = os.path.abspath(tb_file) if (tb_file and os.path.isfile(tb_file)) else ""

    # Step 1-4 via LangGraph Closed-Loop Agent
    print("\n[demo] ===== 启动 DeepSeek + LangGraph 多轮闭环优化 =====")
    graph = build_rtl_optimization_graph(
        llm_caller=BudgetedLLM(cfg),
        log_fn=lambda msg: print(msg, flush=True),
    )
    final_state = invoke_rtl_optimization_graph(
        graph, {
            "baseline_path": baseline,
            "outdir": outdir,
            "workdir": workdir,
            "top": top,
            "preset_tb": resolved_tb,
            "equiv_tb": equiv_tb,
            "max_rounds": max_rounds,
        }
    )

    metrics = final_state["final_metrics"]
    report_path = os.path.join(outdir, "report.md")
    print("\n" + read_clean_text(report_path))
    print(f"[demo] 流程结束！优化后 RTL: {os.path.join(outdir, 'optimized.v')}")
    print(f"[demo] 完整验收报告见: {report_path}")
    return metrics


def _ensure_interactive_env() -> None:
    """首次解压未配置 .env 时，支持在交互窗口直接粘贴 API Key 自动生成 .env。"""
    if not sys.stdin.isatty():
        return
    env_path = os.path.join(SCRIPT_DIR, ".env")
    cfg = resolve_llm_config(env_path)
    if cfg["protocol"] == "claude-cli" or cfg.get("key"):
        return
    print("[提示] 检测到当前目录尚未配置 DeepSeek API Key (.env)。")
    key = input("  请直接粘贴您的 DeepSeek API Key (sk-...) 自动保存，或直接回车退出后手动编辑 .env: ").lstrip("\ufeff").strip()
    if not key:
        ex_path = os.path.join(SCRIPT_DIR, ".env.example")
        if os.path.isfile(ex_path) and not os.path.isfile(env_path):
            write_clean_text(env_path, read_clean_text(ex_path))
        print(f"[提示] 已为您生成配置文件模板: {env_path}，填入 LLM_API_KEY 后重新运行即可。")
        sys.exit(0)
    env_content = (
        "LLM_BACKEND=custom\n"
        "LLM_BASE_URL=https://api.deepseek.com\n"
        f"LLM_API_KEY={key}\n"
        "LLM_MODEL=deepseek-flash\n"
    )
    write_clean_text(env_path, env_content)
    print("[提示] 已自动写入本地 .env 配置文件！\n")


def run_public_batch(max_rounds=5, env_file=".env", cfg=None):
    cfg = cfg or resolve_llm_config(os.path.join(SCRIPT_DIR, env_file))
    remaining = cfg.get("batch_token_budget", 480000)
    results = []
    for index, (cname, rel_path, top) in enumerate(PUBLIC_8_CASES):
        case_cfg = allocate_case_budget(cfg, remaining, len(PUBLIC_8_CASES) - index)
        print(f"[demo] {cname} Token 配额={case_cfg['token_budget']}，批次剩余={remaining}")
        metrics = run_one_flow(os.path.join(SCRIPT_DIR, rel_path), top=top,
            outdir=os.path.join(SCRIPT_DIR, "out", cname), max_rounds=max_rounds,
            env_file=env_file, llm_config=case_cfg)
        remaining = max(0, remaining - metrics["total_tokens"])
        results.append(metrics)
    summary_file = os.path.join(SCRIPT_DIR, "out", "summary_report.md")
    print("\n" + generate_batch_summary(results, summary_file))


def main() -> None:
    if len(sys.argv) == 1:
        _ensure_interactive_env()
        icfg = interactive_config()
        if icfg.get("all_public"):
            run_public_batch()
            return
        run_one_flow(
            baseline=icfg["baseline"],
            top=icfg["top"],
            outdir=icfg["outdir"],
            equiv_enable=icfg["equiv_enable"],
            equiv_tb=icfg["equiv_tb"],
        )
        return

    ap = argparse.ArgumentParser(description="RTLCarbon Interactive & CLI Demo Runner (DeepSeek + LangGraph)")
    ap.add_argument("--baseline", default="case/case1/rtl.v")
    ap.add_argument("--top", default="")
    ap.add_argument("--outdir", default="")
    ap.add_argument("--no-equiv", action="store_true")
    ap.add_argument("--equiv-tb", default="file", choices=["file", "llm", "auto"])
    ap.add_argument("--tb-file", default="")
    ap.add_argument("--max-rounds", type=positive_int, default=5)
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--all-public", action="store_true", help="依次运行全部 8 个公开测试用例并生成总表")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--check-runtime", action="store_true", help="Show official LangGraph runtime; no API or EDA calls")
    add_efficiency_arguments(ap)
    args = ap.parse_args()

    if args.check_runtime:
        graph = build_rtl_optimization_graph(lambda prompt: ("", 0, 0, 0.0))
        runtime = get_agent_runtime_info()
        runtime["compiled_graph_class"] = f"{type(graph).__module__}.{type(graph).__name__}"
        runtime["nodes"] = list(graph.nodes)
        print(json.dumps(runtime, ensure_ascii=False, indent=2))
        return

    cfg = apply_efficiency_arguments(resolve_llm_config(os.path.join(SCRIPT_DIR, args.env_file)), args)
    if args.all_public:
        run_public_batch(args.max_rounds, args.env_file, cfg)
        return

    run_one_flow(
        baseline=args.baseline,
        top=args.top,
        outdir=args.outdir,
        equiv_enable=not args.no_equiv,
        equiv_tb=args.equiv_tb,
        tb_file=args.tb_file,
        max_rounds=args.max_rounds,
        env_file=args.env_file,
        llm_config=cfg,
    )


if __name__ == "__main__":
    main()
