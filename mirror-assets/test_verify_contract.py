#!/usr/bin/env python3
"""Behavioral contract tests for verify-contract.py, codex-policy.py, and worktree-audit.sh."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VERIFY_SCRIPT = REPO_ROOT / "mirror-assets" / "verify-contract.py"
CODEX_POLICY_SCRIPT = REPO_ROOT / "mirror-assets" / "codex-policy.py"
WORKTREE_AUDIT_SCRIPT = REPO_ROOT / "skills" / "poteto-mode" / "scripts" / "worktree-audit.sh"
SNAPSHOTS_DIR = REPO_ROOT / "mirror-assets" / "bb-help-snapshots"

CODEX_POLICY_BODY = (
    "# Written by mirror-assets/codex-policy.py from disable-model-invocation in SKILL.md. Do not edit.\n"
    "policy:\n  allow_implicit_invocation: false\n"
)


def run_verifier(root: pathlib.Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT), "--root", str(root), "--snapshots", str(SNAPSHOTS_DIR), *extra],
        capture_output=True,
        text=True,
        timeout=30,
    )


def seed_minimal_repo(root: pathlib.Path, skill_body: str = "Use `bb thread list --project <id> --json`.\n") -> None:
    (root / "agents").mkdir(parents=True, exist_ok=True)
    comment_prompt = "---\nname: comment-sicko\ndescription: test\n---\n# Prompt\n"
    (root / "agents" / "comment-sicko.md").write_text(comment_prompt, encoding="utf-8")

    no_comments_ref = root / "skills" / "no-comments" / "references"
    no_comments_ref.mkdir(parents=True, exist_ok=True)
    (no_comments_ref / "comment-sicko.md").write_text(comment_prompt, encoding="utf-8")
    (root / "skills" / "no-comments" / "SKILL.md").write_text(
        "---\nname: no-comments\ndescription: test\ndisable-model-invocation: true\n---\n" + skill_body,
        encoding="utf-8",
    )
    (root / "skills" / "no-comments" / "agents").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "no-comments" / "agents" / "openai.yaml").write_text(CODEX_POLICY_BODY, encoding="utf-8")

    setup_dir = root / "skills" / "setup-pstack"
    setup_dir.mkdir(parents=True, exist_ok=True)
    roles = "\n".join(
        f"- `{r}`"
        for r in (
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
    )
    (setup_dir / "SKILL.md").write_text(
        f"---\nname: setup-pstack\ndescription: test\n---\n# Setup\n\n{roles}\n",
        encoding="utf-8",
    )
    (root / "plugin.json").write_text('{"name":"pstack","version":"1.0.0"}\n', encoding="utf-8")
    (root / ".cursor-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".cursor-plugin" / "plugin.json").write_text('{"name":"pstack","version":"1.0.0"}\n', encoding="utf-8")


class TestRepoContract(unittest.TestCase):
    def test_real_repository_passes_offline_snapshot_contract(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(VERIFY_SCRIPT), "--root", str(REPO_ROOT)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("0 finding(s).", proc.stdout)

    def test_codex_policy_is_clean_and_idempotent(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(CODEX_POLICY_SCRIPT), "--check"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("0 stale.", proc.stdout)


class TestBBCliValidation(unittest.TestCase):
    def test_rejects_invalid_flag_regression_from_f83a969(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(
                root,
                "Run `bb thread spawn --project proj_1 --provider codex --model m --reasoning-effort high --prompt hi`.\n",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("invalid flag `--reasoning-effort`", proc.stdout)
            self.assertNotIn("requires `--project`", proc.stdout)

    def test_rejects_thread_spawn_missing_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(
                root,
                "Run `bb thread spawn --provider codex --model m --prompt hi`.\n",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("`bb thread spawn` requires `--project`", proc.stdout)

    def test_rejects_unknown_subcommand_and_plugin_typo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root, "Use `bb automations list` and `bb thread bogus`.\n")
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("unknown subcommand `automations`", proc.stdout)
            self.assertIn("unknown subcommand `bogus`", proc.stdout)

    def test_rejects_mutually_exclusive_flags_parsed_from_help(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root, "Scan with `bb thread log --self --all --limit 5`.\n")
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("mutually exclusive flags `--all` and `--limit`", proc.stdout)

    def test_rejects_missing_flag_value_and_missing_required_positional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(
                root,
                "Run `bb thread spawn --project proj_1 --provider --model m --prompt hi` and `bb thread wait --timeout 30s`.\n",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("missing its value before `--model`", proc.stdout)
            self.assertIn("requires positional argument `<id>`", proc.stdout)

    def test_accepts_valid_synopsis_with_aliases_and_optional_brackets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(
                root,
                "```sh\n"
                "bb thread create --project <id> --provider <p> --model <m> "
                "[--reasoning-level <e>] [--machine <host>] --prompt-file -\n"
                "bb thread wait <thread-id> --timeout 5m\n"
                "bb thread messages --self --format minimal --limit 20\n"
                "bb automation\n"
                "bb browser-automation\n"
                "```\n",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

    def test_fails_closed_when_subcommand_lacks_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root, "Use `bb automation list`.\n")
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("no help snapshot for `bb automation list`", proc.stdout)

    def test_update_snapshots_discovers_newly_referenced_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            root = base / "repo"
            snaps = base / "snaps"
            stub_bin = base / "bin"
            stub_bin.mkdir()
            seed_minimal_repo(root, "Run `bb automation list --json` and `bb tasks show BOT-87`.\n")

            bb_stub = stub_bin / "bb"
            bb_stub.write_text(
                f"#!{sys.executable}\n"
                "import pathlib, sys\n"
                f"SRC = pathlib.Path({str(SNAPSHOTS_DIR)!r})\n"
                "args = sys.argv[1:]\n"
                "if args == ['--version']:\n"
                "    print('0.51.0-test')\n"
                "    raise SystemExit(0)\n"
                "if args and args[-1] == '--help':\n"
                "    cmd = tuple(args[:-1])\n"
                "    extra = {\n"
                "        ('automation', 'list'): 'Usage: bb automation list [options]\\n\\nOptions:\\n  --json  JSON output\\n  -h, --help  help\\n',\n"
                "        ('tasks',): 'Usage: bb tasks <command>\\n\\nCommands:\\n  bb tasks show  Show task\\n',\n"
                "        ('tasks', 'show'): 'Usage: bb tasks show [options] <key>\\n\\nOptions:\\n  -h, --help  help\\n',\n"
                "    }\n"
                "    if cmd in extra:\n"
                "        sys.stdout.write(extra[cmd])\n"
                "        raise SystemExit(0)\n"
                "    fname = 'bb.txt' if not cmd else 'bb_' + '_'.join(cmd) + '.txt'\n"
                "    p = SRC / fname\n"
                "    if p.is_file():\n"
                "        sys.stdout.write(p.read_text(encoding='utf-8'))\n"
                "        raise SystemExit(0)\n"
                "sys.stderr.write(f'error: unknown command {args!r}\\n')\n"
                "raise SystemExit(1)\n",
                encoding="utf-8",
            )
            bb_stub.chmod(bb_stub.stat().st_mode | stat.S_IXUSR)
            env = dict(os.environ, PATH=f"{stub_bin}:{os.environ.get('PATH', '')}")

            upd = subprocess.run(
                [sys.executable, str(VERIFY_SCRIPT), "--root", str(root), "--snapshots", str(snaps), "--update-snapshots"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(upd.returncode, 0, msg=upd.stdout + upd.stderr)
            self.assertTrue((snaps / "bb_automation_list.txt").is_file())
            self.assertTrue((snaps / "bb_tasks.txt").is_file())
            self.assertTrue((snaps / "bb_tasks_show.txt").is_file())
            manifest = json.loads((snaps / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("bb automation list", manifest["commands"])
            self.assertIn("bb tasks show", manifest["commands"])

            check = subprocess.run(
                [sys.executable, str(VERIFY_SCRIPT), "--root", str(root), "--snapshots", str(snaps)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(check.returncode, 0, msg=check.stdout + check.stderr)


class TestDriftAndSyncChecks(unittest.TestCase):
    def test_rejects_cursor_assumptions_raw_transcripts_and_hardcoded_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(
                root,
                "Spawn `Task` with `subagent_type: generalPurpose`.\n"
                "Read `~/.claude/projects/foo/bar.jsonl`.\n"
                "Route design to **Claude only** (`claude-code:claude-opus-5-5:medium`).\n",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            for expected in ("cursor-task-tool", "cursor-general-purpose", "raw-session-paths", "hardcoded-vendor-lock", "hardcoded-bb-tuple"):
                self.assertIn(expected, proc.stdout)

    def test_ignores_legitimate_cursor_identifier_in_watch_pr_subtree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root)
            watch_pr = root / "skills" / "poteto-mode" / "scripts" / "watch-pr"
            watch_pr.mkdir(parents=True)
            (watch_pr / "github.ts").write_text('const endCursor = author === "cursor";\n', encoding="utf-8")
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

    def test_rejects_escaping_link_and_comment_sicko_drift_and_stale_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root, "See [guide](../../docs/guide.md).\n")
            (root / "docs").mkdir()
            (root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (root / "agents" / "comment-sicko.md").write_text("changed\n", encoding="utf-8")
            (root / "skills" / "no-comments" / "agents" / "openai.yaml").unlink()
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("escapes `skills/`", proc.stdout)
            self.assertIn("out of sync with `agents/comment-sicko.md`", proc.stdout)
            self.assertIn("missing Codex policy file", proc.stdout)

    def test_rejects_missing_role_from_live_models_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root)
            models = root / "pstack-models.md"
            models.write_text("qa: codex:m:high\nbrand-new-role: codex:m:high\n## Routing rules\n", encoding="utf-8")
            proc = run_verifier(root, "--models-file", str(models))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("brand-new-role", proc.stdout)

    def test_rejects_agent_frontmatter_model_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            seed_minimal_repo(root)
            (root / "agents" / "poteto-agent.md").write_text(
                "---\nname: poteto-agent\nmodel: some-pinned-model\n---\n# Body\n",
                encoding="utf-8",
            )
            proc = run_verifier(root)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("agent frontmatter pins `model:`", proc.stdout)


class TestWorktreeAuditScript(unittest.TestCase):
    def test_worktree_audit_uses_bb_thread_list_not_raw_transcripts(self) -> None:
        if not shutil.which("jq") or not shutil.which("git"):
            self.skipTest("jq or git not installed")
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp).resolve()
            repo, wts, stub_bin, env = self._init_audit_repo(base, ["wt-recent", "wt-old"])
            wt_recent, wt_old = wts["wt-recent"], wts["wt-old"]

            now_ms = int(time.time() * 1000)
            old_ms = now_ms - 30 * 86400 * 1000
            # Include a prefix lookalike (wt-old-sibling) to confirm exact path boundary matching.
            bb_stub = stub_bin / "bb"
            bb_stub.write_text(
                "#!/usr/bin/env bash\n"
                'if [ "$1" = "thread" ] && [ "$2" = "list" ]; then\n'
                f'  printf \'[{{"id":"thr_1","environmentPath":"{wt_recent}","updatedAt":{now_ms},"archivedAt":null,"pinnedAt":null}},'
                f'{{"id":"thr_2","environmentPath":"{wt_old}-sibling","updatedAt":{now_ms},"archivedAt":null,"pinnedAt":123}},'
                f'{{"id":"thr_3","environmentPath":"{wt_old}","updatedAt":{old_ms},"archivedAt":123,"pinnedAt":null}}]\'\n'
                "  exit 0\n"
                "fi\n"
                "exit 1\n",
                encoding="utf-8",
            )
            bb_stub.chmod(bb_stub.stat().st_mode | stat.S_IXUSR)

            proc = subprocess.run(
                ["bash", str(WORKTREE_AUDIT_SCRIPT), "-b", "origin/main", str(repo)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            rows = self._parse_audit_rows(proc.stdout)
            self.assertEqual(rows[str(wt_recent)][7], "verify-recent-chat")
            self.assertEqual(rows[str(wt_old)][7], "safe")

    def _init_audit_repo(self, base: pathlib.Path, worktrees: list[str]) -> tuple[pathlib.Path, dict[str, pathlib.Path], pathlib.Path, dict[str, str]]:
        origin = base / "origin.git"
        repo = base / "repo"
        stub_bin = base / "bin"
        stub_bin.mkdir()
        env = dict(
            os.environ,
            GIT_AUTHOR_NAME="Test",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test",
            GIT_COMMITTER_EMAIL="test@example.com",
            PATH=f"{stub_bin}:{os.environ.get('PATH', '')}",
        )
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(origin), str(repo)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "checkout", "-b", "main"], check=True, capture_output=True)
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True, capture_output=True, env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True, env=env)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True, env=env)
        wt_paths: dict[str, pathlib.Path] = {}
        for name in worktrees:
            p = base / name
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", f"br-{name}", str(p)], check=True, capture_output=True, env=env)
            wt_paths[name] = p
        gh_stub = stub_bin / "gh"
        gh_stub.write_text("#!/usr/bin/env bash\necho '[]'\n", encoding="utf-8")
        gh_stub.chmod(gh_stub.stat().st_mode | stat.S_IXUSR)
        origin_stub = stub_bin / "origin"
        origin_stub.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        origin_stub.chmod(origin_stub.stat().st_mode | stat.S_IXUSR)
        return repo, wt_paths, stub_bin, env

    def _parse_audit_rows(self, stdout: str) -> dict[str, list[str]]:
        rows: dict[str, list[str]] = {}
        for line in stdout.splitlines():
            if line.startswith("#") or line.startswith("SIZE\t") or not line.strip():
                continue
            cols = line.split("\t")
            rows[cols[-1]] = cols
        return rows

    def test_worktree_audit_paginates_past_1000_threads_across_projects(self) -> None:
        if not shutil.which("jq") or not shutil.which("git"):
            self.skipTest("jq or git not installed")
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp).resolve()
            repo, wts, stub_bin, env = self._init_audit_repo(base, ["wt-proj2-active", "wt-proj3-pinned", "wt-unused"])
            now_ms = int(time.time() * 1000)
            old_ms = now_ms - 60 * 86400 * 1000
            dataset = base / "threads.json"
            records = [
                {
                    "id": f"thr_p1_{i}",
                    "projectId": "proj_first",
                    "environmentPath": f"/tmp/other/{i}",
                    "updatedAt": old_ms,
                    "archivedAt": old_ms,
                    "pinnedAt": None,
                }
                for i in range(1250)
            ]
            # Place other projects strictly at offset >= 1000 (matching live bb projectId grouping).
            records.append(
                {
                    "id": "thr_p2_active",
                    "projectId": "proj_second",
                    "environmentPath": str(wts["wt-proj2-active"]),
                    "updatedAt": now_ms,
                    "archivedAt": None,
                    "pinnedAt": None,
                }
            )
            records.append(
                {
                    "id": "thr_p3_pinned",
                    "projectId": "proj_third",
                    "environmentPath": str(wts["wt-proj3-pinned"]),
                    "updatedAt": old_ms,
                    "archivedAt": None,
                    "pinnedAt": old_ms,
                }
            )
            dataset.write_text(json.dumps(records), encoding="utf-8")

            bb_stub = stub_bin / "bb"
            bb_stub.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"ROWS = json.loads(pathlib.Path({str(dataset)!r}).read_text(encoding='utf-8'))\n"
                "args = sys.argv[1:]\n"
                "if args[:2] != ['thread', 'list']:\n"
                "    raise SystemExit(1)\n"
                "limit = int(args[args.index('--limit') + 1]) if '--limit' in args else 200\n"
                "offset = int(args[args.index('--offset') + 1]) if '--offset' in args else 0\n"
                "print(json.dumps(ROWS[offset:offset + limit]))\n",
                encoding="utf-8",
            )
            bb_stub.chmod(bb_stub.stat().st_mode | stat.S_IXUSR)

            proc = subprocess.run(
                ["bash", str(WORKTREE_AUDIT_SCRIPT), "-b", "origin/main", str(repo)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            rows = self._parse_audit_rows(proc.stdout)
            self.assertEqual(rows[str(wts["wt-proj2-active"])][7], "verify-recent-chat")
            self.assertEqual(rows[str(wts["wt-proj3-pinned"])][7], "verify-recent-chat")
            self.assertEqual(rows[str(wts["wt-unused"])][7], "safe")

    def test_worktree_audit_warns_and_holds_review_when_bb_fails(self) -> None:
        if not shutil.which("jq") or not shutil.which("git"):
            self.skipTest("jq or git not installed")
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp).resolve()
            repo, wts, stub_bin, env = self._init_audit_repo(base, ["wt-merged"])
            bb_stub = stub_bin / "bb"
            bb_stub.write_text("#!/usr/bin/env bash\necho 'server unreachable' >&2\nexit 1\n", encoding="utf-8")
            bb_stub.chmod(bb_stub.stat().st_mode | stat.S_IXUSR)

            proc = subprocess.run(
                ["bash", str(WORKTREE_AUDIT_SCRIPT), "-b", "origin/main", str(repo)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("warn: bb thread list failed at offset 0", proc.stderr)
            rows = self._parse_audit_rows(proc.stdout)
            self.assertEqual(rows[str(wts["wt-merged"])][6], "?")
            self.assertEqual(rows[str(wts["wt-merged"])][7], "review")


if __name__ == "__main__":
    unittest.main()
