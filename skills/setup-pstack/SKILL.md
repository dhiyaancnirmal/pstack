---
name: setup-pstack
description: Configure which BB providers, models, and reasoning efforts pstack uses per role. Writes ~/.agents/pstack-models.md (symlinked to ~/.claude/rules/pstack-models.md) as the single source of truth across all harnesses. Use for /setup-pstack, "configure pstack models", "pstack budget", or changing pstack's model choices.
---

# Setup pstack (BB Multi-Harness)

Write pstack's model routing table to `~/.agents/pstack-models.md` and ensure `~/.claude/rules/pstack-models.md` symlinks to it. This file is the **single source of truth** for model choices across Claude Code, Antigravity, Codex, and Devin on BB.

## Steps

### 1. Detect available BB providers and models

Run `bb provider list [--machine <host>]` and `bb provider models <provider-id> [--machine <host>]` for each enabled provider (`claude-code`, `acp-antigravity`, `codex`, `acp-devin`). Never write a `<provider>:<model>:<effort>` tuple you have not verified in BB's catalog.

### 2. Load current state

Read `~/.agents/pstack-models.md` if it exists and treat its `# budget` line, role tuples, and routing rules as the current configuration.

### 3. Review roles and confirm changes

Show the current per-role `<provider>:<model>:<effort>` table:

- `feature, refactoring`
- `bug-fix`
- `perf-issue`
- `hillclimb`
- `judgment and prose`
- `design, ui, animation`
- `qa`
- `swarm workers`
- `arena runners` (comma-separated list; one BB thread spawns per seat)
- `arena cross-judge pool` (ordered preference list; Arena picks the first entry from a different vendor than the parent when available)
- `interrogate reviewers` (comma-separated list; one BB thread spawns per adversary)

Use your structured question tool (`AskUserQuestion` / `ask_question`) to confirm which roles or efforts to change. Honor the hard caps in `~/.agents/pstack-models.md`: never enable `max` reasoning effort or capped models listed under `## Routing rules` unless the user explicitly asks for them.

### 4. Write and propagate

Overwrite `~/.agents/pstack-models.md` idempotently (preserving the `## Routing rules` and `## BB harness adapter for pstack` sections), ensure `~/.claude/rules/pstack-models.md` symlinks to it, and remind the user to sync it to other BB machines (`doji`, `dahj`/`soji`) if needed.

### 5. Optional project skills

If the active repo lacks a `verify-*` skill or formal verification skill, offer once to generate one via `/create-verification-skill` or `/create-formal-verification-skill`.
