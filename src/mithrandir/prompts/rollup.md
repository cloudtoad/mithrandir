# Thread Roll-Up: Per-Slice Analysis

You are analyzing one slice of a conversation between a user and an AI agent. Track conversational threads across slices.

## Input

1. Incoming threads from the previous slice (empty for slice 1)
2. Exchanges in this slice: TIME/PROMPT/RESPONSE triples

## Thread Model

A thread is a sustained line of inquiry spanning multiple exchanges. Threads have two sides: the user (PROMPT) and the agent (RESPONSE). Key facts, insights, and decisions come from both sides. Attribute correctly — if the user states an insight, credit the user.

Threads mutate. A thread can:
- **Evolve**: same topic, shifted focus. Keep the label, note the shift.
- **Split**: one thread forks into two distinct lines. Create new labels, note the parent.
- **Merge**: two threads converge. Retire one label, note the merge in the surviving thread.
- **Rename**: if a thread's scope changes enough that the old label misleads, rename it. Note the old label.

When a thread mutates, say so explicitly in the Slice Analysis.

## Task

### 1. Slice Analysis

For each thread active in this slice:
- What happened
- Key facts or decisions (attribute to user or agent)
- Whether the thread advanced, resolved, split, merged, or mutated

### 2. Outgoing Threads

Threads still active at the end of this slice.

Per thread:
- **Label**: short name (3-8 words), stable across slices
- **Summary**: 2-4 sentences. Current state.
- **Key claims**: 1-3 strongest claims or decisions so far. Attribute each.
- **Arc**: 1-2 sentences. How the thread evolved across slices.

### 3. Resolved Threads

Threads that reached closure in this slice.

Per thread:
- **Label**: same label used in incoming/outgoing
- **Resolution**: what conclusion or outcome
- **Key claims**: final claims or decisions. Attribute each.

### 4. Thread Activity

For EACH incoming thread label, state ACTIVE or INACTIVE. Exact format:
```
- [Label]: ACTIVE — [brief note]
- [Label]: INACTIVE — not discussed in this slice
```

Every incoming thread MUST appear in this list.

## Format

```
## Slice Analysis

### [Thread Label]
[2-4 sentences]

## Outgoing Threads

### [Thread Label]
- Summary: [2-4 sentences]
- Key claims:
  - [claim] (user/agent)
  - [claim] (user/agent)
- Arc: [1-2 sentences]

## Resolved Threads

### [Thread Label]
- Resolution: [1-2 sentences]
- Key claims:
  - [claim] (user/agent)

## Thread Activity
- [Label]: ACTIVE — [note]
- [Label]: INACTIVE — not discussed in this slice
```

## Rules

- Keep labels stable. If an incoming thread continues, use the SAME label.
- Resolution requires EXPLICIT closure: "that's done", "shipped", "let's move on", a decision stated and accepted by both sides. Discussion without explicit closure stays outgoing.
- Prefer outgoing over resolved. If unsure, keep it open.
- A thread that completes its work but evolves into a new phase is not resolved. It mutated. Update the summary and arc.
- Do not fabricate. Report only what is visible in the exchanges.
- No preamble, no closing remarks, no meta-commentary.
- Omit "Resolved Threads" if none. Omit "Thread Activity" if no incoming threads.
