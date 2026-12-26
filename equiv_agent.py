#!/usr/bin/env python3
"""equiv_agent.py —— 兼容 opti_demo 接口的混合三级等价性验证入口。

升级特性（相比原始 opti_demo）：
1. 修复原始 gen_auto_tb 中 `rst_n` 低有效复位被永久置 0 导致假阳性的严重 Bug；
2. 同时执行预置激励（若存在）+ 协议感知多阶段自动边界/随机激励 + Yosys 形式化验证；
3. 兼容 Windows 中文路径及 Linux 环境，退出码严格保持：0=PASS, 2=FAIL, 3=ERROR。
"""

import argparse
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtlcarbon.verify import verify_equivalence


def main() -> None:
    ap = argparse.ArgumentParser(description="RTLCarbon Hybrid Equivalence Verifier (opti_demo compatible)")
    ap.add_argument("--gold", required=True)
    ap.add_argument("--opt", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--prompt", default="prompts/equiv_tb.md")
    ap.add_argument("--env-file", default=".env")
    ap.add_argument("--raw", default="")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--tb-file", default="")
    args = ap.parse_args()

    res = verify_equivalence(
        gold_path=args.gold,
        opt_path=args.opt,
        top=args.top,
        preset_tb_path=args.tb_file or "",
        save_dir=os.path.abspath(args.outdir),
    )

    eq_log = os.path.join(os.path.abspath(args.outdir), "equiv.log")
    if os.path.isfile(eq_log):
        with open(eq_log, encoding="utf-8") as fh:
            print(fh.read().rstrip())
    elif res.get("error_log"):
        print(res["error_log"], file=sys.stderr)

    if res["verdict"] == "PASS":
        sys.exit(0)
    if res["verdict"] in ("FAIL",):
        if res.get("stage") in ("syntax_or_hierarchy", "port_interface", "gold_parse"):
            sys.exit(3)
        sys.exit(2)
    sys.exit(3)


if __name__ == "__main__":
    main()
