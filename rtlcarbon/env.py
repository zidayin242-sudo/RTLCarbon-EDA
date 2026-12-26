#!/usr/bin/env python3
"""Cross-platform EDA toolchain resolution & Windows non-ASCII path bridge."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Dict, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_ascii(s: str) -> bool:
    try:
        s.encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def load_kv_file(path: str) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if not os.path.isfile(path):
        return env
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def ensure_windows_junction(target_dir: str, alias_name: str = "") -> str:
    """Return an ASCII-safe directory path pointing to target_dir on Windows.

    MinGW builds of Yosys, ABC, and Icarus Verilog use narrow ANSI file APIs and
    fail to locate ../share/yosys or input files when paths contain CJK characters.
    Creating a lightweight NTFS junction under %TEMP% resolves this with zero copy cost.
    """
    abs_dir = os.path.abspath(target_dir)
    if os.name != "nt" or is_ascii(abs_dir):
        return abs_dir

    base_tmp = os.path.join(tempfile.gettempdir(), "rtlcarbon_ascii")
    os.makedirs(base_tmp, exist_ok=True)
    digest = hashlib.md5(abs_dir.lower().encode("utf-8")).hexdigest()[:10]
    safe_tag = "".join(c for c in (alias_name or os.path.basename(abs_dir)) if c.isascii() and (c.isalnum() or c in "_-"))
    junc_path = os.path.join(base_tmp, f"{safe_tag or 'dir'}_{digest}")

    if not os.path.exists(junc_path):
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", junc_path, abs_dir],
            capture_output=True,
            text=True,
            check=False,
        )
    if os.path.exists(junc_path):
        return junc_path
    return abs_dir


def _ensure_posix_safe_path(abs_path: str) -> str:
    """Return a whitespace/quote-free path on POSIX via a lightweight symlink in /tmp.

    Yosys `-p "read_liberty -lib <path>"` splits unquoted arguments on whitespace, so
    a symlink bridge guarantees safe invocation even if the TA places the project or
    `.lib` inside a directory whose name contains spaces.
    """
    if not any(ch.isspace() or ch in "\"'`;" for ch in abs_path):
        return abs_path
    stage_dir = os.path.join(tempfile.gettempdir(), "rtlcarbon_safe")
    os.makedirs(stage_dir, exist_ok=True)
    ext = os.path.splitext(abs_path)[1]
    digest = hashlib.md5(abs_path.encode("utf-8")).hexdigest()[:12]
    link_path = os.path.join(stage_dir, f"p_{digest}{ext}")
    try:
        if os.path.islink(link_path):
            if os.readlink(link_path) != abs_path:
                os.unlink(link_path)
        if not os.path.exists(link_path):
            os.symlink(abs_path, link_path)
        if os.path.exists(link_path):
            return link_path
    except OSError:
        pass
    return abs_path


def to_eda_path(file_path: str) -> str:
    """Convert any file path to a forward-slash, EDA-safe path for Yosys/iverilog."""
    abs_path = os.path.abspath(os.path.expanduser(file_path))
    if os.name == "nt" and not is_ascii(abs_path):
        parent = os.path.dirname(abs_path)
        name = os.path.basename(abs_path)
        safe_parent = ensure_windows_junction(parent)
        if is_ascii(name):
            abs_path = os.path.join(safe_parent, name)
        else:
            # Copy non-ASCII filename to ASCII staging file
            stage_dir = os.path.join(tempfile.gettempdir(), "rtlcarbon_ascii", "files")
            os.makedirs(stage_dir, exist_ok=True)
            ext = os.path.splitext(name)[1]
            h = hashlib.md5(abs_path.encode("utf-8")).hexdigest()[:12]
            staged = os.path.join(stage_dir, f"f_{h}{ext}")
            shutil.copy2(abs_path, staged)
            abs_path = staged
    elif os.name != "nt":
        abs_path = _ensure_posix_safe_path(abs_path)
    return abs_path.replace("\\", "/")


def read_clean_text(path: str) -> str:
    """Read UTF-8 file while stripping any accidental UTF-8 BOM that trips Yosys."""
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return fh.read()


def write_clean_text(path: str, content: str) -> None:
    """Write pure UTF-8 (no BOM) with Unix newlines for Yosys/iverilog compatibility."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    text = content.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.endswith("\n"):
        text += "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


@dataclass
class EDAToolchain:
    yosys_bin: str
    iverilog_bin: str
    vvp_bin: str
    lib_file: str
    env_vars: Dict[str, str]

    def yosys_lib_arg(self) -> str:
        return to_eda_path(self.lib_file)


_CACHED_TOOLCHAIN: Optional[EDAToolchain] = None


def resolve_toolchain(tools_env_path: Optional[str] = None) -> EDAToolchain:
    global _CACHED_TOOLCHAIN
    if _CACHED_TOOLCHAIN is not None and tools_env_path is None:
        return _CACHED_TOOLCHAIN

    env_file = tools_env_path or os.environ.get("TOOLS_ENV", os.path.join(PROJECT_ROOT, "tools.env"))
    cfg = load_kv_file(env_file)

    def pick(key: str, default: str = "") -> str:
        val = cfg.get(key) or os.environ.get(key) or default
        return os.path.expanduser(os.path.expandvars(val)) if val else ""

    yosys_raw = pick("YOSYS_BIN")
    lib_raw = pick("LIB_FILE")
    iverilog_cfg = pick("IVERILOG_BIN")
    vvp_cfg = pick("VVP_BIN")
    iverilog_raw = iverilog_cfg or "iverilog"
    vvp_raw = vvp_cfg or "vvp"

    # Auto-discovery fallbacks if tools.env not configured (supports Linux, WSL, macOS, Windows)
    exe_ext = ".exe" if os.name == "nt" else ""
    candidate_roots = [
        os.path.join(PROJECT_ROOT, ".tools", "oss-cad-suite"),
        os.path.abspath(os.path.join(PROJECT_ROOT, "..", "RTLAgent", ".tools", "oss-cad-suite")),
    ]
    if os.name == "nt":
        candidate_roots.append("C:/oss-cad-suite")
    else:
        candidate_roots.extend([
            "/opt/oss-cad-suite",
            os.path.expanduser("~/oss-cad-suite"),
            "/usr",
            "/usr/local",
            os.path.expanduser("~/miniconda3"),
            os.path.expanduser("~/anaconda3"),
            "/opt/conda",
        ])

    if not yosys_raw or not os.path.isfile(yosys_raw):
        w = shutil.which(yosys_raw) if yosys_raw else shutil.which("yosys")
        if w:
            yosys_raw = w
        else:
            for r in candidate_roots:
                cand = os.path.join(r, "bin", f"yosys{exe_ext}")
                if os.path.isfile(cand):
                    yosys_raw = cand
                    break

    if not lib_raw or not os.path.isfile(lib_raw):
        lib_candidates = [
            os.path.join(PROJECT_ROOT, ".tools", "NangateOpenCellLibrary_typical.lib"),
            os.path.join(PROJECT_ROOT, "NangateOpenCellLibrary_typical.lib"),
            os.path.join(PROJECT_ROOT, "lib", "NangateOpenCellLibrary_typical.lib"),
            os.path.join(os.getcwd(), "NangateOpenCellLibrary_typical.lib"),
            os.path.abspath(os.path.join(PROJECT_ROOT, "..", "NangateOpenCellLibrary_typical.lib")),
            os.path.abspath(os.path.join(PROJECT_ROOT, "..", "RTLAgent", ".tools", "edatools", "NangateOpenCellLibrary_typical.lib")),
            os.path.expanduser("~/edatools/NangateOpenCellLibrary_typical.lib"),
            os.path.expanduser("~/opti_demo/NangateOpenCellLibrary_typical.lib"),
            os.path.expanduser("~/lib/NangateOpenCellLibrary_typical.lib"),
            "/opt/edatools/NangateOpenCellLibrary_typical.lib",
            "/usr/local/share/NangateOpenCellLibrary_typical.lib",
            "/usr/share/yosys/NangateOpenCellLibrary_typical.lib",
        ]
        if yosys_raw and os.path.isfile(yosys_raw):
            y_root = os.path.dirname(os.path.dirname(os.path.abspath(yosys_raw)))
            lib_candidates.extend([
                os.path.join(y_root, "share", "NangateOpenCellLibrary_typical.lib"),
                os.path.join(y_root, "edatools", "NangateOpenCellLibrary_typical.lib"),
            ])
        for cand in lib_candidates:
            if os.path.isfile(cand):
                lib_raw = cand
                break

    # Resolve OSS CAD Suite root if yosys comes from one (to bridge non-ASCII paths & sibling binaries)
    proc_env = os.environ.copy()
    proc_env.setdefault("PYTHONUTF8", "1")
    proc_env.setdefault("PYTHONIOENCODING", "utf-8")
    if yosys_raw and os.path.isfile(yosys_raw):
        bin_dir = os.path.dirname(os.path.abspath(yosys_raw))
        suite_root = os.path.dirname(bin_dir)
        if os.name == "nt" and not is_ascii(suite_root) and os.path.isdir(os.path.join(suite_root, "share")):
            safe_suite = ensure_windows_junction(suite_root, "oss_cad_suite")
            orig_suite_nc = os.path.normcase(os.path.abspath(suite_root))
            bin_dir = os.path.join(safe_suite, "bin")
            yosys_raw = os.path.join(bin_dir, os.path.basename(yosys_raw))
            iv_cand = os.path.join(bin_dir, f"iverilog{exe_ext}")
            if (not iverilog_cfg or os.path.normcase(os.path.abspath(iverilog_raw)).startswith(orig_suite_nc)) and os.path.isfile(iv_cand):
                iverilog_raw = iv_cand
            vvp_cand = os.path.join(bin_dir, f"vvp{exe_ext}")
            if (not vvp_cfg or os.path.normcase(os.path.abspath(vvp_raw)).startswith(orig_suite_nc)) and os.path.isfile(vvp_cand):
                vvp_raw = vvp_cand
            lib_dir = os.path.join(safe_suite, "lib")
            proc_env["PATH"] = f"{bin_dir}{os.pathsep}{lib_dir}{os.pathsep}{proc_env.get('PATH', '')}"
            proc_env["YOSYSHQ_ROOT"] = safe_suite + os.sep
        else:
            iv_cand = os.path.join(bin_dir, f"iverilog{exe_ext}")
            if not iverilog_cfg and os.path.isfile(iv_cand):
                iverilog_raw = iv_cand
            vvp_cand = os.path.join(bin_dir, f"vvp{exe_ext}")
            if not vvp_cfg and os.path.isfile(vvp_cand):
                vvp_raw = vvp_cand
            lib_dir = os.path.join(suite_root, "lib")
            extra = [bin_dir] + ([lib_dir] if (os.name == "nt" and os.path.isdir(lib_dir)) else [])
            proc_env["PATH"] = os.pathsep.join(extra + [proc_env.get("PATH", "")])

    if not os.path.isfile(iverilog_raw):
        w_iv = shutil.which(iverilog_raw, path=proc_env.get("PATH", ""))
        if w_iv:
            iverilog_raw = w_iv
    if not os.path.isfile(vvp_raw):
        w_vvp = shutil.which(vvp_raw, path=proc_env.get("PATH", ""))
        if w_vvp:
            vvp_raw = w_vvp

    def _bridge_nt_tool(tool_path: str, tag: str) -> str:
        if os.name != "nt" or not os.path.isfile(tool_path) or is_ascii(tool_path):
            return tool_path
        t_dir = os.path.dirname(os.path.abspath(tool_path))
        t_parent = os.path.dirname(t_dir)
        # Preserve sibling ../lib (needed by iverilog for ../lib/ivl) when tool lives in .../bin
        if os.path.basename(t_dir).lower() == "bin" and os.path.isdir(os.path.join(t_parent, "lib")):
            safe_root = ensure_windows_junction(t_parent, f"{tag}_root")
            return os.path.join(safe_root, "bin", os.path.basename(tool_path))
        safe_dir = ensure_windows_junction(t_dir, tag)
        return os.path.join(safe_dir, os.path.basename(tool_path))

    iverilog_raw = _bridge_nt_tool(iverilog_raw, "iv_bin")
    vvp_raw = _bridge_nt_tool(vvp_raw, "vvp_bin")

    tc = EDAToolchain(
        yosys_bin=yosys_raw,
        iverilog_bin=iverilog_raw,
        vvp_bin=vvp_raw,
        lib_file=lib_raw,
        env_vars=proc_env,
    )
    if tools_env_path is None:
        _CACHED_TOOLCHAIN = tc
    return tc
