#!/usr/bin/env python3
"""llm_agent.py —— 接入自定义模型 DeepSeek + LangGraph 多轮闭环优化入口（100% 兼容 opti_demo）。

支持配置（.env）：
  LLM_BACKEND=custom
  LLM_BASE_URL=https://api.deepseek.com
  LLM_API_KEY=sk-xxxx
  LLM_MODEL=deepseek-flash
"""

import argparse
import os
import sys
import tempfile
from typing import Any, Dict

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtlcarbon.env import PROJECT_ROOT, read_clean_text, write_clean_text
from rtlcarbon.langgraph_agent import (
    build_rtl_optimization_graph,
    invoke_rtl_optimization_graph,
)
from rtlcarbon.llm_client import positive_int, BudgetedLLM, add_efficiency_arguments, apply_efficiency_arguments, call_standalone_llm, resolve_llm_config

BACKEND_CLAUDE = "claude-cli"
BACKEND_CUSTOM = "custom"
NOT_IMPLEMENTED_EXIT = 10


def resolve_config(env_file: str = ".env", backend: str = "") -> Dict[str, Any]:
    return resolve_llm_config(env_file=env_file, backend_override=backend)


def call_llm_custom(prompt: str, cfg: Dict[str, Any]) -> str:
    """自定义模型后端实现：标准库直连 DeepSeek (`https://api.deepseek.com/chat/completions`)。"""
    text, _pt, _ct, _sec = call_standalone_llm(prompt, cfg)
    return text


def call_llm(prompt: str, cfg: Dict[str, Any]) -> str:
    if cfg.get("backend") == BACKEND_CLAUDE:
        text, _pt, _ct, _sec = call_standalone_llm(prompt, cfg)
        return text
    return call_llm_custom(prompt, cfg)


def main() -> None:
    ap = argparse.ArgumentParser(description="DeepSeek + LangGraph Closed-Loop RTL Optimizer")
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--prompt", default="prompts/rtl_optimize.md")
    ap.add_argument("--out", required=True)
    ap.add_argument("--raw", default="")
    ap.add_argument("--top", default="")
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--backend", default="")
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--max-rounds", type=positive_int, default=5)
    add_efficiency_arguments(ap)
    args = ap.parse_args()

    cfg = apply_efficiency_arguments(resolve_config(args.env_file, backend=args.backend), args)
    cfg["timeout"] = args.timeout

    masked = cfg["key"][:6] + "****" if cfg.get("key") else "(未配置)"
    print(f"[llm_agent] LLM 后端: {cfg['backend']} ({cfg['protocol']})", file=sys.stderr)
    print(
        f"[llm_agent] endpoint={cfg['base']} model={cfg['model']} key={masked} ({cfg['key_source']})",
        file=sys.stderr,
    )

    if cfg["protocol"] != "claude-cli" and not cfg.get("key"):
        print(
            "[llm_agent][ERROR] 尚未配置有效的 DeepSeek API Key！请打开项目根目录下的 `.env` 文件，"
            "将 `LLM_API_KEY=sk-your-api-key` 替换为您的真实 `sk-...` 密钥后重试。",
            file=sys.stderr,
        )
        sys.exit(1)

    out_abs = os.path.abspath(args.out)
    outdir = os.path.dirname(out_abs)
    case_tag = os.path.basename(outdir) or "case"
    workdir = os.path.join(PROJECT_ROOT, "work", f"lg_{case_tag}")

    compiled_graph = build_rtl_optimization_graph(
        llm_caller=BudgetedLLM(cfg),
        log_fn=lambda msg: print(msg, file=sys.stderr, flush=True),
    )

    final_state = invoke_rtl_optimization_graph(
        compiled_graph, {
            "baseline_path": os.path.abspath(args.baseline),
            "outdir": outdir,
            "workdir": workdir,
            "top": args.top,
            "max_rounds": args.max_rounds,
        }
    )

    sess = final_state["session"]
    if args.raw:
        raw_joined = "\n\n---\n\n".join(final_state.get("raw_responses") or [])
        write_clean_text(args.raw, raw_joined or "(no raw response)")

    best_src = read_clean_text(sess["best_rtl_path"])
    write_clean_text(out_abs, best_src)
    print(f"[llm_agent] 已写出验证通过的最优 RTL -> {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
