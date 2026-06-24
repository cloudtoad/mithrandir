"""
tokens.py — Token counting and context budget management.

Provides count_tokens() for pre-send estimation and MODEL_LIMITS for
context window awareness. Uses tiktoken cl100k_base as a Claude
approximation (~5% variance from actual Claude tokenizer).

Actual post-send token counts come from UsageStats (parsed from
claude's stream-json result message). This module is for *estimation*
— "will this fit?" decisions before sending.
"""

import os

# Lazy-load tiktoken encoder (heavy import, ~50ms)
_encoder = None


def _get_encoder():
    global _encoder
    if _encoder is None:
        try:
            import io, sys
            import tiktoken
            # Suppress download progress at both Python and fd level to avoid
            # corrupting the curses display (fd-level catches C/native writes too)
            devnull = open(os.devnull, 'w')
            old_out, old_err = sys.stdout, sys.stderr
            old_out_fd = os.dup(1)
            old_err_fd = os.dup(2)
            os.dup2(devnull.fileno(), 1)
            os.dup2(devnull.fileno(), 2)
            sys.stdout = sys.stderr = devnull
            try:
                _encoder = tiktoken.get_encoding("cl100k_base")
            finally:
                os.dup2(old_out_fd, 1)
                os.dup2(old_err_fd, 2)
                os.close(old_out_fd)
                os.close(old_err_fd)
                sys.stdout, sys.stderr = old_out, old_err
                devnull.close()
        except ImportError:
            _encoder = False  # sentinel: tiktoken not available
    return _encoder if _encoder else None


def count_tokens(text: str, model: str = "claude") -> int:
    """Count tokens in text. Returns token count or character-based estimate.

    Uses tiktoken cl100k_base for Claude models (~5% variance).
    Falls back to len(text) // 4 if tiktoken unavailable.
    """
    if not text:
        return 0
    enc = _get_encoder()
    if enc:
        return len(enc.encode(text))
    # Fallback: ~4 chars per token for English prose
    return len(text) // 4


# ---------------------------------------------------------------------------
# Model limits — context windows and output caps
# ---------------------------------------------------------------------------

MODEL_LIMITS = {
    # Claude models (via claude CLI)
    "opus":         {"context": 200_000, "max_output": 32_000},
    "sonnet":       {"context": 200_000, "max_output": 64_000},
    "haiku":        {"context": 200_000, "max_output": 16_000},
    # Qwen (local llama-server)
    "qwen-35b":     {"context": 131_072, "max_output": 32_000},
}

# Override via env: MAUDE_MODEL_CONTEXT, MAUDE_MODEL_MAX_OUTPUT
def get_model_limits(model: str = "sonnet") -> dict:
    """Return {context, max_output} for a model. Env vars override."""
    base = MODEL_LIMITS.get(model, MODEL_LIMITS["sonnet"])
    return {
        "context": int(os.environ.get("MAUDE_MODEL_CONTEXT", base["context"])),
        "max_output": int(os.environ.get("MAUDE_MODEL_MAX_OUTPUT", base["max_output"])),
    }


# ---------------------------------------------------------------------------
# Context budget allocation
# ---------------------------------------------------------------------------

# Budget fractions — how to split context window among components.
# These are soft targets; actual allocation is dynamic based on content.
BUDGET_FRACTIONS = {
    "system_prompt": 0.10,   # IDENTITY.md + PROJECT.md
    "vector_context": 0.30,  # retrieved memory
    "history": 0.25,         # conversation history
    "user_prompt": 0.05,     # current user message
    "output_reserve": 0.30,  # reserved for model output
}


ROLLUP_MAX_TOKENS = 8192


def allocate_budget(model: str = "sonnet") -> dict:
    """Return token budgets for each prompt component.

    Returns dict of {component: max_tokens}.
    """
    limits = get_model_limits(model)
    available = limits["context"] - limits["max_output"]
    return {k: int(available * v) for k, v in BUDGET_FRACTIONS.items()
            if k != "output_reserve"}
