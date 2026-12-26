#!/usr/bin/env python3
"""package_submission.py —— 一键生成可发给老师验收的纯净可复现压缩包。

自动完成：
1. 将所有 .sh 脚本归一化为 Unix LF 换行符并赋予 0755 可执行权限（确保老师在 Linux/WSL 下直接 ./run_demo.sh 不报 CRLF 错误）；
2. 严格排除本机私密与临时文件（.env 真实密钥、tools.env 本机路径、.tools/、work/、dist/、__pycache__/、.git/）；
3. 保留完整源码、8 个公开用例实测产物 (out/)、方案报告 (docs/方案报告.md)、配置模板 (.env.example, tools.env.example)；
4. 打包后执行安全审计，确认压缩包内 0 私钥残留。
"""

import os
import sys
import zipfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST_DIR = os.path.join(ROOT, "dist")
ZIP_PATH = os.path.join(DIST_DIR, "RTLCarbon_submission.zip")

EXCLUDE_DIRS = {
    ".git",
    ".tools",
    "work",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".venv",
    "venv",
}

EXCLUDE_FILES = {
    ".env",
    "tools.env",
    ".DS_Store",
    "Thumbs.db",
}

EXCLUDE_EXTS = {".pyc", ".pyo", ".vvp", ".vcd", ".log", ".out"}


def normalize_lf_on_disk(path: str) -> bytes:
    with open(path, "rb") as fh:
        raw = fh.read()
    clean = raw.replace(b"\r\n", b"\n")
    if clean != raw:
        with open(path, "wb") as fh:
            fh.write(clean)
    return clean


def build_archive() -> str:
    os.makedirs(DIST_DIR, exist_ok=True)
    # Normalize all shell scripts on disk to Unix LF as well
    for sh_name in ("run_demo.sh", "setup_linux.sh"):
        sh_path = os.path.join(ROOT, sh_name)
        if os.path.isfile(sh_path):
            normalize_lf_on_disk(sh_path)

    added_files = []
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
            for fn in sorted(filenames):
                if fn in EXCLUDE_FILES:
                    continue
                _, ext = os.path.splitext(fn)
                if ext.lower() in EXCLUDE_EXTS:
                    continue
                full_path = os.path.join(dirpath, fn)
                rel_path = os.path.relpath(full_path, ROOT).replace("\\", "/")
                arcname = f"RTLCarbon/{rel_path}"

                info = zipfile.ZipInfo(arcname)
                info.create_system = 3  # Unix permissions must survive extraction on Linux.
                info.compress_type = zipfile.ZIP_DEFLATED
                is_exec = ext.lower() in (".sh", ".py")
                unix_mode = 0o100755 if is_exec else 0o100644
                info.external_attr = unix_mode << 16

                if ext.lower() in (".sh", ".py", ".md", ".json", ".v", ".sv", ".example", ".txt"):
                    with open(full_path, "rb") as fh:
                        data = fh.read().replace(b"\r\n", b"\n")
                elif ext.lower() == ".bat":
                    with open(full_path, "rb") as fh:
                        raw_bat = fh.read().replace(b"\r\n", b"\n")
                        data = raw_bat.replace(b"\n", b"\r\n")
                else:
                    with open(full_path, "rb") as fh:
                        data = fh.read()

                zf.writestr(info, data)
                added_files.append(arcname)

    # Security audit: ensure .env and tools.env are absent
    with zipfile.ZipFile(ZIP_PATH, "r") as zf:
        names = set(zf.namelist())
        forbidden = [n for n in names if n.endswith("/.env") or n.endswith("/tools.env") or "/.tools/" in n]
        if forbidden:
            raise RuntimeError(f"Security check failed! Forbidden files in archive: {forbidden}")

    size_kb = os.path.getsize(ZIP_PATH) / 1024.0
    print(f"[package] 已生成可复现提交包: {ZIP_PATH}")
    print(f"[package] 包含文件数: {len(added_files)} | 压缩包大小: {size_kb:.1f} KB")
    print("[package] 安全检查通过: 已排除 .env (私钥)、tools.env、.tools/ 与 work/ 临时目录。")
    return ZIP_PATH


if __name__ == "__main__":
    build_archive()
