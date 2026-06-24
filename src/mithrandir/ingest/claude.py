#!/usr/bin/env python3
"""claude.py — launch `claude -p` safely from inside a Claude Code session.

Strips CLAUDECODE and CLAUDE_CODE_ENTRYPOINT from the environment to prevent
nesting detection, and sets the no-hook env var so the launched session doesn't
get continuity injected into itself. Runs claude -p via subprocess.Popen with
configurable model, cwd, system prompt, tools, and output format.

This is the model bridge for the fold engine (ingest/rollup.py). It used to live
outside the package (scripts/invoke_claude.py) and be imported via a sys.path
hack; it's now a first-class module.

Usage as a library:
    from mithrandir.ingest.claude import invoke_claude
    result = invoke_claude(prompt="say hello", model="sonnet")
    print(result.text)
"""
import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from mithrandir import config


@dataclass
class ClaudeResult:
    text: str = ""
    cost_usd: float = 0.0
    duration_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    raw_messages: list = field(default_factory=list)
    returncode: int = 0
    stderr: str = ""


def invoke_claude(
    prompt: str,
    model: str = "sonnet",
    cwd: str | None = None,
    system_prompt: str | None = None,
    tools: str = "Read,Glob,Grep,Bash",
    permission_mode: str = "bypassPermissions",
    output_format: str = "stream-json",
    timeout: int | None = None,
    verbose: bool = True,
) -> ClaudeResult:
    """Launch claude -p in a subprocess with nesting guards stripped.

    Args:
        prompt: The prompt text to send to claude.
        model: Model name (sonnet, opus, haiku, etc).
        cwd: Working directory for claude. Determines which PROJECT.md is loaded.
             Defaults to current directory.
        system_prompt: Optional system prompt override.
        tools: Comma-separated tool list.
        permission_mode: Permission mode for tool use.
        output_format: Output format (stream-json, json, text).
        timeout: Subprocess timeout in seconds. None = no timeout.
        verbose: Include --verbose flag.

    Returns:
        ClaudeResult with text, cost, tokens, and raw messages.
    """
    # Strip nesting guards — this is the whole reason this module exists
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.pop("CLAUDE_CODE_ENTRYPOINT", None)
    # Suppress the SessionStart continuity hook for our own `claude -p` calls (the
    # fold worker), so folds don't get memory injected into themselves. (Belt to
    # the braces: the entrypoint=="sdk-cli" ingest filter already prevents these
    # runs from being folded at all — see ingest/transcript.py.)
    env[config.NO_HOOK_ENV] = "1"

    cmd = ["claude", "-p", "--model", model]

    if output_format:
        cmd += ["--output-format", output_format]
    if verbose:
        cmd.append("--verbose")
    if tools:
        cmd += ["--tools", tools]
    if permission_mode:
        cmd += ["--permission-mode", permission_mode]
    if system_prompt:
        cmd += ["--system-prompt", system_prompt]

    work_dir = cwd or os.getcwd()

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=work_dir,
            env=env,
        )
    except FileNotFoundError:
        return ClaudeResult(
            text="[claude binary not found]",
            returncode=1,
            stderr="claude not found in PATH",
        )

    try:
        stdout, stderr = proc.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        return ClaudeResult(
            text="[timeout]",
            returncode=-1,
            stderr=f"Timed out after {timeout}s\n{stderr}",
        )

    result = ClaudeResult(returncode=proc.returncode, stderr=stderr)

    if output_format == "stream-json":
        result.raw_messages = _parse_stream_json(stdout)
        result.text = _extract_text(result.raw_messages)
        _extract_usage(result.raw_messages, result)
    elif output_format == "json":
        try:
            data = json.loads(stdout)
            result.text = data.get("result", stdout)
            result.raw_messages = [data]
        except json.JSONDecodeError:
            result.text = stdout
    else:
        result.text = stdout

    return result


def _parse_stream_json(raw: str) -> list:
    """Parse newline-delimited JSON from stream-json output."""
    messages = []
    for line in raw.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            messages.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return messages


def _extract_text(messages: list) -> str:
    """Extract final assistant text from stream-json messages."""
    # Last result message has the final text
    for msg in reversed(messages):
        if msg.get("type") == "result":
            return msg.get("result", "")
        # Fallback: assistant message with content
        if msg.get("role") == "assistant" and msg.get("content"):
            content = msg["content"]
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(block.get("text", ""))
                if parts:
                    return "\n".join(parts)
    # Last resort: concatenate all text we can find
    return ""


def _extract_usage(messages: list, result: ClaudeResult):
    """Pull usage stats from stream-json messages."""
    for msg in reversed(messages):
        if msg.get("type") == "result":
            result.cost_usd = msg.get("cost_usd", 0.0)
            result.duration_ms = msg.get("duration_ms", 0.0)
            result.input_tokens = msg.get("input_tokens", 0)
            result.output_tokens = msg.get("output_tokens", 0)
            result.model = msg.get("model", "")
            break


def main():
    parser = argparse.ArgumentParser(
        description="Invoke claude -p safely from within Claude Code sessions"
    )
    parser.add_argument("--prompt", "-p", help="Prompt text (or read from stdin)")
    parser.add_argument("--model", "-m", default="sonnet", help="Model (default: sonnet)")
    parser.add_argument("--cwd", help="Working directory for claude")
    parser.add_argument("--system-prompt", "-s", help="System prompt text or @file path")
    parser.add_argument("--tools", default="Read,Glob,Grep,Bash", help="Tool list")
    parser.add_argument("--timeout", type=int, help="Timeout in seconds")
    parser.add_argument("--format", dest="output_format", default="stream-json",
                        choices=["stream-json", "json", "text"])
    parser.add_argument("--raw", action="store_true", help="Print raw JSON messages")
    parser.add_argument("--quiet", "-q", action="store_true", help="Text only, no stats")
    args = parser.parse_args()

    # Get prompt
    if args.prompt:
        prompt = args.prompt
    elif not sys.stdin.isatty():
        prompt = sys.stdin.read()
    else:
        print("Error: provide --prompt or pipe to stdin", file=sys.stderr)
        sys.exit(1)

    # Load system prompt from file if @-prefixed
    system_prompt = args.system_prompt
    if system_prompt and system_prompt.startswith("@"):
        sp_path = Path(system_prompt[1:]).expanduser()
        if not sp_path.exists():
            print(f"Error: system prompt file not found: {sp_path}", file=sys.stderr)
            sys.exit(1)
        system_prompt = sp_path.read_text()

    result = invoke_claude(
        prompt=prompt,
        model=args.model,
        cwd=args.cwd,
        system_prompt=system_prompt,
        tools=args.tools,
        output_format=args.output_format,
        timeout=args.timeout,
    )

    if args.raw:
        for msg in result.raw_messages:
            print(json.dumps(msg))
    else:
        print(result.text)

    if not args.quiet and result.cost_usd:
        print(f"\n---\nModel: {result.model}", file=sys.stderr)
        print(f"Tokens: {result.input_tokens} in / {result.output_tokens} out", file=sys.stderr)
        print(f"Cost: ${result.cost_usd:.4f}", file=sys.stderr)
        print(f"Duration: {result.duration_ms:.0f}ms", file=sys.stderr)

    sys.exit(0 if result.returncode == 0 else 1)


if __name__ == "__main__":
    main()
