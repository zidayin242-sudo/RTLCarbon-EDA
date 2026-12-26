#!/usr/bin/env python3
"""Pure-Stdlib Streaming DeepSeek / OpenAI / Anthropic / Claude-CLI Client.

Uses SSE streaming (`stream=True`) by default on OpenAI/DeepSeek endpoints to:
1. Prevent silent TCP/NAT idle-socket hangs during reasoning bursts;
2. Display live real-time character/token progress in the terminal;
3. Cap `max_tokens` to keep token cost (S_token) and wall-clock time (S_runtime) minimal.
"""

import http.client
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Tuple

from .env import PROJECT_ROOT, load_kv_file
from .session import estimate_tokens

PLACEHOLDERS = ("your-api-key", "your_api_key", "placeholder", "changeme", "replace-me", "todo", "xxx")


def is_placeholder(val: str) -> bool:
    if not val:
        return True
    low = val.strip().lower()
    if low in ("sk-xxxx", "sk-your-api-key"):
        return True
    return any(p in low for p in PLACEHOLDERS)


def _claude_settings_val(key: str) -> str:
    p = os.path.expanduser("~/.claude/settings.json")
    try:
        with open(p, encoding="utf-8") as fh:
            return (json.load(fh).get("env") or {}).get(key, "") or ""
    except Exception:
        return ""


def resolve_llm_config(env_file: str = "", backend_override: str = "") -> Dict[str, Any]:
    ef = env_file or os.path.join(PROJECT_ROOT, ".env")
    dotenv = load_kv_file(ef)

    raw_backend = (
        backend_override
        or dotenv.get("LLM_BACKEND")
        or os.environ.get("LLM_BACKEND")
        or "custom"
    ).strip().lower()

    key = (
        dotenv.get("LLM_API_KEY")
        or os.environ.get("LLM_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    key_source = ".env:LLM_API_KEY"
    if is_placeholder(key) and raw_backend == "claude-cli":
        key = (os.environ.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
        key_source = "env:ANTHROPIC_AUTH_TOKEN"
    if is_placeholder(key) and raw_backend == "claude-cli":
        key = _claude_settings_val("ANTHROPIC_AUTH_TOKEN").strip()
        key_source = "~/.claude/settings.json"
    if is_placeholder(key):
        key = ""
        key_source = "(unset)"

    base = (
        dotenv.get("LLM_BASE_URL")
        or os.environ.get("LLM_BASE_URL")
        or os.environ.get("DEEPSEEK_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or os.environ.get("ANTHROPIC_BASE_URL")
        or _claude_settings_val("ANTHROPIC_BASE_URL")
        or "https://api.deepseek.com"
    ).strip().rstrip("/")
    if is_placeholder(base):
        base = "https://api.deepseek.com"

    model = (
        dotenv.get("LLM_MODEL")
        or os.environ.get("LLM_MODEL")
        or os.environ.get("DEEPSEEK_MODEL")
        or os.environ.get("ANTHROPIC_MODEL")
        or _claude_settings_val("ANTHROPIC_MODEL")
        or "deepseek-flash"
    ).strip()
    if is_placeholder(model):
        model = "deepseek-flash"

    protocol = raw_backend
    if raw_backend == "custom":
        protocol = "anthropic" if "/anthropic" in base else "openai"

    return {
        "backend": raw_backend,
        "protocol": protocol,
        "key": key,
        "key_source": key_source,
        "base": base,
        "model": model,
        "timeout": max(1, int(dotenv.get("LLM_TIMEOUT", os.environ.get("LLM_TIMEOUT", "45")))),
        "thinking_timeout": max(30, int(dotenv.get("LLM_THINKING_TIMEOUT", os.environ.get("LLM_THINKING_TIMEOUT", "360")))),
        "max_tokens": max(1, int(dotenv.get("LLM_MAX_TOKENS", os.environ.get("LLM_MAX_TOKENS", "3072")))),
        "thinking_max_tokens": max(4096, int(dotenv.get("LLM_THINKING_MAX_TOKENS", os.environ.get("LLM_THINKING_MAX_TOKENS", "49152")))),
        "token_budget": max(1, int(dotenv.get("LLM_TOKEN_BUDGET", os.environ.get("LLM_TOKEN_BUDGET", "75000")))),
        "batch_token_budget": max(1, int(dotenv.get("LLM_BATCH_TOKEN_BUDGET", os.environ.get("LLM_BATCH_TOKEN_BUDGET", "480000")))),
        "case_timeout": max(1, int(dotenv.get("LLM_CASE_TIMEOUT", os.environ.get("LLM_CASE_TIMEOUT", "540")))),
        "enable_thinking": dotenv.get("LLM_ENABLE_THINKING", os.environ.get("LLM_ENABLE_THINKING", "false")).lower() in ("true", "1", "yes"),
        "adaptive_thinking": dotenv.get("LLM_ADAPTIVE_THINKING", os.environ.get("LLM_ADAPTIVE_THINKING", "true")).lower() not in ("false", "0", "no"),
        "local_search": dotenv.get("RTL_LOCAL_SEARCH", os.environ.get("RTL_LOCAL_SEARCH", "true")).lower() not in ("false", "0", "no"),
        "reasoning_effort": dotenv.get("LLM_REASONING_EFFORT", "low"),
    }


# Static, cache-friendly system contract (~260 tokens >= 4x DeepSeek 64-token KV-cache blocks).
# Shared verbatim across all cases and rounds so DeepSeek prefix caching hits across both rounds and cases.
SYSTEM_PROMPT = (
    "You are an expert ASIC RTL synthesis optimizer targeting Yosys + ABC (Nangate45).\n"
    "Mandatory invariants:\n"
    "1. Preserve ALL top-level module names, port names, directions, bit-widths, and default parameter values.\n"
    "2. Preserve exact cycle-accurate behavior, pipeline latency, reset/enable semantics, and explicit observable X values; infer zero latches.\n"
    "3. Both Official and Full-ASIC (flattened) area and LTP must be <= baseline; prioritize area (0.5) then LTP (0.3), achieving real net reduction.\n"
    "4. Verilog-1995 safety: when factoring helper wires out of a combinational always @(a,b) block, ALWAYS change it to always @(*) to avoid incomplete-sensitivity X bugs.\n"
    "5. Sequential safety: never add reset assignments to registers the baseline left unreset (preserves explicit X), and avoid hoisting Rst/EN/control checks into external wires that can race with testbench stimulus at posedge clk.\n"
    "6. Make ONE genuine architectural or algebraic improvement (never copy baseline unchanged, never do wire-only extraction, formatting-only edits, or old==new edits).\n"
    "Output format:\n"
    "- Before code, you may write 2-3 brief Plan: lines (<=60 words) checking critical-path depth and exact equivalence.\n"
    "- For localized <=10-line edits: return JSON {\"strategy\":\"short name\",\"edits\":[{\"old\":\"exact unique text from Editable reference\",\"new\":\"distinct replacement\"}]}. Never copy >10 lines into \"old\".\n"
    "- For structural/architectural rewrites (recommended for >=10 lines): return Strategy: <short name> followed by ONE complete ```verilog block containing all required modules.\n"
    "- If no distinct useful idea remains, return ONLY: NO_CHANGE"
)


class BudgetExhausted(RuntimeError):
    pass


class LLMRequestError(RuntimeError):
    def __init__(self, message, prompt_tokens=0, completion_tokens=0, usage=None):
        super().__init__(message)
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.usage = usage or {}


def _http_post_json(url, payload, headers, timeout):
    # No automatic replay: an ambiguous network failure can still be billed.
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def _is_pre_stream_transient(exc: Exception) -> bool:
    """True only for unambiguous server/network refusal before any SSE token arrived."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (429, 500, 502, 503, 504)
    return isinstance(
        exc,
        (
            urllib.error.URLError,
            ConnectionError,
            ssl.SSLError,
            http.client.HTTPException,
        ),
    )


def _http_stream_openai(url, payload, headers, chunk_timeout, max_wall_sec=45.0, metadata=None):
    """Consume a single request; retry only unambiguous pre-stream gateway errors (0 SSE events)."""
    stream_payload = dict(payload, stream=True, stream_options={'include_usage': True})
    body_bytes = json.dumps(stream_payload).encode('utf-8')
    details = metadata if metadata is not None else {}
    start = time.perf_counter()
    last_print = start
    max_attempts = 3

    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method='POST')
        content_parts, reasoning_parts = [], []
        pt = ct = 0
        finish = None
        completed = False
        usage_seen = False
        any_sse_event = False
        try:
            rem_wall = max(1.0, max_wall_sec - (time.perf_counter() - start))
            with urllib.request.urlopen(req, timeout=min(chunk_timeout, rem_wall)) as response:
                for raw_line in response:
                    if time.perf_counter() - start > max_wall_sec:
                        raise TimeoutError(f'Generation exceeded {max_wall_sec:.0f}s')
                    line = raw_line.decode('utf-8', errors='replace').strip()
                    if not line.startswith('data:'):
                        continue
                    value = line[5:].strip()
                    if value == '[DONE]':
                        completed = True
                        break
                    event = json.loads(value)
                    any_sse_event = True
                    if event.get('error'):
                        raise RuntimeError(str(event['error'])[:200])
                    usage = event.get('usage') or {}
                    if usage:
                        usage_seen = True
                        pt = int(usage.get('prompt_tokens', pt))
                        ct = int(usage.get('completion_tokens', ct))
                        details['reasoning_tokens'] = int((usage.get('completion_tokens_details') or {}).get('reasoning_tokens', 0))
                        details['cached_prompt_tokens'] = int(usage.get('prompt_cache_hit_tokens') or (usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0))
                    for choice in event.get('choices') or []:
                        if choice.get('index', 0) != 0:
                            continue
                        delta = choice.get('delta') or {}
                        if delta.get('content'):
                            content_parts.append(delta['content'])
                        if delta.get('reasoning_content'):
                            reasoning_parts.append(delta['reasoning_content'])
                        if choice.get('finish_reason'):
                            finish = choice['finish_reason']
                    now = time.perf_counter()
                    if now - last_print > 1:
                        last_print = now
                        sys.stderr.write(f'\r  -> 接收模型输出 {now-start:.1f}s / 上限 {payload["max_tokens"]} tokens   ')
                        sys.stderr.flush()
            if not completed or finish not in ('stop', 'end_turn'):
                raise RuntimeError(f'Incomplete model response (finish_reason={finish}, done={completed})')
            text = ''.join(content_parts)
            if not text.strip():
                raise RuntimeError('Empty model response')
            details['finish_reason'] = finish
            details['usage_source'] = 'provider' if usage_seen else 'estimated'
            if not usage_seen:
                pt = estimate_tokens(SYSTEM_PROMPT + payload['messages'][-1]['content'])
                ct = estimate_tokens(text + ''.join(reasoning_parts))
            if last_print != start:
                sys.stderr.write('\n')
                sys.stderr.flush()
            return text, pt, ct
        except Exception as exc:
            # Retry ONLY unambiguous pre-stream gateway/connection errors before any SSE event arrived.
            if not any_sse_event and attempt < max_attempts and _is_pre_stream_transient(exc):
                backoff = min(1.5 * attempt, max(0.0, max_wall_sec - (time.perf_counter() - start) - 2.0))
                if backoff > 0.2:
                    sys.stderr.write(f'\n  -> 网关瞬时断开({type(exc).__name__})，{backoff:.1f}s 后重试 ({attempt}/{max_attempts - 1})...\n')
                    sys.stderr.flush()
                    time.sleep(backoff)
                    continue
            details['error'] = str(exc)[:200]
            # Unambiguous pre-stream HTTP/connection refusal (0 SSE events received) bills 0 tokens.
            if not any_sse_event and not usage_seen and isinstance(
                exc,
                (
                    urllib.error.HTTPError,
                    urllib.error.URLError,
                    ConnectionError,
                    ssl.SSLError,
                    http.client.HTTPException,
                ),
            ):
                details['usage_source'] = 'pre_stream_error'
                details['finish_reason'] = 'connection_error'
                pt, ct = 0, 0
            else:
                # Preserve known usage. Otherwise reserve the entire requested output cap;
                # missing terminal usage on an active stream cannot be represented as zero cost.
                details['usage_source'] = 'provider' if usage_seen else 'reserved_unknown'
                details['finish_reason'] = finish or 'interrupted'
                if not usage_seen:
                    pt = estimate_tokens(SYSTEM_PROMPT + payload['messages'][-1]['content'])
                    ct = int(payload['max_tokens'])
            if last_print != start:
                sys.stderr.write('\n')
                sys.stderr.flush()
            raise LLMRequestError(str(exc)[:250], pt, ct, dict(details)) from exc


class BudgetedLLM:
    """Per-case guard, including failed/unknown-cost requests in the budget."""
    def __init__(self, cfg):
        self.cfg = dict(cfg)
        self.used_tokens = 0
        self.started = time.perf_counter()
        self.last_call_info = None
        self.local_search = cfg.get('local_search', True)
        self.next_temperature = None

    def __call__(self, prompt, thinking=False):
        self.last_call_info = None
        remaining_sec = self.cfg.get('case_timeout', 540) - (time.perf_counter() - self.started)
        # Conservative upper bound for byte-BPE tokenizers on punctuation-heavy Verilog
        # (measured DeepSeek density is 0.31-0.44 tokens/byte; 0.55x + 128 leaves ~1.5x safety
        # margin without blocking valid repair rounds).
        raw_bytes = len((SYSTEM_PROMPT + prompt).encode("utf-8"))
        estimated_input = max(estimate_tokens(SYSTEM_PROMPT + prompt), (raw_bytes * 55 + 99) // 100) + 128
        available = self.cfg.get('token_budget', 75000) - self.used_tokens - estimated_input
        # Never send a request too small to produce a useful edit or complete module.
        if available < 256 or remaining_sec < 2:
            raise BudgetExhausted('Token/time budget reached; preserved best verified RTL')
        request_cfg = dict(self.cfg)
        request_cfg['_last_usage'] = {}
        if self.next_temperature is not None:
            request_cfg['temperature'] = self.next_temperature
            self.next_temperature = None
        # Escalate to thinking ONLY if explicitly enabled via --thinking, OR on an unsolved
        # escalation round when adaptive_thinking is enabled AND remaining headroom >= 16384
        # (prevents finish_reason=length truncations inside deepseek-flash reasoning_content).
        adaptive_used = (
            not self.cfg.get('enable_thinking', False)
            and bool(thinking)
            and bool(self.cfg.get('adaptive_thinking', False))
            and available >= 16384
        )
        use_thinking = bool(self.cfg.get('enable_thinking', False)) or adaptive_used
        if use_thinking:
            think_cap = min(self.cfg.get('thinking_max_tokens', 49152), 65536)
            request_cfg['max_tokens'] = min(think_cap, available)
            request_cfg['timeout'] = min(self.cfg.get('thinking_timeout', 360), remaining_sec)
        else:
            request_cfg['max_tokens'] = min(self.cfg.get('max_tokens', 3072), 4096, available)
            request_cfg['timeout'] = min(self.cfg.get('timeout', 45), remaining_sec)
        start = time.perf_counter()
        try:
            result = call_standalone_llm(prompt, request_cfg, enable_thinking=use_thinking)
            text, pt, ct, seconds = result
            meta = request_cfg['_last_usage']
            if meta.get('usage_source') == 'estimated':
                # A successful response with no terminal usage is still not free.
                pt, ct = estimated_input, request_cfg['max_tokens']
                meta = dict(meta, usage_source='reserved_unknown')
            self.last_call_info = dict(meta, prompt_tokens=pt,
                                       completion_tokens=ct, llm_sec=seconds,
                                       adaptive_thinking=adaptive_used)
            self.used_tokens += pt + ct
            return text, pt, ct, seconds
        except Exception as exc:
            known = isinstance(exc, LLMRequestError)
            pt = exc.prompt_tokens if known else estimated_input
            ct = exc.completion_tokens if known else request_cfg['max_tokens']
            meta = dict(exc.usage) if known else {'usage_source': 'reserved_unknown'}
            meta.setdefault('error', str(exc)[:200])
            if meta.get('usage_source') not in ('provider', 'pre_stream_error'):
                pt, ct = estimated_input, request_cfg['max_tokens']
                meta = dict(meta, usage_source='reserved_unknown')
            self.last_call_info = dict(meta, prompt_tokens=pt, completion_tokens=ct,
                                      llm_sec=round(time.perf_counter() - start, 3), failed=True)
            self.used_tokens += pt + ct
            raise


def call_standalone_llm(prompt: str, cfg: Dict[str, Any], enable_thinking: bool = False) -> Tuple[str, int, int, float]:
    """Call DeepSeek / OpenAI / Anthropic / Claude-CLI; return (text, prompt_tokens, completion_tokens, sec)."""
    protocol = cfg.get("protocol") or cfg.get("backend") or "openai"
    t0 = time.perf_counter()

    if protocol == "claude-cli":
        env = os.environ.copy()
        for m in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
            env.pop(m, None)
        if cfg.get("key"):
            env["ANTHROPIC_AUTH_TOKEN"] = cfg["key"]
        if cfg.get("base"):
            b = cfg["base"][:-3] if cfg["base"].endswith("/v1") else cfg["base"]
            env["ANTHROPIC_BASE_URL"] = b
        cmd = ["claude", "-p", prompt, "--output-format", "text", "--tools", "", "--disable-slash-commands", "--no-session-persistence"]
        if cfg.get("model"):
            cmd[3:3] = ["--model", cfg["model"]]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=cfg.get("timeout", 180))
        if p.returncode != 0:
            raise RuntimeError(f"claude -p failed ({p.returncode}): {(p.stderr or '')[:300]}")
        txt = p.stdout or ""
        return txt, estimate_tokens(prompt), estimate_tokens(txt), round(time.perf_counter() - t0, 3)

    if not cfg.get("key"):
        raise RuntimeError(
            "未检测到有效的 LLM_API_KEY！请先在项目根目录 `.env` 文件中将 `LLM_API_KEY=sk-your-api-key` 替换为真实的 DeepSeek API Key。"
        )

    if protocol == "anthropic":
        url = cfg["base"] + ("/messages" if cfg["base"].endswith("/v1") else "/v1/messages")
        eff_max = (
            min(cfg.get("max_tokens", 49152), 65536)
            if enable_thinking
            else min(cfg.get("max_tokens", 3072), 4096)
        )
        payload = {
            "model": cfg["model"],
            "system": SYSTEM_PROMPT,
            "max_tokens": eff_max,
            "temperature": float(cfg.get("temperature", 0.2)),
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {
            "x-api-key": cfg["key"],
            "Authorization": f"Bearer {cfg['key']}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
            "User-Agent": "RTLCarbon/1.0",
        }
        body = _http_post_json(url, payload, headers, cfg.get("timeout", 90))
        blocks = body.get("content") or []
        txt = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = body.get("usage") or {}
        pt = int(usage.get("input_tokens") or estimate_tokens(SYSTEM_PROMPT + prompt))
        ct = int(usage.get("output_tokens") or estimate_tokens(txt))
        cfg["_last_usage"] = {"usage_source": "provider" if usage else "estimated"}
        if body.get("stop_reason") == "max_tokens":
            raise LLMRequestError("Anthropic response truncated", pt, ct, cfg["_last_usage"])
        return txt, pt, ct, round(time.perf_counter() - t0, 3)

    # Default: DeepSeek / OpenAI SSE streaming `/chat/completions`
    base = cfg["base"].rstrip("/")
    if base.endswith("/chat/completions"):
        url = base
    elif "deepseek.com" in base or base.endswith("/v1"):
        url = base + "/chat/completions"
    else:
        url = base + "/v1/chat/completions"

    eff_max_tokens = (
        min(cfg.get("max_tokens", 49152), 65536)
        if enable_thinking
        else min(cfg.get("max_tokens", 3072), 4096)
    )
    payload: Dict[str, Any] = {
        "model": cfg["model"],
        "temperature": float(cfg.get("temperature", 0.2)),
        "max_tokens": eff_max_tokens,
        "messages": [
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            },
            {"role": "user", "content": prompt},
        ],
    }
    if "deepseek.com" in base:
        if enable_thinking:
            payload["thinking"] = {"type": "enabled"}
            payload["reasoning_effort"] = cfg.get("reasoning_effort", "low")
        else:
            payload["thinking"] = {"type": "disabled"}
    headers = {
        "Authorization": f"Bearer {cfg['key']}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "RTLCarbon/1.0",
    }
    usage = cfg.setdefault("_last_usage", {})
    txt, pt, ct = _http_stream_openai(url, payload, headers,
                                    chunk_timeout=cfg.get("timeout", 45),
                                    max_wall_sec=cfg.get("timeout", 45), metadata=usage)
    if not pt:
        pt = estimate_tokens(SYSTEM_PROMPT + prompt)
    if not ct:
        ct = estimate_tokens(txt)
    return txt, pt, ct, round(time.perf_counter() - t0, 3)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise ValueError("Budget must be positive")
    return number


def add_efficiency_arguments(parser):
    parser.add_argument("--token-budget", type=positive_int, default=None, help="Per-case token allowance (default 75000; includes input/output and unknown-cost reservations)")
    parser.add_argument("--batch-token-budget", type=positive_int, default=None, help="Total allowance shared across public cases (default 480000)")
    parser.add_argument("--max-output-tokens", type=positive_int, default=None, help="Per-call non-thinking output cap (default 3072; hard maximum 4096)")
    parser.add_argument("--case-timeout", type=positive_int, default=None, help="Per-case time allowance before starting another model request (default 540s)")
    parser.add_argument("--thinking", action="store_true", default=None, help="Explicitly opt in to reasoning on all rounds, under the thinking output/token limits")
    parser.add_argument("--no-adaptive-thinking", action="store_true", help="Disable adaptive reasoning escalation when stuck at best_round==0")
    parser.add_argument("--no-local", action="store_true", help="Skip local preoptimization and revalidation cache")


def apply_efficiency_arguments(cfg, args):
    result = dict(cfg)
    for argument, key in (("token_budget", "token_budget"), ("batch_token_budget", "batch_token_budget"),
                          ("max_output_tokens", "max_tokens"), ("case_timeout", "case_timeout"),
                          ("thinking", "enable_thinking")):
        value = getattr(args, argument, None)
        if value is not None:
            result[key] = value
    result["max_tokens"] = min(result.get("max_tokens", 3072), 4096)
    if getattr(args, "no_adaptive_thinking", False):
        result["adaptive_thinking"] = False
    if getattr(args, "no_local", False):
        result["local_search"] = False
    return result


def allocate_case_budget(cfg, remaining_tokens, remaining_cases):
    result = dict(cfg)
    result["token_budget"] = min(cfg.get("token_budget", 75000), max(0, remaining_tokens // remaining_cases))
    return result
