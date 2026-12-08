---
name: swarm
description: "Fan out N parallel workers, drain them, and return one report. Use for /swarm, 'swarm this', or parallel coverage, races, gauntlets, and exploration."
disable-model-invocation: true
---

# Swarm

## Start

Open a todolist with one entry per phase before launching anything.

1. Frame
2. Fan out
3. Aggregate
4. Report

## Phase A: Frame

1. State the done predicate and the artifact or report the swarm must return.
2. Choose the shape. Partition into slices, race N workers on identical briefs, or mix both. For a race or mixed shape, declare `first pass`, `rank all`, or `best-of` before spawning.
3. Pick the worker model from the `swarm workers` line in `~/.agents/pstack-models.md` (symlinked to `~/.claude/rules/pstack-models.md`), formatted as `<provider>:<model>:<effort>` (if missing, run `/setup-pstack` or omit `--provider`/`--model` to use the project default; for design/UI tasks, follow the `design, ui, animation` role in `~/.agents/pstack-models.md`). For a model race, name each arm's `<provider>:<model>:<effort>` up front.
4. Give each worker its own writable output or managed git worktree when it writes. When workers verify or measure commits, each brief names the exact SHAs. A measurement brief also names the method (sample count, what one sample is, order). The worker records both in its result.

## Phase B: Fan out

Spawn all N workers in parallel as BB threads via `bb thread spawn --project <id> --provider <provider> --model <model> [--reasoning-level <effort>] [--machine <host>] --prompt-file <path>` (omit `--reasoning-level` for providers like `acp-devin`). Default ephemeral compute workers to `--machine dahj.cs.purdue.edu` or `--machine soji.cs.purdue.edu` (keep checkouts/scratch in `/dev/shm/dnirmal/`; never put credentials on Purdue machines). Route workers to `--machine Macbook` or `--machine doji` only when they need local GUI/Cua, Helium Browse, iPhone, or Executor access. Drain spawned threads with `bb thread wait <thread-id>`. Same-vendor read-only slices may use native subagents when isolation is not needed.

Every brief stands alone. Include the goal, scope, exact slice or race arm, how to verify, and what to report. Reports use `PASS`, `ISSUES`, or `BLOCKED` with evidence. A worker that can prove a defect reports `ISSUES` and lists every issue it can prove, not only the first.

If a worker drops out, proceed with N-1 and note it.

## Phase C: Aggregate

Read the terminal results. Drop a result that does not record the SHAs and method its brief names, and respawn that worker once. After a second miss, record a gap. A gap does not count as a pass. For coverage, every required slice needs a result. For a race, apply the selection rule declared up front. Use first pass, rank all, or best-of. Do not paste raw worker dumps.

## Phase D: Report

Return one consolidated in-chat report with a result table, issue one-liners, gaps or dropouts, and the race rule when used.
