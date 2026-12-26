"""Antigravity adapter for the same budgeted official LangGraph runner.

The host provides WORKSPACES, args, phase and log. Model requests are made by
run_flow.py, so CLI, desktop and hosted workflows share one cost policy.
"""
import asyncio
import json
import os
import sys

WS_ROOT = WORKSPACES[0] if WORKSPACES else os.getcwd()
sys.path.insert(0, WS_ROOT)
from rtlcarbon.env import PROJECT_ROOT
from rtlcarbon.llm_client import resolve_llm_config
from rtlcarbon.report import generate_batch_summary
from run_flow import PUBLIC_CASES

wf_args = args if "args" in globals() and isinstance(args, dict) else {}
cfg = resolve_llm_config(os.path.join(WS_ROOT, ".env"))
max_rounds = int(wf_args.get("max_rounds", 5))
case_budget = int(wf_args.get("token_budget", cfg["token_budget"]))
remaining = int(wf_args.get("batch_token_budget", cfg["batch_token_budget"]))
max_output = min(4096, int(wf_args.get("max_output_tokens", cfg["max_tokens"])))
case_timeout = int(wf_args.get("case_timeout", cfg["case_timeout"]))
if min(max_rounds, case_budget, remaining, max_output, case_timeout) < 1:
    raise ValueError("Round, token and time budgets must be positive")
cases = wf_args.get("cases") or [
    {"name": name, "baseline": baseline, "top": top}
    for name, baseline, top in PUBLIC_CASES
]
venv_python = os.path.join(WS_ROOT, ".venv", "Scripts", "python.exe") if os.name == "nt" else os.path.join(WS_ROOT, ".venv", "bin", "python")
PY_EXE = venv_python if os.path.isfile(venv_python) else sys.executable

async def run_case(case, allowance):
    baseline = case["baseline"]
    if not os.path.isabs(baseline):
        baseline = os.path.join(WS_ROOT, baseline)
    outdir = os.path.join(WS_ROOT, "out", case["name"])
    # A zero remaining allowance must not start a paid request. CLI integer
    # options require positive values, so finish the batch before this point.
    cmd = [PY_EXE, "-X", "utf8", os.path.join(WS_ROOT, "run_flow.py"),
           "--baseline", baseline, "--outdir", outdir, "--top", case.get("top", ""),
           "--env-file", os.path.join(WS_ROOT, ".env"),
           "--max-rounds", str(max_rounds), "--token-budget", str(allowance),
           "--max-output-tokens", str(max_output), "--case-timeout", str(case_timeout)]
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=WS_ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await proc.communicate()
    log(stdout.decode("utf-8", errors="replace"))
    if proc.returncode:
        raise RuntimeError(stderr.decode("utf-8", errors="replace")[:1500])
    with open(os.path.join(outdir, "metrics.json"), encoding="utf-8") as fh:
        return json.load(fh)

phase("Budgeted official LangGraph closed-loop optimization")
all_metrics = []
for index, case in enumerate(cases):
    allowance = min(case_budget, remaining // (len(cases) - index))
    if allowance < 1:
        log("Batch allowance exhausted; no further model calls were scheduled.")
        break
    log(f"[{case['name']}] token allowance={allowance}; batch remaining={remaining}")
    metrics = await run_case(case, allowance)
    remaining = max(0, remaining - metrics["total_tokens"])
    all_metrics.append(metrics)
phase("Generate benchmark summary")
print(generate_batch_summary(all_metrics, os.path.join(WS_ROOT, "out", "summary_report.md")))
