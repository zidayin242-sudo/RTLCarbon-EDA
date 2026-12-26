#!/usr/bin/env bash
# One-click Linux / WSL environment setup & self-check for RTLCarbon.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

PY_SYS="$(command -v python3 || command -v python || true)"
if [ -z "$PY_SYS" ]; then
  echo "[setup][ERROR] 未检测到 python3，请先安装 Python >= 3.10。" >&2
  exit 1
fi

echo "[setup] Python: $("$PY_SYS" --version)"
VENV_PY="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  if [ -n "${CONDA_PREFIX:-}" ] || [ -n "${VIRTUAL_ENV:-}" ]; then
    echo "[setup] 检测到已激活虚拟环境 (${VIRTUAL_ENV:-${CONDA_PREFIX}})，直接使用当前 Python。"
    VENV_PY="$PY_SYS"
  else
    echo "[setup] 创建虚拟环境 .venv ..."
    if ! "$PY_SYS" -m venv "$SCRIPT_DIR/.venv"; then
      echo "[setup][WARN] python3-venv 不可用，可先执行 sudo apt install -y python3-venv，或激活 conda/venv 后重试。" >&2
      exit 1
    fi
  fi
fi

echo "[setup] 安装官方 LangGraph 依赖 (requirements.txt) ..."
"$VENV_PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$VENV_PY" -m pip install -r "$SCRIPT_DIR/requirements.txt"

echo "[setup] 校验官方 LangGraph 运行时 ..."
"$VENV_PY" -X utf8 "$SCRIPT_DIR/run_demo.py" --check-runtime

echo "[setup] 自动探测 Linux EDA 工具链与 Nangate45 工艺库 ..."
"$VENV_PY" -X utf8 -c '
import os, sys
sys.path.insert(0, ".")
from rtlcarbon.env import resolve_toolchain
tc = resolve_toolchain()
missing_y = "(未找到，请在 tools.env 配置)"
missing_g = "(未找到)"
missing_l = "(未找到，请在 tools.env 配置 LIB_FILE)"
print("  YOSYS_BIN    =", tc.yosys_bin or missing_y)
print("  IVERILOG_BIN =", tc.iverilog_bin or missing_g)
print("  VVP_BIN      =", tc.vvp_bin or missing_g)
print("  LIB_FILE     =", tc.lib_file or missing_l)
if not (tc.yosys_bin and os.path.isfile(tc.yosys_bin)):
    print("[WARN] 未检测到 yosys，请安装或复制到 tools.env 中指定 YOSYS_BIN。")
if not (tc.lib_file and os.path.isfile(tc.lib_file)):
    print("[WARN] 未检测到 NangateOpenCellLibrary_typical.lib，请复制 tools.env.example 为 tools.env 并填写 LIB_FILE。")
'

echo "[setup] 运行离线单元测试 ..."
"$VENV_PY" -B -X utf8 -m unittest discover -s tests -q

if [ ! -f "$SCRIPT_DIR/.env" ]; then
  echo "[setup] 提示: 尚未配置 .env，请执行 cp .env.example .env 并填入 LLM_API_KEY。"
fi
echo "[setup] 完成！可使用 ./run_demo.sh 或 ./run_demo.sh --all-public 启动闭环优化。"
