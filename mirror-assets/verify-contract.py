#!/usr/bin/env python3
"""Verify BB CLI contracts, single-source model rules, and sync parity for pstack.

Runs offline against committed `bb --help` snapshots in
`mirror-assets/bb-help-snapshots/` (for CI and local runs without `bb`), or
with `--live` to verify snapshots and invocations against the live `bb` binary.

Usage:
  python3 mirror-assets/verify-contract.py [--root PATH] [--models-file PATH] [--live]
  python3 mirror-assets/verify-contract.py --update-snapshots [--root PATH]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

# Upstream-only Cursor skills explicitly excluded in config/agents/skills.json.
EXCLUDED_SKILLS = frozenset({"make-bot-ui"})

# Internal code subtrees under skills/ that are not agent-facing prompts
# (e.g., watch-pr matches the GitHub Bugbot login "cursor" and GraphQL cursors).
SKIP_DRIFT_SUBTREES = (
    "skills/statechart/scripts/",
    "skills/poteto-mode/scripts/watch-pr/",
)

# Package/lockfile metadata left aligned with upstream to avoid lockfile churn.
SKIP_DRIFT_FILES = frozenset({
    "skills/poteto-mode/scripts/package.json",
    "skills/poteto-mode/scripts/bun.lock",
})

BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2", ".pdf",
})

# Core BB command paths to snapshot (extended automatically with commands seen in the repo).
BASE_SNAPSHOT_COMMANDS: tuple[tuple[str, ...], ...] = (
    (),
    ("thread",),
    ("thread", "spawn"),
    ("thread", "wait"),
    ("thread", "log"),
    ("thread", "list"),
    ("thread", "show"),
    ("thread", "search"),
    ("provider",),
    ("provider", "list"),
    ("provider", "models"),
    ("automation",),
    ("browser-automation",),
)

# Canonical role names from ~/.agents/pstack-models.md when --models-file is absent (e.g. CI).
CANONICAL_MODEL_ROLES: tuple[str, ...] = (
    "feature, refactoring",
    "bug-fix",
    "perf-issue",
    "hillclimb",
    "judgment and prose",
    "design, ui, animation",
    "qa",
    "swarm workers",
    "arena runners",
    "arena cross-judge pool",
    "interrogate reviewers",
)

CODEX_POLICY_MARK = (
    "# Written by mirror-assets/codex-policy.py from disable-model-invocation in SKILL.md. Do not edit.\n"
)
CODEX_POLICY_BODY = CODEX_POLICY_MARK + "policy:\n  allow_implicit_invocation: false\n"

# (rule_id, regex, replacement hint)
CURSOR_DRIFT_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("cursor-dir", re.compile(r"\.cursor/"), "use BB paths (.bb/, .agents/, ~/.agents/)"),
    ("cursor-team-kit", re.compile(r"\bcursor-team-kit\b"), "remove Cursor plugin reference"),
    ("cursor-transcripts", re.compile(r"\bagent-transcripts\b"), "use `bb thread log`"),
    ("cursor-models-mdc", re.compile(r"pstack-models\.mdc\b"), "use `~/.agents/pstack-models.md`"),
    ("cursor-ask-question", re.compile(r"\bAskQuestion\b"), "use `AskUserQuestion` / `ask_question`"),
    ("cursor-general-purpose", re.compile(r"\bgeneralPurpose\b"), "use BB multi-harness delegation"),
    ("cursor-subagent-type", re.compile(r"\bsubagent_type\b"), "use BB multi-harness delegation"),
    ("cursor-run-in-background", re.compile(r"\brun_in_background\b"), "use `bb thread spawn` + `bb thread wait`"),
    ("cursor-cloud-base", re.compile(r"\bcloud_base_branch\b"), "use `bb thread spawn --base-branch`"),
    ("cursor-env-cloud", re.compile(r'environment:\s*["\'](?:cloud|local)["\']'), "use `bb thread spawn --machine`"),
    ("cursor-readonly-param", re.compile(r"\breadonly:\s*true\b"), "describe read-only access without Cursor Task params"),
    ("cursor-deslop", re.compile(r"(?<![A-Za-z0-9_-])/deslop\b"), "reread diff for AI slop instead of Cursor /deslop"),
    ("cursor-control-plugin", re.compile(r"\bcontrol-(?:ui|cli)\b"), "use Cua, OpenCode Browse, `bb browser-automation`, or CLI"),
    ("cursor-create-skill", re.compile(r"\bcreate-skill\b"), "use `skill-creator`"),
    ("cursor-loop", re.compile(r"(?<![A-Za-z0-9_/-])/loop\b"), "use `bb automation` or `bb thread wait <thread-id>`"),
    ("cursor-visualize", re.compile(r"(?<![A-Za-z0-9_/-])/visualize\b"), "use `inline-vis` or harness charting tool"),
    ("cursor-plugin-cmd", re.compile(r"(?<![A-Za-z0-9_/-])/(?:add-plugin|plugin\s+(?:install|marketplace))\b"), "sync via `dhiyaancnirmal/pstack` and `sync-skills`"),
    ("cursor-custom-mode", re.compile(r"\b(?:Custom Mode|Use as Mode)\b"), "invoke `/poteto-mode` directly"),
    ("cursor-task-tool", re.compile(r"`Task`|\bTask\s+(?:tool|subagent|spawn)\b"), "use native subagent or `bb thread spawn`"),
    ("cursor-urls", re.compile(r"https?://(?:github\.com/cursor/plugins|cursor\.com/docs|api2\.cursor\.sh)|backnotprop/pstack"), "point at `dhiyaancnirmal/pstack` or remove Cursor link"),
    ("cursor-app-support", re.compile(r"Library/Application Support/Cursor"), "remove Cursor cache path"),
    ("cursor-babysit", re.compile(r"Cursor's\s+(?:built-in|own)\s+"), "remove Cursor-specific comparison"),
    ("cursor-plan-mode", re.compile(r"Cursor's\s+Plan\s+Mode"), "use the harness's plan mode"),
    ("cursor-cloud-agent", re.compile(r"\bcloud agents?\b", re.I), "refer to isolated BB worker threads"),
    ("cursor-allow-multiple", re.compile(r"\ballow_multiple\b"), "avoid Cursor-only question parameter"),
    ("raw-session-paths", re.compile(r"(?:~/|\$HOME/)\.(?:claude/projects|codex/sessions|pi/agent|local/share/opencode)/"), "use `bb thread list` / `bb thread log`, never raw session files"),
    ("legacy-harness-skills", re.compile(r"(?<![A-Za-z0-9_/-])(?:~/)?\.(?:pi(?:/agent)?|config/opencode)/skills/"), "use `.bb/skills/`, `.agents/skills/`, or `~/.agents/skills/`"),
    ("stale-subagents-ref", re.compile(r"per the Subagents section\b"), "point to `~/.agents/pstack-models.md`"),
    ("stale-reasoning-effort-flag", re.compile(r"--reasoning-effort\b"), "use `--reasoning-level`"),
    ("cursor-poteto-agent-ref", re.compile(r"\bpoteto-agent\b"), "refer to spawned workers with `worker.md` / `SKILL.md` paths"),
)

MODEL_DRIFT_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "hardcoded-model-slug",
        re.compile(
            r"\b(?:claude-(?:opus|fable|sonnet|haiku)|gemini-[34]|gpt-[56]|grok|swe-2)-[a-z0-9._-]+\b",
            re.I,
        ),
        "read model tuples from `~/.agents/pstack-models.md`",
    ),
    (
        "hardcoded-fast-slug",
        re.compile(r"-(?:xhigh|high|medium|low)-fast\b"),
        "remove Cursor `-fast` reasoning slug; use `~/.agents/pstack-models.md`",
    ),
    (
        "hardcoded-bb-tuple",
        re.compile(r"\b(?:claude-code|acp-antigravity|codex|acp-devin):[a-z0-9][a-z0-9._-]*"),
        "read `<provider>:<model>:<effort>` tuples from `~/.agents/pstack-models.md`",
    ),
    (
        "hardcoded-vendor-lock",
        re.compile(r"\b(?:use\s+Claude\s+only|always\s+use\s+Claude|to\s+\*\*Claude\s+only\*\*)(?=\W|$)", re.I),
        "defer design/UI routing to the `design, ui, animation` role in `~/.agents/pstack-models.md`",
    ),
    (
        "hardcoded-model-nickname",
        re.compile(r"\b(?:Codex\s+Sol|Antigravity\s+Neon|Devin\s+SWE-2(?:\.\d+)?|Opus\s+5(?:\.\d+)?|Fable\s+5(?:\.\d+)?)\b"),
        "avoid hardcoding specific model names outside `~/.agents/pstack-models.md`",
    ),
    (
        "stale-cursor-alias",
        re.compile(r"\binherit-parent\b"),
        "BB `pstack-models.md` uses `<provider>:<model>:<effort>` tuples",
    ),
)

# Per-file allowlist only where the file itself IS the named agent definition.
RULE_ALLOWLIST: dict[tuple[str, str], str] = {
    ("agents/poteto-agent.md", "cursor-poteto-agent-ref"): "agent file defines its own name",
}


@dataclasses.dataclass(frozen=True)
class Finding:
    category: str
    path: str
    line: int
    message: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"[{self.category}] {loc}: {self.message}"


@dataclasses.dataclass
class CommandSpec:
    path: tuple[str, ...]
    subcommands: dict[str, str] = dataclasses.field(default_factory=dict)  # name/alias -> canonical
    options: dict[str, bool] = dataclasses.field(default_factory=dict)  # flag -> requires_value
    conflicts: set[tuple[str, str]] = dataclasses.field(default_factory=set)
    required_positionals: list[str] = dataclasses.field(default_factory=list)
    raw_text: str = ""


def sanitize_help(text: str) -> str:
    """Strip ephemeral per-session lines (BB_THREAD_ID, BB_SERVER_URL, etc.)."""
    lines = text.replace("\r\n", "\n").splitlines()
    out: list[str] = []
    skipping_context = False
    for line in lines:
        if line.strip() == "Current context:":
            skipping_context = True
            continue
        if skipping_context:
            if line.startswith((" ", "\t")):
                continue
            if line.strip() == "":
                skipping_context = False
                continue
            skipping_context = False
        out.append(line.rstrip())
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


def snapshot_filename(cmd_path: tuple[str, ...]) -> str:
    if not cmd_path:
        return "bb.txt"
    return "bb_" + "_".join(cmd_path) + ".txt"


def parse_help_text(cmd_path: tuple[str, ...], text: str) -> CommandSpec:
    """Parse Commander.js or BB plugin `--help` output into a CommandSpec."""
    spec = CommandSpec(path=cmd_path, raw_text=text)
    section = ""
    current_opt_flags: list[str] = []
    current_opt_desc: list[str] = []

    def flush_opt() -> None:
        if not current_opt_flags:
            return
        desc = " ".join(current_opt_desc)
        for m in re.finditer(r"cannot be combined with\s+(--[a-z0-9-]+)", desc, re.I):
            other = m.group(1)
            for flag in current_opt_flags:
                if flag.startswith("--"):
                    pair = (min(flag, other), max(flag, other))
                    spec.conflicts.add(pair)
        current_opt_flags.clear()
        current_opt_desc.clear()

    prefix = " ".join(("bb", *cmd_path))
    for line in text.replace("\r\n", "\n").splitlines():
        stripped = line.strip()
        if line.startswith("Usage: ") and not spec.required_positionals:
            usage_tail = line[len("Usage: ") :].strip()
            spec.required_positionals = re.findall(r"<[^<>]+>", usage_tail)
        if line in ("Options:", "Commands:", "Arguments:"):
            flush_opt()
            section = line[:-1]
            continue
        if stripped == "" or (not line.startswith(" ") and section in ("Options", "Commands")):
            if not line.startswith(" ") and stripped:
                flush_opt()
                section = ""
            continue

        if section == "Options":
            # Commander option line: `  -h, --help  description` or `  --model <model>  desc`
            m = re.match(r"^\s{2,4}(-[A-Za-z0-9](?:,\s*)?|--[a-z0-9-]+)(.*)$", line)
            if m and re.match(r"^\s{2}(?=\S)", line):
                flush_opt()
                head_and_desc = line.strip()
                parts = re.split(r"\s{2,}", head_and_desc, maxsplit=1)
                flag_spec = parts[0]
                desc = parts[1] if len(parts) > 1 else ""
                # Only treat `<arg>` as required; `[arg]` is optional.
                requires_val = bool(re.search(r"<[^>]+>", flag_spec))
                flags = re.findall(r"--[a-z0-9-]+|-[A-Za-z0-9]\b", flag_spec)
                for f in flags:
                    spec.options[f] = requires_val
                current_opt_flags.extend(flags)
                current_opt_desc.append(desc)
            elif current_opt_flags:
                current_opt_desc.append(stripped)

        elif section == "Commands":
            # Plugin style: `  bb automation list    List automations`
            if stripped.startswith(prefix + " "):
                rest = stripped[len(prefix) + 1 :]
                sub_tok = rest.split(None, 1)[0]
                aliases = sub_tok.split("|")
                canonical = aliases[0]
                for alias in aliases:
                    spec.subcommands[alias] = canonical
            elif re.match(r"^\s{2}[a-z][a-z0-9|_-]*", line):
                # Commander style: `  spawn|create [options]  Spawn a new thread`
                sub_tok = stripped.split(None, 1)[0]
                aliases = sub_tok.split("|")
                canonical = aliases[0]
                for alias in aliases:
                    spec.subcommands[alias] = canonical

    flush_opt()
    return spec


def load_snapshots(snap_dir: pathlib.Path) -> dict[tuple[str, ...], CommandSpec]:
    specs: dict[tuple[str, ...], CommandSpec] = {}
    if not snap_dir.is_dir():
        return specs
    for path in sorted(snap_dir.glob("*.txt")):
        stem = path.stem
        if stem == "bb":
            cmd_path: tuple[str, ...] = ()
        elif stem.startswith("bb_"):
            cmd_path = tuple(stem[3:].split("_"))
        else:
            continue
        text = path.read_text(encoding="utf-8")
        specs[cmd_path] = parse_help_text(cmd_path, text)
    return specs


def run_bb_help(cmd_path: tuple[str, ...]) -> str:
    proc = subprocess.run(
        ["bb", *cmd_path, "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"`bb {' '.join(cmd_path)} --help` failed ({proc.returncode}): {msg}")
    return sanitize_help(proc.stdout)


def extract_bb_snippets_from_markdown(text: str) -> list[tuple[int, str, bool]]:
    """Return list of (line_no, snippet, is_shell_block) containing `bb ...`."""
    out: list[tuple[int, str, bool]] = []
    lines = text.splitlines()
    in_fence = False
    fence_lang = ""
    buf: list[str] = []
    buf_line = 0

    def flush_buf() -> None:
        nonlocal buf, buf_line
        if buf:
            joined = " ".join(s.strip() for s in buf).strip()
            for part in split_shell_commands(joined):
                if re.match(r"^bb(?:\s|$)", part):
                    out.append((buf_line, part, True))
        buf = []
        buf_line = 0

    for idx, line in enumerate(lines, 1):
        fm = re.match(r"^\s*```([a-zA-Z0-9_-]*)\s*$", line)
        if fm:
            if not in_fence:
                in_fence = True
                fence_lang = fm.group(1).lower()
            else:
                flush_buf()
                in_fence = False
                fence_lang = ""
            continue
        if in_fence:
            if fence_lang not in ("", "sh", "bash", "zsh", "shell"):
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                flush_buf()
                continue
            if stripped.startswith("$ "):
                stripped = stripped[2:].strip()
            if not buf:
                buf_line = idx
            if stripped.endswith("\\"):
                buf.append(stripped[:-1])
            else:
                buf.append(stripped)
                flush_buf()
            continue

        for m in re.finditer(r"`([^`\n]+)`", line):
            span = m.group(1).strip()
            if re.match(r"^bb\s+[a-z][a-z0-9-]*", span):
                for part in split_shell_commands(span):
                    if re.match(r"^bb(?:\s|$)", part):
                        out.append((idx, part, False))
    flush_buf()
    return out


def extract_bb_snippets_from_shell(text: str) -> list[tuple[int, str, bool]]:
    """Extract `bb ...` invocations from a shell script."""
    out: list[tuple[int, str, bool]] = []
    lines = text.splitlines()
    buf: list[str] = []
    buf_line = 0

    def flush_buf() -> None:
        nonlocal buf, buf_line
        if not buf:
            return
        joined = " ".join(buf)
        # Unwrap $(...) command substitutions so `raw=$(bb thread list ...)` is scanned.
        candidates = [joined] + re.findall(r"\$\(([^()]+)\)", joined)
        seen: set[str] = set()
        for cand in candidates:
            for part in split_shell_commands(cand):
                part = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+", "", part).strip()
                part = re.sub(r"^(?:(?:if|elif|then|else|do|!)\s+)+", "", part).strip()
                if re.match(r"^bb\s+[a-z-]", part) and part not in seen:
                    seen.add(part)
                    out.append((buf_line, part, True))
        buf = []
        buf_line = 0

    for idx, raw_line in enumerate(lines, 1):
        # Remove full-line comments and trailing unquoted comments conservatively.
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            flush_buf()
            continue
        if not buf:
            buf_line = idx
        if stripped.endswith("\\"):
            buf.append(stripped[:-1])
        else:
            buf.append(stripped)
            flush_buf()
    flush_buf()
    return out


def split_shell_commands(snippet: str) -> list[str]:
    """Split a shell line on separators (`&&`, `||`, `;`, `|`) outside quotes/brackets."""
    parts: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    bracket_depth = 0
    angle_depth = 0
    i = 0
    n = len(snippet)
    while i < n:
        ch = snippet[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                cur.append(snippet[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
            cur.append(ch)
            i += 1
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            cur.append(ch)
            i += 1
            continue
        if ch == "<":
            angle_depth += 1
            cur.append(ch)
            i += 1
            continue
        if ch == ">" and angle_depth > 0:
            angle_depth -= 1
            cur.append(ch)
            i += 1
            continue
        if bracket_depth == 0 and angle_depth == 0:
            if snippet[i : i + 2] in ("&&", "||"):
                parts.append("".join(cur).strip())
                cur = []
                i += 2
                continue
            if ch in (";", "|"):
                parts.append("".join(cur).strip())
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def expand_optional_branches(snippet: str) -> list[str]:
    """Expand synopsis brackets `[...]` (including `[a | b]`) into concrete token strings."""
    m = re.search(r"\[([^\[\]]+)\]", snippet)
    if not m:
        return [snippet]
    inner = m.group(1)
    alts = [a.strip() for a in inner.split("|")]
    expanded: list[str] = []
    for alt in alts:
        candidate = snippet[: m.start()] + " " + alt + " " + snippet[m.end() :]
        expanded.extend(expand_optional_branches(candidate))
    return expanded


def tokenize_invocation(text: str) -> list[str]:
    """Tokenize a `bb ...` synopsis or shell command, preserving `<placeholder>` tokens."""
    # Drop trailing shell redirections like `2>/dev/null` or `>/tmp/out`.
    cleaned = re.sub(r"\s+\d*>&?\S+", "", text).strip()
    cleaned = re.sub(r"\s+\.\.\.$", "", cleaned).strip()
    # Keep `<foo bar>` single-token placeholders intact before shlex splitting.
    placeholders: dict[str, str] = {}

    def repl(match: re.Match[str]) -> str:
        key = f"__PH_{len(placeholders)}__"
        placeholders[key] = match.group(0)
        return key

    masked = re.sub(r"<[^<>]+>", repl, cleaned)
    try:
        tokens = shlex.split(masked)
    except ValueError:
        tokens = masked.split()
    return [placeholders.get(t, t) for t in tokens]


def validate_bb_snippet(
    rel_path: str,
    line_no: int,
    snippet: str,
    is_shell: bool,
    specs: dict[tuple[str, ...], CommandSpec],
) -> list[Finding]:
    findings: list[Finding] = []
    root_spec = specs.get(())
    if root_spec is None:
        return [Finding("bb-cli", rel_path, line_no, "missing root `bb.txt` help snapshot")]

    seen_errors: set[str] = set()

    def add_err(msg: str) -> None:
        if msg not in seen_errors:
            seen_errors.add(msg)
            findings.append(Finding("bb-cli", rel_path, line_no, msg))

    for variant in expand_optional_branches(snippet):
        tokens = tokenize_invocation(variant)
        if not tokens or tokens[0] != "bb":
            continue
        rest = tokens[1:]
        if not rest:
            continue

        # Walk command path until first flag, placeholder, or non-subcommand positional.
        cmd_path: list[str] = []
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if tok.startswith("-") or tok.startswith("<") or tok.startswith("$") or tok == "...":
                break
            cur_key = tuple(cmd_path)
            cur_spec = specs.get(cur_key)
            if cur_spec is None:
                break
            if tok in cur_spec.subcommands:
                canonical = cur_spec.subcommands[tok]
                cmd_path.append(canonical)
                idx += 1
                continue
            # Top-level plugin commands aren't listed in core `bb --help`; allow if snapshotted.
            if cur_key == () and (tok,) in specs:
                cmd_path.append(tok)
                idx += 1
                continue
            # If the current command defines subcommands (it's a command group), an unknown word is an error.
            if cur_spec.subcommands:
                parent_str = " ".join(("bb", *cmd_path))
                add_err(f"unknown subcommand `{tok}` for `{parent_str}` in `{snippet}`")
                cmd_path = []
                idx = len(rest)
                break
            # Otherwise it's a positional argument (e.g. thread ID, provider ID, query).
            break

        if not cmd_path and idx == len(rest):
            continue

        leaf_key = tuple(cmd_path)
        leaf_spec = specs.get(leaf_key)
        remaining = rest[idx:]
        if leaf_spec is None:
            cmd_str = " ".join(("bb", *leaf_key))
            add_err(f"no help snapshot for `{cmd_str}` (run `--update-snapshots`) in `{snippet}`")
            continue

        # Validate flags, option arguments, and required positionals.
        used_flags: list[str] = []
        positionals: list[str] = []
        j = 0
        while j < len(remaining):
            tok = remaining[j]
            if tok == "--":
                positionals.extend(remaining[j + 1 :])
                break
            if tok == "...":
                j += 1
                continue
            if tok.startswith("--") or (tok.startswith("-") and len(tok) == 2 and tok != "-"):
                if "=" in tok and tok.startswith("--"):
                    flag = tok.split("=", 1)[0]
                    inline_val = True
                else:
                    flag = tok
                    inline_val = False
                if flag not in leaf_spec.options:
                    cmd_str = " ".join(("bb", *leaf_key))
                    add_err(f"invalid flag `{flag}` for `{cmd_str}` in `{snippet}`")
                    j += 1
                    continue
                used_flags.append(flag)
                requires_val = leaf_spec.options[flag]
                if requires_val and not inline_val:
                    if j + 1 >= len(remaining):
                        cmd_str = " ".join(("bb", *leaf_key))
                        add_err(f"flag `{flag}` on `{cmd_str}` requires a value in `{snippet}`")
                    else:
                        nxt = remaining[j + 1]
                        if nxt.startswith("--") or (nxt.startswith("-") and len(nxt) == 2 and nxt != "-"):
                            cmd_str = " ".join(("bb", *leaf_key))
                            add_err(f"flag `{flag}` on `{cmd_str}` is missing its value before `{nxt}` in `{snippet}`")
                        else:
                            j += 1
                j += 1
                continue
            if tok.startswith("-") and tok != "-":
                cmd_str = " ".join(("bb", *leaf_key))
                add_err(f"invalid flag `{tok}` for `{cmd_str}` in `{snippet}`")
            else:
                positionals.append(tok)
            j += 1

        used_set = set(used_flags)
        for a, b in sorted(leaf_spec.conflicts):
            if a in used_set and b in used_set:
                cmd_str = " ".join(("bb", *leaf_key))
                add_err(f"mutually exclusive flags `{a}` and `{b}` on `{cmd_str}` in `{snippet}`")

        is_help = "--help" in used_set or "-h" in used_set
        if not is_help and (is_shell or used_set):
            if not leaf_spec.subcommands and len(positionals) < len(leaf_spec.required_positionals):
                cmd_str = " ".join(("bb", *leaf_key))
                missing = " ".join(leaf_spec.required_positionals[len(positionals) :])
                add_err(f"`{cmd_str}` requires positional argument `{missing}` in `{snippet}`")
            if leaf_key == ("thread", "spawn"):
                if "--prompt" not in used_set and "--prompt-file" not in used_set:
                    add_err(f"`bb thread spawn` requires `--prompt` or `--prompt-file` in `{snippet}`")
                if "--project" not in used_set:
                    add_err(f"`bb thread spawn` requires `--project` in `{snippet}`")

    return findings


def is_in_excluded_skill(rel_path: str) -> bool:
    parts = rel_path.split("/")
    return len(parts) >= 2 and parts[0] == "skills" and parts[1] in EXCLUDED_SKILLS


def check_frontmatter_and_yaml(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    skill_mds = sorted((root / "skills").glob("*/SKILL.md"))
    if not skill_mds:
        return [Finding("sync", "skills", 0, "no skills/*/SKILL.md files found")]

    # Validate strict YAML syntax with Ruby (ships on macOS and ubuntu-latest) when available,
    # or PyYAML if installed; always also run structural stdlib checks.
    yaml_payloads: list[tuple[str, str]] = []
    for md in skill_mds:
        rel = md.relative_to(root).as_posix()
        txt = md.read_text(encoding="utf-8")
        m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?(?:\n|\Z)", txt, re.S)
        if not m:
            findings.append(Finding("frontmatter", rel, 1, "missing or unterminated YAML frontmatter"))
            continue
        fm_text = m.group(1)
        yaml_payloads.append((rel, fm_text))
        # Check duplicate top-level keys (matches sync-skills safe YAML rules).
        seen_keys: dict[str, int] = {}
        for off, fline in enumerate(fm_text.splitlines(), 2):
            km = re.match(r"^([A-Za-z0-9_-]+)\s*:", fline)
            if km:
                key = km.group(1)
                if key in seen_keys:
                    findings.append(
                        Finding("frontmatter", rel, off, f"duplicate frontmatter key `{key}` (first at line {seen_keys[key]})")
                    )
                else:
                    seen_keys[key] = off
        name_m = re.search(r"^name:\s*(.+?)\s*$", fm_text, re.M)
        if not name_m:
            findings.append(Finding("frontmatter", rel, 2, "missing `name` field"))
        else:
            name_val = name_m.group(1).strip().strip("\"'")
            if name_val != md.parent.name:
                findings.append(
                    Finding("frontmatter", rel, 2, f"frontmatter name `{name_val}` != directory `{md.parent.name}`")
                )
        if not re.search(r"^description:\s*\S", fm_text, re.M):
            findings.append(Finding("frontmatter", rel, 2, "missing `description` field"))

    for yml in sorted((root / "skills").glob("*/agents/openai.yaml")):
        yaml_payloads.append((yml.relative_to(root).as_posix(), yml.read_text(encoding="utf-8")))

    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None

    if yaml is not None:
        for rel, body in yaml_payloads:
            try:
                parsed = yaml.safe_load(body)
                if not isinstance(parsed, dict):
                    findings.append(Finding("yaml", rel, 1, "YAML root must be a mapping"))
            except Exception as exc:
                findings.append(Finding("yaml", rel, 1, f"invalid YAML: {exc}"))
    elif shutil.which("ruby"):
        ruby_code = (
            'require "yaml"; require "json"; '
            'data = JSON.parse(STDIN.read); '
            'errs = []; '
            'data.each { |rel, body| '
            '  begin; v = YAML.safe_load(body, aliases: false); '
            '  errs << [rel, "YAML root must be a mapping"] unless v.is_a?(Hash); '
            '  rescue => e; errs << [rel, e.message]; end '
            '}; '
            'puts JSON.generate(errs)'
        )
        proc = subprocess.run(
            ["ruby", "-e", ruby_code],
            input=json.dumps(yaml_payloads),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            findings.append(Finding("yaml", "skills", 0, f"ruby YAML check failed: {proc.stderr.strip()}"))
        else:
            for rel, msg in json.loads(proc.stdout or "[]"):
                findings.append(Finding("yaml", rel, 1, f"invalid YAML: {msg}"))

    return findings


def check_codex_policy(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    skills = root / "skills"
    want: set[pathlib.Path] = set()
    for md in sorted(skills.glob("*/SKILL.md")):
        lines = md.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0].strip() != "---":
            continue
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if line.strip() == "disable-model-invocation: true":
                want.add(md.parent / "agents" / "openai.yaml")
                break
    for path in sorted(want):
        rel = path.relative_to(root).as_posix()
        if path.exists():
            text = path.read_text(encoding="utf-8")
            if text.startswith(CODEX_POLICY_MARK) and text != CODEX_POLICY_BODY:
                findings.append(Finding("sync", rel, 0, "stale Codex policy file (run `python3 mirror-assets/codex-policy.py`)"))
        else:
            findings.append(Finding("sync", rel, 0, "missing Codex policy file (run `python3 mirror-assets/codex-policy.py`)"))
    for path in sorted(skills.glob("*/agents/openai.yaml")):
        if path in want:
            continue
        if path.read_text(encoding="utf-8").startswith(CODEX_POLICY_MARK):
            rel = path.relative_to(root).as_posix()
            findings.append(Finding("sync", rel, 0, "orphaned Codex policy file (run `python3 mirror-assets/codex-policy.py`)"))
    return findings


def check_comment_sicko_parity(root: pathlib.Path) -> list[Finding]:
    src = root / "agents" / "comment-sicko.md"
    dst = root / "skills" / "no-comments" / "references" / "comment-sicko.md"
    if not src.is_file() or not dst.is_file():
        return [Finding("sync", "skills/no-comments/references/comment-sicko.md", 0, "missing comment-sicko prompt file")]
    if src.read_bytes() != dst.read_bytes():
        return [
            Finding(
                "sync",
                "skills/no-comments/references/comment-sicko.md",
                0,
                "out of sync with `agents/comment-sicko.md` (copy `agents/comment-sicko.md`)",
            )
        ]
    return []


def check_plugin_manifests(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    versions: dict[str, str] = {}
    for rel in ("plugin.json", ".cursor-plugin/plugin.json"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            findings.append(Finding("sync", rel, 1, f"invalid JSON: {exc}"))
            continue
        ver = data.get("version")
        if isinstance(ver, str):
            versions[rel] = ver
    if len(set(versions.values())) > 1:
        findings.append(Finding("sync", "plugin.json", 0, f"version mismatch across manifests: {versions}"))
    return findings


def check_relative_links(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    skills_root = (root / "skills").resolve()
    link_re = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
    for md in sorted((root / "skills").rglob("*.md")):
        rel = md.relative_to(root).as_posix()
        if is_in_excluded_skill(rel) or any(rel.startswith(p) for p in SKIP_DRIFT_SUBTREES):
            continue
        in_fence = False
        for line_no, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            if re.match(r"^\s*```", line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for target in link_re.findall(line):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_path = target.split("#", 1)[0]
                if not target_path:
                    continue
                resolved = (md.parent / target_path).resolve()
                if not resolved.exists():
                    findings.append(Finding("links", rel, line_no, f"broken relative link `{target}`"))
                    continue
                try:
                    resolved.relative_to(skills_root)
                except ValueError:
                    findings.append(
                        Finding(
                            "links",
                            rel,
                            line_no,
                            f"relative link `{target}` escapes `skills/` and breaks when synced into `config`",
                        )
                    )
    return findings


def parse_models_roles(models_file: pathlib.Path) -> list[str]:
    roles: list[str] = []
    for line in models_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            break
        if not stripped or stripped.startswith("#"):
            continue
        if ":" in stripped:
            role = stripped.split(":", 1)[0].strip()
            if role:
                roles.append(role)
    return roles


def check_models_role_parity(root: pathlib.Path, models_file: pathlib.Path | None) -> list[Finding]:
    findings: list[Finding] = []
    setup_md = root / "skills" / "setup-pstack" / "SKILL.md"
    if not setup_md.is_file():
        return [Finding("models", "skills/setup-pstack/SKILL.md", 0, "missing setup-pstack skill")]
    text = setup_md.read_text(encoding="utf-8")
    listed = set(re.findall(r"^\s*-\s*`([^`]+)`", text, re.M))
    expected = parse_models_roles(models_file) if models_file else list(CANONICAL_MODEL_ROLES)
    source_label = str(models_file) if models_file else "canonical pstack-models.md role table"
    for role in expected:
        if role not in listed:
            findings.append(
                Finding(
                    "models",
                    "skills/setup-pstack/SKILL.md",
                    0,
                    f"role `{role}` from {source_label} is missing from setup-pstack role list",
                )
            )
    return findings


def check_agent_frontmatter(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    agents_dir = root / "agents"
    if not agents_dir.is_dir():
        return findings
    for md in sorted(agents_dir.glob("*.md")):
        rel = md.relative_to(root).as_posix()
        txt = md.read_text(encoding="utf-8")
        m = re.match(r"\A---\r?\n(.*?)\r?\n---\r?(?:\n|\Z)", txt, re.S)
        if not m:
            continue
        for off, line in enumerate(m.group(1).splitlines(), 2):
            if re.match(r"^model\s*:", line):
                findings.append(
                    Finding(
                        "models",
                        rel,
                        off,
                        "agent frontmatter pins `model:` instead of deferring to `~/.agents/pstack-models.md`",
                    )
                )
    return findings


def iter_drift_files(root: pathlib.Path) -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for top in ("agents", "skills"):
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() in BINARY_EXTENSIONS:
                continue
            rel = p.relative_to(root).as_posix()
            if is_in_excluded_skill(rel) or rel in SKIP_DRIFT_FILES:
                continue
            if any(rel.startswith(prefix) for prefix in SKIP_DRIFT_SUBTREES):
                continue
            if rel.endswith("/agents/openai.yaml"):
                continue
            out.append(p)
    return out


def check_drift(root: pathlib.Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in iter_drift_files(root):
        rel = path.relative_to(root).as_posix()
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line_no, line in enumerate(lines, 1):
            for rule_id, regex, hint in CURSOR_DRIFT_RULES:
                if (rel, rule_id) in RULE_ALLOWLIST:
                    continue
                m = regex.search(line)
                if m:
                    findings.append(
                        Finding("cursor-drift", rel, line_no, f"[{rule_id}] `{m.group(0).strip()}` — {hint}")
                    )
            for rule_id, regex, hint in MODEL_DRIFT_RULES:
                if (rel, rule_id) in RULE_ALLOWLIST:
                    continue
                m = regex.search(line)
                if m:
                    findings.append(
                        Finding("model-drift", rel, line_no, f"[{rule_id}] `{m.group(0).strip()}` — {hint}")
                    )
    return findings


def iter_bb_files(root: pathlib.Path) -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for top in ("agents", "skills"):
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in (".md", ".sh"):
                continue
            rel = p.relative_to(root).as_posix()
            if any(rel.startswith(prefix) for prefix in SKIP_DRIFT_SUBTREES):
                continue
            out.append(p)
    mirror_md = root / "MIRROR.md"
    if mirror_md.is_file():
        out.append(mirror_md)
    return out


def check_bb_contracts(
    root: pathlib.Path,
    snap_dir: pathlib.Path,
    live: bool,
) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    specs = load_snapshots(snap_dir)
    if live:
        if not shutil.which("bb"):
            return [Finding("bb-cli", str(snap_dir), 0, "`--live` requested but `bb` is not on PATH")], 0
        ordered = sorted(specs)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = {cmd: pool.submit(run_bb_help, cmd) for cmd in ordered}
            for cmd_path in ordered:
                try:
                    live_text = futures[cmd_path].result()
                except RuntimeError as exc:
                    findings.append(Finding("bb-cli", snapshot_filename(cmd_path), 0, str(exc)))
                    continue
                if live_text != specs[cmd_path].raw_text:
                    cmd_str = " ".join(("bb", *cmd_path))
                    findings.append(
                        Finding(
                            "bb-snapshot",
                            f"mirror-assets/bb-help-snapshots/{snapshot_filename(cmd_path)}",
                            0,
                            f"snapshot for `{cmd_str} --help` differs from live `bb` (run `--update-snapshots`)",
                        )
                    )
                specs[cmd_path] = parse_help_text(cmd_path, live_text)

    checked = 0
    for path in iter_bb_files(root):
        rel = path.relative_to(root).as_posix()
        txt = path.read_text(encoding="utf-8", errors="replace")
        snippets = (
            extract_bb_snippets_from_shell(txt)
            if path.suffix.lower() == ".sh"
            else extract_bb_snippets_from_markdown(txt)
        )
        for line_no, snippet, is_shell in snippets:
            checked += 1
            findings.extend(validate_bb_snippet(rel, line_no, snippet, is_shell, specs))
    return findings, checked


def collect_repo_bb_token_lists(root: pathlib.Path) -> list[list[str]]:
    """Collect tokenized `bb ...` invocation variants across all tracked repo docs/scripts."""
    token_lists: list[list[str]] = []
    for path in iter_bb_files(root):
        txt = path.read_text(encoding="utf-8", errors="replace")
        snippets = (
            extract_bb_snippets_from_shell(txt)
            if path.suffix.lower() == ".sh"
            else extract_bb_snippets_from_markdown(txt)
        )
        for _, snippet, _ in snippets:
            for variant in expand_optional_branches(snippet):
                tokens = tokenize_invocation(variant)
                if len(tokens) >= 2 and tokens[0] == "bb":
                    token_lists.append(tokens[1:])
    return token_lists


def update_snapshots(root: pathlib.Path, snap_dir: pathlib.Path) -> int:
    if not shutil.which("bb"):
        sys.exit("`bb` CLI not found on PATH; cannot update snapshots.")
    ver_proc = subprocess.run(["bb", "--version"], capture_output=True, text=True, timeout=15)
    bb_version = ver_proc.stdout.strip() if ver_proc.returncode == 0 else "unknown"

    snap_dir.mkdir(parents=True, exist_ok=True)
    seed_targets = set(BASE_SNAPSHOT_COMMANDS)
    for existing in snap_dir.glob("*.txt"):
        stem = existing.stem
        if stem == "bb":
            seed_targets.add(())
        elif stem.startswith("bb_"):
            seed_targets.add(tuple(stem[3:].split("_")))

    repo_token_lists = collect_repo_bb_token_lists(root)
    specs: dict[tuple[str, ...], CommandSpec] = {}
    results: dict[tuple[str, ...], str] = {}
    failed_probes: set[tuple[str, ...]] = set()

    def fetch_batch(paths: list[tuple[str, ...]], required: bool) -> None:
        if not paths:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = {p: pool.submit(run_bb_help, p) for p in paths}
            for p in paths:
                try:
                    text = futs[p].result()
                except RuntimeError as exc:
                    if required:
                        raise
                    failed_probes.add(p)
                    cmd_str = " ".join(("bb", *p))
                    print(f"warn: skipped unresolvable command `{cmd_str}`: {exc}", file=sys.stderr)
                    continue
                results[p] = text
                specs[p] = parse_help_text(p, text)

    fetch_batch(sorted(seed_targets), required=True)

    # Iteratively resolve any newly referenced subcommands or top-level plugin commands.
    for _ in range(8):
        known_new: set[tuple[str, ...]] = set()
        plugin_probes: set[tuple[str, ...]] = set()
        for rest in repo_token_lists:
            cmd_path: list[str] = []
            for tok in rest:
                if tok.startswith("-") or tok.startswith("<") or tok.startswith("$") or tok == "...":
                    break
                cur_key = tuple(cmd_path)
                cur_spec = specs.get(cur_key)
                if cur_spec is None:
                    break
                if tok in cur_spec.subcommands:
                    nxt_key = (*cmd_path, cur_spec.subcommands[tok])
                    cmd_path.append(cur_spec.subcommands[tok])
                    if nxt_key not in specs and nxt_key not in failed_probes:
                        known_new.add(nxt_key)
                    continue
                if cur_key == () and re.fullmatch(r"[a-z][a-z0-9-]*", tok):
                    probe = (tok,)
                    if probe in specs:
                        cmd_path.append(tok)
                        continue
                    if probe not in failed_probes:
                        plugin_probes.add(probe)
                break
        if not known_new and not plugin_probes:
            break
        fetch_batch(sorted(known_new), required=True)
        fetch_batch(sorted(plugin_probes), required=False)

    ordered = sorted(results)
    for cmd_path in ordered:
        (snap_dir / snapshot_filename(cmd_path)).write_text(results[cmd_path], encoding="utf-8")

    meta = {
        "bb_version": bb_version,
        "commands": [" ".join(("bb", *p)) for p in ordered],
    }
    (snap_dir / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"Updated {len(ordered)} BB CLI help snapshots (bb {bb_version}) in {snap_dir}.")
    return 0


def run_all_checks(
    root: pathlib.Path,
    snap_dir: pathlib.Path | None = None,
    models_file: pathlib.Path | None = None,
    live: bool = False,
) -> tuple[list[Finding], dict[str, int]]:
    snaps = snap_dir if snap_dir is not None else root / "mirror-assets" / "bb-help-snapshots"
    findings: list[Finding] = []
    bb_findings, bb_count = check_bb_contracts(root, snaps, live=live)
    findings.extend(bb_findings)
    findings.extend(check_drift(root))
    findings.extend(check_agent_frontmatter(root))
    findings.extend(check_models_role_parity(root, models_file))
    findings.extend(check_frontmatter_and_yaml(root))
    findings.extend(check_codex_policy(root))
    findings.extend(check_comment_sicko_parity(root))
    findings.extend(check_plugin_manifests(root))
    findings.extend(check_relative_links(root))
    stats = {
        "bb_invocations": bb_count,
        "snapshots": len(list(snaps.glob("*.txt"))) if snaps.is_dir() else 0,
        "skills": len(list((root / "skills").glob("*/SKILL.md"))) if (root / "skills").is_dir() else 0,
        "findings": len(findings),
    }
    return findings, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path.cwd(), help="Repo root path")
    parser.add_argument("--snapshots", type=pathlib.Path, default=None, help="Snapshot directory override")
    parser.add_argument("--models-file", type=pathlib.Path, default=None, help="Optional live pstack-models.md to check roles against")
    parser.add_argument("--live", action="store_true", help="Compare snapshots and validate against live `bb` CLI")
    parser.add_argument("--update-snapshots", action="store_true", help="Regenerate `bb --help` snapshots from live `bb`")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    snap_dir = args.snapshots.resolve() if args.snapshots else root / "mirror-assets" / "bb-help-snapshots"
    if args.update_snapshots:
        return update_snapshots(root, snap_dir)

    models_file = args.models_file.expanduser().resolve() if args.models_file else None
    findings, stats = run_all_checks(root, snap_dir=snap_dir, models_file=models_file, live=args.live)
    for finding in findings:
        print(finding.format())
    mode = "live+snapshot" if args.live else "snapshot"
    print(
        f"pstack contract ({mode}): {stats['skills']} skills, "
        f"{stats['bb_invocations']} bb invocations, "
        f"{stats['snapshots']} snapshots, "
        f"{stats['findings']} finding(s)."
    )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
