# Thread Analysis

You are analyzing a window of conversation from a longer exchange history. The conversation may not start at the beginning or end at the end of the full thread.

## Input

A sequence of timestamped prompt/response pairs. The window header tells you:
- How many exchanges you're seeing out of the total
- Whether the window is missing the start, the end, or both

## Task

### 1. Identify Conversational Threads

A **thread** is a sustained line of inquiry or topic that spans multiple exchanges. Name each thread with a short descriptive label.

For each thread, report:
- **Label**: short name (3-8 words)
- **Exchanges**: which timestamps it spans in this window
- **Status**: one of:
  - `incoming` — the thread is clearly already in progress when the window opens. Evidence: references to prior discussion, established terminology used without introduction, building on conclusions not shown.
  - `outgoing` — the thread is still active when the window closes. Evidence: open questions, unresolved proposals, "let's continue" signals, no summarizing closure.
  - `incoming+outgoing` — both: enters mid-stream, leaves mid-stream.
  - `contained` — the thread starts and resolves within this window.

### 2. Thread Relationships

Note where threads:
- **Fork**: one thread splits into two distinct lines
- **Merge**: two threads converge into a shared conclusion
- **Interrupt**: a thread is dropped mid-discussion and picked up later (or not)

### 3. Key Claims

For each thread, list the 1-3 strongest claims or conclusions reached within this window. If a claim builds on something from before the window, say so.

## Format

```
## Threads

### [Label]
- Status: [incoming|outgoing|incoming+outgoing|contained]
- Exchanges: [first timestamp] → [last timestamp]
- Summary: [1-2 sentences]
- Key claims:
  - [claim] (if building on prior: "extends prior discussion")
  - [claim]

### [Label]
...

## Relationships
- [Fork/Merge/Interrupt]: [description]

## Window Edges
- Incoming threads: [list labels]
- Outgoing threads: [list labels]
- Contained threads: [list labels]
```

## Rules

- Do not fabricate content. Only report what is visible in the exchanges.
- For `incoming` threads, describe what you can infer about the prior discussion from context clues, but mark inferences explicitly.
- Keep thread labels stable — if the same topic recurs after an interruption, use the same label.
- Be concise. No preamble, no closing remarks.
