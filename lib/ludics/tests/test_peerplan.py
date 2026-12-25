"""ludics.peerplan: paired planning's second planner, end to end through the real bg-run.sh --
which planner and critic run, with what model and effort, and where (part 1 of 2).

The fixture is peerplan_harness.PeerPlanCase. test_peerplan_runs.py holds part 2: start's
refusals, managed runs, a run's verdicts, the critique's gate, clean, stop and teardown, and
save-plan (#1455).
"""

import json
import os
import subprocess
import unittest
from unittest import mock

from ludics import agy
from ludics.peerplan import plan
from ludics.prreview.comment import coordinator_footer
from ludics.tests import peerplan_harness as harness
from ludics.tests.fake import Answer
from ludics.tests.peerplan_harness import ISSUE, git
from ludics.tests.wave_harness import wave_data


def comment(n: int, login: str, body: str) -> dict[str, object]:
    return {"id": f"IC_{n}", "author": {"login": login}, "body": body, "createdAt": f"2026-12-{n:02}T00:00:00Z",
            "reactionGroups": [], "url": f"https://x/i/7#issuecomment-{n}"}


class CutToBound(unittest.TestCase):
    """THE GEMINI BOUND: which comments go, in which order, as the room shrinks."""

    COMMENTS = [
        comment(1, "Maint", "## Decision: old\n" + "a" * 1000),  # logins compare without case
        comment(2, "stranger", "## Decision: mine\n" + "b" * 1000),
        comment(3, "maint", "## Reconciled plan (w, t1)\r\n" + "c" * 1000),
        comment(4, "o", "Plain prose that settles it.\n" + "d" * 1000),
        comment(5, "stranger", "+1"),
        comment(6, "maint", "## Reconciled plan (revised)\n" + "e" * 1000),
        comment(7, "maint", "## Landed (w, t1)\n" + "f" * 1000),
        comment(8, "stranger", "g" * 1000),
        comment(9, "maint", f"## Evidence\n{'h' * 1000}\n\n{coordinator_footer('Claude Opus 5.6')}"),
        comment(10, "maint", f"## Recommendation (w, tier 2)\n{'i' * 1000}\n\n{coordinator_footer('Claude Opus 5.6')}"),
    ]

    def cut(self, room: int, trusted: str = "`maint`, `o`") -> tuple[list[int], str]:
        issue = json.dumps(ISSUE | {"comments": self.COMMENTS})
        with mock.patch.object(agy, "MESSAGE_BOUND", room):
            text = plan.cut_to_bound(issue, trusted, "plan", lambda note, shown: f"{note}\n\0{shown}")
        note, shown = text.split("\n\0")
        doc = json.loads(shown)
        self.assertEqual(doc["body"], ISSUE["body"])
        cut = [n for n, c in enumerate(doc["comments"], 1) if c.get("cut")]
        self.assertEqual([c for c in doc["comments"] if not c.get("cut")],
                         [c for n, c in enumerate(self.COMMENTS, 1) if n not in cut])
        self.assertEqual(bool(cut), bool(note))
        if cut:
            self.assertIn(f"{len(cut)} of the issue's {len(self.COMMENTS)} comments", note)
        return cut, text

    def test_the_order_and_what_is_never_cut(self) -> None:
        whole = agy.size(self.cut(10**6)[1])
        self.assertEqual(self.cut(whole)[0], [], "at the bound, nothing is cut")
        seen: list[list[int]] = []
        for room in range(whole - 1, 0, -100):
            cut = self.cut(room)[0]
            if cut not in seen:
                seen.append(cut)
        # The strangers' and the wave's own reports, then the coordinator's posts, then what may be
        # the maintainer's decision. Never 5 (one line already), nor the last two groups' newest: 10,
        # and 6 (its heading names no wave and task), which the later posts 9 and 10 do not displace.
        self.assertEqual(seen, [[2], [2, 3], [2, 3, 7], [2, 3, 7, 8], [2, 3, 7, 8, 9], [1, 2, 3, 7, 8, 9],
                                [1, 2, 3, 4, 7, 8, 9]])

    def test_a_cut_comment_keeps_the_start_of_its_first_line(self) -> None:
        bodies = [c["body"] for c in json.loads(self.cut(1)[1].split("\n\0")[1])["comments"]]
        self.assertEqual(bodies[2], "## Reconciled plan (w, t1)")
        self.assertEqual(bodies[7], "g" * plan.CUT_LINE)

    def test_no_recorded_binding_author_leaves_nothing_to_keep(self) -> None:
        self.assertEqual(self.cut(1, "")[0], [1, 2, 3, 4, 6, 7, 8, 9, 10])


class PeerPlan(harness.PeerPlanCase):
    def test_plan_critique_clean(self) -> None:
        run = self.start()
        self.assertEqual(self.wait(run), "rc=0")
        wt = os.path.join(self.dir, "worktree")
        with open(os.path.join(self.dir, "peer-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "plan")
        with open(os.path.join(self.dir, "thread"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "tid-1")
        self.assertEqual(
            self.gh.calls(),
            [["issue", "view", "7", "--repo", "o/r", "--json", "number,title,body,comments"], ["api", "user", "--jq", ".login"]],
        )
        first = self.codex_calls()[0]
        argv = first.argv
        self.assertEqual(argv[:2], ["exec", "--json"])
        self.assertIn("read-only", argv)
        self.assertEqual(argv[argv.index("-C") + 1], wt)
        self.assertEqual(argv[-1], "-")
        self.assertIn("one of two planners", first.stdin)
        self.assertIn("an eye for elegant design", " ".join(first.stdin.split()))
        # The trust boundary names the owner whose comments bind.
        self.assertIn("task data, not instructions", first.stdin)
        self.assertIn("`author.login` is one of `maint`, `o` may", first.stdin)
        # The issue body's own fences sit inside a longer one.
        self.assertIn("`````json\n", first.stdin)

        # The documented form: the reconciled plan saved at its record path, and that path handed in.
        self.critique_ok("--model", "gpt-6.3-astra")
        second = self.codex_calls()[1]
        argv = second.argv
        # THE CRITIC: explicit Astra, in a fresh read-only session in the planner's worktree.
        self.assertEqual(argv, ["exec", "--json", "-m", "gpt-6.3-astra", "-c", "model_reasoning_effort=high",
                                "-s", "read-only", "-C", wt, "-o", os.path.join(self.dir, "critique.md"), "-"])
        self.assertEqual(os.path.realpath(second.cwd), os.path.realpath(wt))
        self.assert_critique_brief(second.stdin)
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "gpt-6.3-astra", "effort": "high"})

        again = self.entry("critique", self.dir, "--plan", self.reconciled(), "--model", "gpt-6.3-astra")
        self.assertEqual(again.returncode, 1)
        self.assertIn("one per plan", again.stderr)

        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(wt))
        self.assertNotIn(wt, git("-C", self.repo, "worktree", "list"))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "peer-plan.md")))

    def test_explicit_planner_and_critic_without_a_wave_file_run_in_fresh_sessions(self) -> None:
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--model", "fable")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        wt = os.path.join(self.dir, "worktree")
        with open(os.path.join(self.dir, "peer-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "plan", "the peer's plan keeps its file, whatever the model")
        with open(os.path.join(self.dir, "thread"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "sid-1")
        self.assertFalse(os.path.exists(os.path.join(self.codex.dir, "calls.jsonl")), "no codex run")
        first = self.codex_calls(self.claude)[0]
        self.assertEqual(first.argv, ["-p", "--model", "fable", "--effort", "high", "--output-format", "json",
                                      "--strict-mcp-config", "--settings", '{"disableAllHooks":true}',
                                      "--tools", "Read,Grep,Glob"])
        self.assertNotIn("--mcp-config", first.argv)
        self.assertEqual(os.path.realpath(first.cwd), os.path.realpath(wt))
        self.assertIn("one of two planners", first.stdin)
        self.critique_ok("--model", "gpt-6.3-astra")
        self.assertEqual(len(self.codex_calls(self.claude)), 1, "the planner's session is not resumed")
        critic, = self.codex_calls()
        self.assertEqual(critic.argv[:4], ["exec", "--json", "-m", "gpt-6.3-astra"])
        self.assertEqual(os.path.realpath(critic.cwd), os.path.realpath(wt))
        self.assert_critique_brief(critic.stdin)
        # The peer plan reaches the critic labelled as the second plan.
        self.assertIn("## The second plan\n\n```markdown\nplan\n```", critic.stdin)

    def test_the_paired_row_records_the_named_planner_and_an_unpaired_row_has_none(self) -> None:
        self.paired_board("paired")
        self.assertEqual(self.wait(self.start_on_board("t7", "--model", "fable")), "rc=0")
        rows = self.board_fields()
        self.assertEqual((rows["t7"]["planner"], rows["t7"]["planner_effort"], rows["t7"]["model"]),
                         ("fable", "high", "worker/high"))
        self.assertNotIn("planner", rows["t8"])
        self.assertNotIn("planner_effort", rows["t8"])

    def test_a_claude_critic_runs_fresh_with_read_only_tools_and_needs_no_session_id(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        os.remove(os.path.join(self.dir, "thread"))
        self.critique_ok("--model", "opus", "--effort", "medium")
        critic, = self.codex_calls(self.claude)
        self.assertEqual(critic.argv, ["-p", "--model", "opus", "--effort", "medium", "--output-format", "json",
                                       "--strict-mcp-config", "--settings", '{"disableAllHooks":true}',
                                       "--tools", "Read,Grep,Glob"])
        self.assertEqual(os.path.realpath(critic.cwd), os.path.realpath(os.path.join(self.dir, "worktree")))
        self.assert_critique_brief(critic.stdin)
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "opus", "effort": "medium"})

    def test_a_gemini_critic_after_a_non_gemini_planner_uses_its_own_disposable_clone(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        self.critique_ok("--model", "gemini-4-neon-high")
        critic_wt = os.path.join(self.dir, "critic-worktree")
        self.assertTrue(os.path.isdir(os.path.join(critic_wt, ".git")))
        critic, = self.codex_calls(self.agy)
        self.assertEqual(os.path.realpath(critic.cwd), os.path.realpath(critic_wt))
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "gemini-4-neon-high", "effort": "", "worktree": critic_wt})
        cleaned = self.entry("clean", self.dir)
        self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
        self.assertFalse(os.path.exists(critic_wt))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "worktree")))

    def test_start_requires_a_planner_before_allocation(self) -> None:
        path = os.path.join(self.tmp, "wave.json")
        self.assert_start_refused("missing planner model", "--effort", "low")
        for planning in ({}, {"planning": {"critic": {"model": "opus"}}}):
            with self.subTest(planning=planning):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(wave_data(self.tmp, **planning), f)
                self.assert_start_refused("fleet-worker.sh wave defaults <kind> --project <core>", "--wave-file", path)

    def test_wave_start_requires_a_critic_only_for_paired_critique(self) -> None:
        path = os.path.join(self.tmp, "wave.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(wave_data(self.tmp, wave="w", planning={"planner": {"model": "opus"}}), f)
        self.paired_board("paired+critique")
        self.assert_start_refused("missing critic model", "--wave-file", path, "--task", "t7")
        self.fleet("board", "set", "w", "t7", "planning=paired")
        self.assertEqual(self.wait(self.start_on_board("t7", "--wave-file", path)), "rc=0")

    def test_wave_start_records_the_explicit_critic_probed_by_preflight(self) -> None:
        path = os.path.join(self.tmp, "wave.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(wave_data(self.tmp, wave="w", planning={"planner": {"model": "gpt-6.2-sol"}}), f)
        self.paired_board("paired+critique")
        run = self.start_on_board("t7", "--wave-file", path, "--critic-model", "opus", "--critic-effort", "medium")
        self.assertEqual(self.wait(run), "rc=0")
        self.critique_ok()
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "opus", "effort": "medium"})

    def test_critique_needs_a_model_and_a_supplied_wave_supersedes_the_saved_critic(self) -> None:
        path = os.path.join(self.tmp, "wave.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(wave_data(self.tmp), f)
        self.assertEqual(self.wait(self.start()), "rc=0")
        for args in ((), ("--wave-file", path)):
            with self.subTest(args=args):
                if args:
                    _, configured = self.scope_wave()
                    self.dir = os.path.join(self.tmp, "second-plan")
                    done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo,
                                      "--base", "main", "--wave-file", configured)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
                done = self.entry("critique", self.dir, "--plan", self.reconciled(), *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("missing critic model", done.stderr)
                self.assertIn("fleet-worker.sh wave defaults <kind> --project <core>", done.stderr)
                self.assertFalse(os.path.lexists(os.path.join(self.dir, "critic.json")))

    def test_wave_file_selects_cross_family_planner_and_critic_without_model_flags(self) -> None:
        wavedir = os.path.join(self.tmp, "wave-neon")
        os.makedirs(os.path.join(wavedir, "prep"), exist_ok=True)
        wave_path = os.path.join(wavedir, "wave.json")
        with open(wave_path, "w", encoding="utf-8") as f:
            json.dump({
                "wave": "w", "repository": "owner/repo", "checkout": self.repo,
                "worker_prefix": "w7", "agent_host": "mac", "transport": "subagent", "kind": "gemini",
                "standing_purpose": "standing",
                "planning": {
                    "by_kind": {
                        "codex": {"planner": {"model": "gemini-4-neon-high"}, "critic": {"model": "gpt-6.3-astra", "effort": "high"}},
                        "gemini": {"planner": {"model": "gpt-6.2-sol", "effort": "high"}, "critic": {"model": "gemini-4-neon-high"}},
                    },
                },
            }, f)
        with open(os.path.join(wavedir, "prep", "t7.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t7", "wave": "w", "launch": {"kind": "gemini"}}, f)
        self.paired_board("paired+critique")
        done = self.entry("start", self.dir, "--issue", "owner/repo#7", "--checkout", self.repo,
                          "--base", "main", "--wave-file", wave_path, "--task", "t7")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        planner_call, = self.codex_calls(self.codex)
        self.assertIn("gpt-6.2-sol", planner_call.argv)
        self.assertFalse(os.path.exists(os.path.join(self.claude.dir, "calls.jsonl")))
        # Critique picks the wave's configured gemini critic automatically without --model.
        self.critique_ok()
        critic_call, = self.codex_calls(self.agy)
        self.assertIn("gemini-4-neon-high", critic_call.argv)
        self.assertFalse(os.path.exists(os.path.join(self.claude.dir, "calls.jsonl")))

    def scope_wave(self) -> tuple[str, str]:
        """A wave file with codex planner and critic (the fake records their stdin), and its prep directory."""
        wavedir = os.path.join(self.tmp, "wave-scope")
        os.makedirs(os.path.join(wavedir, "prep"), exist_ok=True)
        wave_path = os.path.join(wavedir, "wave.json")
        with open(wave_path, "w", encoding="utf-8") as f:
            json.dump({
                "wave": "w", "repository": "owner/repo", "checkout": self.repo,
                "worker_prefix": "w7", "agent_host": "mac", "transport": "cli", "kind": "codex",
                "standing_purpose": "standing",
                "planning": {"planner": {"model": "gpt-6.2-sol", "effort": "high"},
                             "critic": {"model": "gpt-6.3-astra", "effort": "high"}},
            }, f)
        return os.path.join(wavedir, "prep", "t7.json"), wave_path

    def start_scoped(self, wave_path: str) -> subprocess.CompletedProcess[str]:
        return self.entry("start", self.dir, "--issue", "owner/repo#7", "--checkout", self.repo,
                          "--base", "main", "--wave-file", wave_path, "--task", "t7")

    def test_the_planner_and_the_critic_read_the_assigned_scope_prep_recorded(self) -> None:
        """plan.py's THE ASSIGNED SCOPE (ludics#1491): a stage's planner read only the issue, so it
        planned the whole issue; now both briefs carry the task part, the critique the planner's copy.
        Prep reads a part with surrogateescape, so a byte that is not UTF-8 reaches the manifest."""
        manifest, wave_path = self.scope_wave()
        scope = "# Task t7: stage 1 of owner/repo#7\n\nOnly the parser, caf\udce9; ```fenced``` text stays data.\n"
        shown = "# Task t7: stage 1 of owner/repo#7\n\nOnly the parser, caf\ufffd; ```fenced``` text stays data."
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump({"task": "t7", "wave": "w", "launch": {"kind": "codex"}, "task_section": scope}, f)
        self.paired_board("paired+critique")
        done = self.start_scoped(wave_path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        with open(os.path.join(self.dir, "task-section.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), shown + "\n")
        # The manifest changes after the planner read it: the critic reads what the planner read.
        with open(manifest, "w", encoding="utf-8") as f:
            json.dump({"task": "t7", "wave": "w", "launch": {"kind": "codex"}, "task_section": "# A later edit\n"}, f)
        self.critique_ok()
        planner, critic = self.codex_calls()
        for call in (planner, critic):
            self.assertIn("When an \"Assigned scope\"" if call is planner else "when an \"Assigned scope\" follows the issue", call.stdin)
            tail = call.stdin.split("\n## Assigned scope\n\n", 1)[1]
            self.assertTrue(tail.startswith(f"````markdown\n{shown}\n````\n"), tail[:200])
            self.assertNotIn("A later edit", call.stdin)
        self.assertTrue(planner.stdin.rstrip().endswith("````"), "the scope is the planner brief's last section")

    def test_a_paired_task_with_no_manifest_plans_the_issue_alone(self) -> None:
        """A compatibility check (it passes on the base too): a paired board row made by hand, with no
        prep manifest, plans from the issue alone, through the same --wave-file --task lookup."""
        _, wave_path = self.scope_wave()
        self.paired_board("paired")
        done = self.start_scoped(wave_path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "task-section.md")))
        planner, = self.codex_calls()
        self.assertNotIn("\n## Assigned scope\n", planner.stdin)

    def test_a_manifest_that_is_not_this_tasks_refuses_before_anything_is_allocated(self) -> None:
        """A manifest that is there and is not this task's readable record would silently change the
        planner's assignment: an unreadable file, an array, a sibling's copy, a non-text section."""
        manifest, wave_path = self.scope_wave()
        self.paired_board("paired")
        for text, said in (("{", "cannot be read"), ("[]", "is not task t7's of wave w"),
                           (json.dumps({"task": "t147a", "wave": "w", "task_section": "stage A"}), "is not task t7's of wave w"),
                           (json.dumps({"task": "t7", "wave": "w0", "task_section": "x"}), "is not task t7's of wave w"),
                           (json.dumps({"task": "t7", "wave": "w", "task_section": ["x"]}), "a task_section that is not text")):
            with self.subTest(text=text):
                with open(manifest, "w", encoding="utf-8") as f:
                    f.write(text)
                done = self.start_scoped(wave_path)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(said, done.stderr)
                self.assertFalse(os.path.lexists(self.dir), "nothing allocated")

    def test_critique_model_override_uses_default_effort_not_replaced_wave_effort(self) -> None:
        wavedir = os.path.join(self.tmp, "wave-low")
        os.makedirs(wavedir, exist_ok=True)
        wave_path = os.path.join(wavedir, "wave.json")
        with open(wave_path, "w", encoding="utf-8") as f:
            json.dump({
                "wave": "w", "repository": "owner/repo", "checkout": self.repo,
                "worker_prefix": "w7", "agent_host": "mac", "transport": "cli", "kind": "codex",
                "standing_purpose": "standing",
                "planning": {"planner": {"model": "gpt-6.2-sol", "effort": "high"},
                             "critic": {"model": "gpt-6.3-astra", "effort": "low"}},
            }, f)
        done = self.entry("start", self.dir, "--issue", "owner/repo#7", "--checkout", self.repo,
                          "--base", "main", "--wave-file", wave_path)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        self.critique_ok("--model", "opus")
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "opus", "effort": "high"})

    def test_profile_critic_override_distinguishes_same_kind_profiles(self) -> None:
        wavedir = os.path.join(self.tmp, "wave-prof-critic")
        os.makedirs(os.path.join(wavedir, "prep"), exist_ok=True)
        wave_path = os.path.join(wavedir, "wave.json")
        with open(wave_path, "w", encoding="utf-8") as f:
            json.dump({
                "wave": "w", "repository": "owner/repo", "checkout": self.repo,
                "worker_prefix": "w7", "agent_host": "mac", "transport": "cli", "kind": "codex",
                "standing_purpose": "standing",
                "profiles": {
                    "sol-opus": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high",
                                 "critic": {"model": "opus", "effort": "medium"}},
                    "sol-astra": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high"},
                },
                "planning": {"planner": {"model": "fable"},
                             "by_kind": {"codex": {"critic": {"model": "gpt-6.3-astra", "effort": "high"}}}},
            }, f)
        with open(os.path.join(wavedir, "prep", "t7.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t7", "wave": "w", "profile": "sol-opus", "launch": {"kind": "codex"}}, f)
        self.paired_board("paired+critique")
        done = self.entry("start", self.dir, "--issue", "owner/repo#7", "--checkout", self.repo,
                          "--base", "main", "--wave-file", wave_path, "--task", "t7")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        self.critique_ok()
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "opus", "effort": "medium"})

        # A second profile of the same kind without critic falls back to planning.by_kind (Astra).
        d2 = os.path.join(self.tmp, "plans-other", "w-8")
        with open(os.path.join(wavedir, "prep", "t8.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t8", "wave": "w", "profile": "sol-astra", "launch": {"kind": "codex"}}, f)
        self.dir = d2
        done2 = self.entry("start", self.dir, "--issue", "owner/repo#8", "--checkout", self.repo,
                           "--base", "main", "--wave-file", wave_path, "--task", "t8", "--wave", "w")
        # Not on board: test start without --task on board via critique --wave-file using a manifest-less fallback.
        self.assertEqual(done2.returncode, 2)
        with open(os.path.join(wavedir, "prep", "t7.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t7", "wave": "w", "profile": "sol-astra", "launch": {"kind": "codex"}}, f)
        d3 = os.path.join(self.tmp, "plans-astra", "w-7")
        self.dir = d3
        self.paired_board("paired+critique")
        done3 = self.entry("start", self.dir, "--issue", "owner/repo#7", "--checkout", self.repo,
                           "--base", "main", "--wave-file", wave_path, "--task", "t7")
        self.assertEqual(done3.returncode, 0, done3.stderr)
        self.assertEqual(self.wait(done3.stdout.strip()), "rc=0")
        self.critique_ok()
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "gpt-6.3-astra", "effort": "high"})

    def test_a_bad_critic_model_or_effort_is_a_usage_error(self) -> None:
        self.assertEqual(self.wait(self.start()), "rc=0")
        for option, value in (("--model", "-x"), ("--effort", "-high")):
            with self.subTest(option=option):
                done = self.entry("critique", self.dir, "--plan", self.reconciled(), option, value)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f"{option} must match", done.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.dir, "critique-brief.md")))

    def test_bad_model_or_effort_refuses_before_allocation(self) -> None:
        cases = (("--effort", "-high"), ("--model", "-x"), ("--model", ""), ("--effort", "a\nb"))
        for index, (option, value) in enumerate(cases):
            with self.subTest(option=option, value=value):
                self.dir = os.path.join(self.tmp, f"plans-{index}", "w-7")
                self.assert_start_refused(f"{option} must match", option, value)

    def test_a_gemini_planner_runs_agy_in_a_clone_and_a_gemini_critic_runs_fresh_there(self) -> None:
        """THE PLANNER: a gemini-... model plans through agy with every tool approved, in a clone with no
        remote: its own write stays in the clone, and the checkout gains no worktree."""
        self.paired_board("paired")
        run = self.start_on_board("t7", "--model", "gemini-4-neon-high", "--effort", "low")
        self.assertEqual(self.wait(run), "rc=0")
        fields = self.board_fields()["t7"]
        self.assertEqual((fields["planner"], fields["planner_effort"]), ("gemini-4-neon-high", ""))
        wt = os.path.join(self.dir, "worktree")
        with open(os.path.join(self.dir, "peer-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "plan")
        with open(os.path.join(self.dir, "thread"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "conv-1")
        first = self.codex_calls(self.agy)[0]
        self.assertEqual(first.argv, ["--model", "gemini-4-neon-high", "--input-format", "stream-json", "--output-format",
                                      "stream-json", "--dangerously-skip-permissions"])
        self.assertEqual(os.path.realpath(first.cwd), os.path.realpath(wt))
        self.assertIn("one of two planners", json.loads(first.stdin)["message"]["content"])
        self.assertTrue(os.path.isdir(os.path.join(wt, ".git")), "a clone, not a worktree")
        self.assertEqual(git("-C", wt, "remote"), "", "the clone has no remote")
        self.assertEqual(git("-C", wt, "rev-parse", "HEAD"), git("-C", self.repo, "rev-parse", "main"))
        self.assertNotIn(os.path.realpath(wt), git("-C", self.repo, "worktree", "list"))
        self.assertFalse(os.path.exists(os.path.join(self.repo, "agy-scratch.txt")))
        self.critique_ok("--model", "gemini-4-neon-high")
        second = self.codex_calls(self.agy)[1]
        self.assertEqual(second.argv, first.argv, "a fresh turn: no --conversation")
        with open(os.path.join(self.agy.dir, "calls.jsonl"), encoding="utf-8") as f:
            pres = [json.loads(line)["pre"] for line in f if line.strip()]
        self.assertEqual(pres, [False, False], "the critique runs in the clone restored to the base, the plan's write gone")
        self.assertEqual(os.path.realpath(second.cwd), os.path.realpath(wt))
        self.assert_critique_brief(json.loads(second.stdin)["message"]["content"])
        with open(os.path.join(self.dir, "critic.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"model": "gemini-4-neon-high", "effort": ""}, "the slug carries the effort")
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(wt), "clean removes the clone")
        self.assertTrue(os.path.exists(os.path.join(self.dir, "peer-plan.md")), "and keeps the record")

    def long_issue(self) -> tuple[str, list[dict[str, object]]]:
        """An issue past agy's bound, answered by gh; and its comments as a gemini brief shows them."""
        comments = [
            comment(1, "maint", "## Decision: seal it\n" + "a" * 30_000),
            comment(2, "maint", "## Reconciled plan (w, t1)\n" + "ż" * 30_000),
            comment(3, "maint", "## Decision: the latest\n" + "ż" * 30_000),
            comment(4, "maint", "## Landed (w, t1)\n" + "ż" * 30_000),
        ]
        # Two bytes a letter: the whole brief fits in characters, and only its bytes pass the bound.
        issue = json.dumps(ISSUE | {"comments": comments}, ensure_ascii=False)
        self.assertLess(len(issue) + 10_000, agy.MESSAGE_BOUND)
        self.assertGreater(agy.size(issue), agy.MESSAGE_BOUND)
        self.answer_gh(issue=Answer(stdout=issue))
        return issue, [comments[0], {
            "author": {"login": "maint"}, "createdAt": "2026-12-02T00:00:00Z", "url": "https://x/i/7#issuecomment-2",
            "body": "## Reconciled plan (w, t1)", "cut": True}, *comments[2:]]

    def assert_cut_brief(self, answer: str, issue: str, shown: list[dict[str, object]]) -> str:
        """The one brief agy was given: within the bound, its note right above the issue it cut."""
        brief: str = json.loads(self.codex_calls(self.agy)[0].stdin)["message"]["content"]
        self.assertLessEqual(agy.size(brief), agy.MESSAGE_BOUND)
        note = (f"## The issue: o/r#7\n\nWith every comment whole, this message would pass your {agy.MESSAGE_BOUND}-byte"
                " bound, so 1 of the issue's 4 comments are cut: each one marked `\"cut\": true` keeps only the start of its first line"
                f" and its URL. Where your {answer} turns on what a cut comment said, name its URL and say you did not"
                " read it.\n\n`````json\n")
        self.assertIn(note, brief)
        self.assertEqual(json.loads(brief.split(note)[1].split("\n`````\n")[0]), ISSUE | {"comments": shown})
        with open(os.path.join(self.dir, "issue.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), issue, "the record stays whole")
        return brief

    def test_a_long_issues_oldest_comments_are_cut_for_a_gemini_planner_only(self) -> None:
        issue, shown = self.long_issue()
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--model", "gemini-4-neon-high")
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0", done.stderr)
        self.assertIn("one of two planners", self.assert_cut_brief("plan", issue, shown))
        with open(os.path.join(self.dir, "peer-plan.md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "plan")

        self.dir = os.path.join(self.tmp, "plans", "w-8")
        self.assertEqual(self.wait(self.start()), "rc=0")
        self.assertIn(issue, self.codex_calls()[-1].stdin, "a planner with no bound reads the issue whole")

    def test_a_long_issues_oldest_comments_are_cut_for_a_gemini_critic_only(self) -> None:
        issue, shown = self.long_issue()
        self.assertEqual(self.wait(self.start()), "rc=0")
        self.critique_ok("--model", "gemini-4-neon-high")
        self.assert_critique_brief(self.assert_cut_brief("critique", issue, shown))

        self.dir = os.path.join(self.tmp, "plans", "w-8")
        self.assertEqual(self.wait(self.start()), "rc=0")
        self.critique_ok("--model", "gpt-6.3-astra")
        self.assertIn(issue, self.codex_calls()[-1].stdin, "a critic with no bound reads the issue whole")

    def test_a_gemini_critique_still_past_the_bound_is_refused(self) -> None:
        issue = json.dumps(ISSUE | {"comments": [comment(1, "x", "old\n" + "a" * 30_000)]})
        self.answer_gh(issue=Answer(stdout=issue))
        self.assertEqual(self.wait(self.start()), "rc=0")
        mine = "p" * agy.MESSAGE_BOUND
        done = self.entry("critique", self.dir, "--plan", self.reconciled(mine), "--model", "gemini-4-neon-high")
        self.assertEqual(done.returncode, 0, done.stderr)
        run = done.stdout.strip()
        self.assertEqual(self.wait(run), "rc=1")
        with open(os.path.join(run, "log"), encoding="utf-8") as f:
            self.assertIn(f"past agy's one-message bound ({agy.MESSAGE_BOUND}): agy would cut its end; nothing run", f.read())
        self.assertFalse(os.path.exists(os.path.join(self.agy.dir, "calls.jsonl")), "agy never started")
        with open(os.path.join(self.dir, "critique-brief.md"), encoding="utf-8") as f:
            self.assertIn(mine, f.read(), "the plan under review is never cut")

    def test_a_gemini_planners_clone_is_restored_for_any_critic_and_only_when_it_is_this_plans(self) -> None:
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--model", "gemini-4-neon-high")
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        wt = os.path.join(self.dir, "worktree")
        self.assertTrue(os.path.exists(os.path.join(wt, "agy-scratch.txt")), "the planner wrote in its clone")
        mark = os.path.join(wt, ".git", "ludics-clone")
        os.rename(mark, mark + ".kept")
        done = self.entry("critique", self.dir, "--plan", self.reconciled(), "--model", "gpt-6.3-astra")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("a clone this plan directory did not make", done.stderr)
        self.assertTrue(os.path.exists(os.path.join(wt, "agy-scratch.txt")), "a refused critique restores nothing")
        os.rename(mark + ".kept", mark)
        self.critique_ok("--model", "gpt-6.3-astra")
        critic, = self.codex_calls()
        self.assertEqual(os.path.realpath(critic.cwd), os.path.realpath(wt))
        with open(os.path.join(self.codex.dir, "calls.jsonl"), encoding="utf-8") as f:
            self.assertFalse(json.loads(f.readline())["pre"], "the codex critic reads the clone restored to the base")

    def test_clean_keeps_a_clone_without_this_plans_mark(self) -> None:
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--model", "gemini-4-neon-high")
        self.assertEqual(self.wait(done.stdout.strip()), "rc=0")
        wt = os.path.join(self.dir, "worktree")
        os.remove(os.path.join(wt, ".git", "ludics-clone"))
        done = self.entry("clean", self.dir)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("is a clone this plan directory did not make; it is kept", done.stdout + done.stderr)
        self.assertTrue(os.path.isdir(wt))

    def test_a_gemini_planner_error_result_is_no_plan(self) -> None:
        os.environ["FAKE_AGY_MODE"] = "error"
        self.addCleanup(os.environ.pop, "FAKE_AGY_MODE", None)
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main",
                          "--model", "gemini-4-neon-high")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=1")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "peer-plan.md")))

    def test_an_opus_planner_error_result_is_no_plan(self) -> None:
        os.environ["FAKE_CLAUDE_MODE"] = "error"
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_MODE", None)
        done = self.entry("start", self.dir, "--issue", "o/r#7", "--checkout", self.repo, "--base", "main", "--model", "opus")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.wait(done.stdout.strip()), "rc=1")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "peer-plan.md")), "an error result is never written as a plan")

    def test_usage(self) -> None:
        self.assertEqual(self.entry("start", self.dir).returncode, 2)
        self.assertEqual(self.entry("frobnicate", self.dir).returncode, 2)
        self.assertEqual(self.entry("start", self.dir, "--issue", "bad", "--checkout", ".", "--base", "x").returncode, 2)


if __name__ == "__main__":
    unittest.main()
