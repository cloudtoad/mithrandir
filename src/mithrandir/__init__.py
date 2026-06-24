"""mithrandir — background conversational memory for Claude Code.

Ingests the claude binary's own session transcripts into a SQLite store, folds
them into incremental thread + cognition rollups, and surfaces that memory to any
Claude Code session via an MCP server (pull) and a SessionStart hook (push).
"""

__version__ = "0.1.0"
