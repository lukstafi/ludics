"""``pr-review.sh merge-build`` (prreview/mergedry.py, #751) end to end: the merge build alone, for two
revisions in a checkout, with no call to GitHub.

The fixture is mergebuild_harness.Repo. test_prreview_mergebuild.py holds the build that ``merge`` runs;
this part is a module of its own so that the two fall in different shards (#2160).
"""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import IO

from ludics import grammar
from ludics.prreview import mergebuild, runevidence
from ludics.tests.mergebuild_harness import REMOTE_URLS, Repo, git

_GH_FAIL = """#!/bin/sh
printf '%s\n' "$*" >>"$(dirname "$0")/gh-calls"
echo "gh: no network in this test" >&2
exit 1
"""


class DryRun(Repo):
    """``merge-build`` (#751): the build alone, for two revisions in a checkout."""

    def dry(self, *args: str, repo: str = "", cwd: str | None = None,
            extra_env: dict[str, str] | None = None, out: IO[str] | None = None) -> subprocess.CompletedProcess[str]:
        bindir = os.path.join(self.dir, "bin")
        os.makedirs(bindir, exist_ok=True)
        gh = os.path.join(bindir, "gh")
        with open(gh, "w", encoding="utf-8") as f:
            f.write(_GH_FAIL)
        os.chmod(gh, 0o755)
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SHIP_PR_", "LUDICS_"))}
        env.update({"PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "REPO": repo,
                    "SHIP_PR_API_ATTEMPTS": "1", "SHIP_PR_API_BACKOFF": "0",
                    "SHIP_PR_STATE_DIR": os.path.join(self.dir, "state")})
        if extra_env:
            env.update(extra_env)
        return subprocess.run([os.path.join(root, "ship-pr", "scripts", "pr-review.sh"), "merge-build", *args],
                              stdout=out or subprocess.PIPE, stderr=subprocess.STDOUT if out else subprocess.PIPE,
                              text=True, env=env, cwd=cwd or self.clone, check=False)

    def gh_calls(self) -> str:
        path = os.path.join(self.dir, "bin", "gh-calls")
        return self.read(path) if os.path.exists(path) else ""

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as f:
            return f.read()

    def config(self, text: str) -> str:
        path = os.path.join(self.dir, "merge-build.cfg")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def fetched(self) -> None:
        git(self.clone, "fetch", "-q", "origin", "refs/pull/7/head:refs/remotes/origin/pr7", "main:refs/remotes/origin/main")

    def test_two_prompt_edits_fit_separately_and_refuse_together(self) -> None:
        from ludics.tests.test_checkprompts_cli_checks import CP, NOTES_REF, ceilings_tree

        fixture = os.path.join(self.dir, "prompts")
        ceilings_tree(fixture, "one\ntwo\nthree\n", {NOTES_REF: 4})
        shutil.copytree(fixture, self.work, dirs_exist_ok=True)
        # Run the real checker against the candidate's root without vendoring the package.
        check = Path(self.work, "scripts/check-prompts.sh")
        check.write_text(f"#!/bin/sh\nexec {shlex.quote(CP)} .\n")
        check.chmod(0o755)
        git(self.work, "add", ".")
        git(self.work, "commit", "-qm", "ceiling four")
        notes = Path(self.work, NOTES_REF)
        notes.write_text("one\ntwo\nthree four\n")
        git(self.work, "commit", "-qam", "head")
        head = git(self.work, "rev-parse", "HEAD")
        subprocess.run([check], cwd=self.work, check=True)
        git(self.work, "switch", "-q", "--detach", "HEAD~1")
        config = str(Path(__file__).resolve().parents[3] / mergebuild.CONFIG_FILE)
        args = ("--base", "HEAD", "--head", head, "--config", config)
        Path(self.work, "unrelated").touch()
        git(self.work, "add", "unrelated")
        git(self.work, "commit", "-qm", "no prompt change")
        skipped = self.dry(*args, cwd=self.work)
        self.assertEqual(skipped.returncode, 0, skipped.stderr)
        self.assertIn("no build", skipped.stdout)
        self.assertNotIn("merge commit", skipped.stdout)
        # #2030: the read a worker makes before a confirm, by the same trigger.
        early = self.dry("--recheck-only", *args, cwd=self.work)
        self.assertEqual(early.returncode, 0, early.stderr)
        self.assertNotIn("guard", early.stdout)
        notes.write_text("zero one\ntwo\nthree\n")
        git(self.work, "commit", "-qam", "base")
        subprocess.run([check], cwd=self.work, check=True)
        for flags in ((), ("--recheck-only",)):
            with self.subTest(flags=flags):
                done = self.dry(*flags, *args, cwd=self.work)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(NOTES_REF, done.stderr)
                self.assertIn("5 words, over its ceiling of 4", done.stderr)
                self.assertIn("guard failed", done.stderr)

    def test_a_second_checkout_is_refused_before_anything_is_read(self) -> None:
        # ludics#1759: the last -C no longer silently wins.
        done = self.dry("--base", "origin/main", "--head", "origin/main", "-C", self.clone, "-C", self.dir)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("merge-build: -C is given twice", done.stderr)
        self.assertEqual(self.gh_calls(), "")

    def test_a_config_above_this_grammar_is_refused_on_its_floor(self) -> None:
        head, _ = self.sides("hook", "seam() { :; }")
        self.fetched()
        cfg = self.config("requires-grammar 99\ncommand true\ninput *.sh\nstop-grace 30\n")
        done = self.dry("--base", "origin/main", "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn(f"merge-build: {cfg} requires ship-pr-merge-build grammar 99 (line 1), and this pr-review reads"
                      f" grammar {grammar.VERSION}: refresh this box's skills checkout", done.stderr)
        self.assertNotIn("stop-grace", done.stderr)
        self.assertNotIn("PASSED", done.stdout)

    def test_a_clash_is_refused_and_a_compatible_pair_passes(self) -> None:
        head, tip = self.sides("hook", "seam() { :; }")
        self.fetched()
        cfg = self.config("command sh ./api.sh\ninput *.sh\ntimeout 60\n")
        refs = self.refs()
        done = self.dry("--base", "origin/main", "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"base origin/main = {tip}", done.stdout)
        self.assertIn("1 build input(s) changed on both sides: api.sh", done.stdout)
        self.assertIn("FAILED", done.stdout)
        self.assertIn("merge would REFUSE it", done.stderr)
        self.assertEqual(self.gh_calls(), "", "no gh call: no PR, no config read")
        self.assert_untouched(refs)
        compatible = self.config("command true\ninput *.sh\n")
        done = self.dry("--base", tip, "--head", head, "--config", compatible)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASSED", done.stdout)
        logs = Path(self.dir) / "state/merge-builds/logs"
        self.assertFalse(logs.exists(), "config-only runs have no retention directory")

        done = self.dry("--base", tip, "--head", head, "--config", compatible, repo="owner/repo")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        kept, = (logs / "owner--repo/dry-run" / head / tip / "build").glob("*/build.status")
        self.assertEqual(kept.read_text().strip(), "0")
        self.assertIn(f"retained log/status in {shlex.quote(str(kept.parent))}", done.stdout)

    def test_no_build_when_the_trigger_does_not_hold(self) -> None:
        head, tip = self.sides("hook", "seam() { :; }")
        self.fetched()
        cfg = self.config("command false\ninput *.ml\n")
        done = self.dry("--base", tip, "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("no build — none of the 1 path(s) changed on both sides is a build input (*.ml)", done.stdout)
        done = self.dry("--base", tip, "--head", tip, "--config", cfg)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("no build — the PR changed no path since their merge base, so no build is possible"
                      " (trigger same-input)", done.stdout)

    def test_a_comments_line_reads_a_comment_only_side_again(self) -> None:
        """#947: the dry run hands COMMENTS ONLY the drift's candidates (mergedry.py's
        ``comment_candidates(drift, config)``). A base that changed the shared build input in
        comments only is ``no build``, and under --plan-only ``no plan``: neither the failing
        command nor the refusing plan runs. Without the ``comments`` line the same pair is built,
        or planned, and refused."""
        self.commit_ml()
        head = self.ml_sides("let b = 3 (* two *)", "(* The library, reworded\n   over two lines. *)")
        self.fetched()
        built, planned = os.path.join(self.dir, "built"), os.path.join(self.dir, "planned")
        build = [f"command : >{shlex.quote(built)}; exit 1", "input *.ml"]
        plan = [*build, f"plan : >{shlex.quote(planned)}; echo 'ship-pr-merge-plan: unadmitted runtest'"]
        skipped = ("each of the 1 build input(s) changed on both sides (lib.ml) changed in comments only"
                   " on one side (comments *.ml)")
        refs = self.refs()
        for flags, word, lines, ran in (((), "build", build, built), (("--plan-only",), "plan", plan, planned)):
            with self.subTest(word=word):
                for marker in (built, planned):
                    if os.path.exists(marker):
                        os.remove(marker)
                cfg = self.config("\n".join([*lines, "comments *.ml", ""]))
                done = self.dry(*flags, "--base", self.tip, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"no {word} — {skipped}", done.stdout)
                self.assertFalse(os.path.exists(built), "the command never ran")
                self.assertFalse(os.path.exists(planned), "the plan never ran")
                # The control: no comments line, so the same pair runs, and is refused.
                cfg = self.config("\n".join([*lines, ""]))
                done = self.dry(*flags, "--base", self.tip, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertTrue(os.path.exists(ran), f"the {word} ran")
                self.assertFalse(word == "plan" and os.path.exists(built), "--plan-only runs no command")
        self.assertEqual(self.gh_calls(), "", "no gh call: no PR, no config read")
        self.assert_untouched(refs)

    def test_recheck_only_builds_with_the_recheck_in_place_of_the_command(self) -> None:
        """#1963: the pair that merges cleanly and does not work is refused by ``recheck`` before any
        owed run is recorded: the plan that would refuse for that run, the full command and a guard
        that is not due stay out of it."""
        head, _ = self.sides("hook", "seam() { :; }")
        self.fetched()
        ran = Path(self.dir, "ran")
        note = f'printf "%s\\n" {{}} >> {shlex.quote(str(ran))}'
        recheck = f'printf "recheck %s %s\\n" "$SHIP_PR_MERGE_BASE_REF" "$SHIP_PR_MERGE_REFRESH" >> {shlex.quote(str(ran))}'
        rest = "\n".join([
            "requires-grammar 4",
            f"command {note.format('command')}", "input *.sh", f"guard {note.format('guard')}; exit 1", "guard-input *.md",
            f"plan {note.format('plan')}; echo 'ship-pr-merge-plan: unadmitted runtest'", "",
        ])
        pair = ("--base", "origin/main", "--head", head)
        cfg = self.config(f"{rest}recheck {recheck}; sh ./api.sh\n")
        done = self.dry("--recheck-only", *pair, "--config", cfg)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("its recheck in place of its command, whatever the trigger, so the merge build still decides", done.stdout)
        self.assertIn("main alone PASSED", done.stdout)
        self.assertIn("though each side is green on its own", done.stderr)
        self.assertEqual(ran.read_text().splitlines(), ["recheck main 0"] * 2, "the merge, then the base alone")

        cfg = self.config(f"{rest}recheck {recheck}\n")
        done = self.dry("--recheck-only", *pair, "--config", cfg)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASSED", done.stdout)

        ran.unlink()
        done = self.dry("--recheck-only", *pair, "--config", self.config(rest))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("no recheck — no recheck line in the merge-build config", done.stdout)
        self.assertFalse(ran.exists(), "a config without a recheck line runs nothing")

        done = self.dry("--recheck-only", "--plan-only", *pair, "--config", cfg)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("--plan-only and --recheck-only are two separate runs", done.stderr)
        self.assertFalse(ran.exists())

    def test_recheck_only_runs_a_due_guard_first(self) -> None:
        """#2030: the guard merge would run after a confirm is run here before it, ahead of the recheck,
        and alone where the config has no recheck."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        ran = Path(self.dir, "ran")
        note = f"echo {{}} >> {shlex.quote(str(ran))}"
        guard = f"{note.format('guard')}; sh ./api.sh"
        for what, lines, rc, said in (
            ("both pass", (f"guard {guard}", f"recheck {note.format('recheck')}"), 0, ["guard", "recheck"]),
            ("the guard fails", (f"guard {guard}; exit 1", f"recheck {note.format('recheck')}"), 1, ["guard"]),
            ("the recheck fails", (f"guard {guard}", f"recheck {note.format('recheck')}; exit 1"), 1,
             ["guard", "recheck", "recheck"]),  # the merge, then the base alone
            ("no recheck, the guard passes", (f"guard {guard}",), 0, ["guard"]),
            ("no recheck, the guard fails", (f"guard {guard}; exit 1",), 1, ["guard"]),
        ):
            with self.subTest(what=what):
                ran.unlink(missing_ok=True)
                cfg = self.config("\n".join(["requires-grammar 4", f"command {note.format('command')}", "input *.sh",
                                             "guard-input *.sh", *lines, ""]))
                done = self.dry("--recheck-only", "--base", tip, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                self.assertEqual(ran.read_text().split(), said)
                self.assertEqual("guard failed" in done.stderr, said == ["guard"] and rc == 1)
                self.assertEqual("no recheck — no recheck line" in done.stdout, len(lines) == 1)

    def test_recheck_only_ends_with_the_line_a_pr_owes(self) -> None:
        """#2275: whatever the verdict, after every other line; the full dry run's end is as it was."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        run = os.path.join(self.dir, "run-1")
        os.mkdir(run)
        log = os.path.join(run, "log")
        lead = f"merge-build --recheck-only: head {head}, base {tip} (origin/main), exit "
        pair = ("--base", "origin/main", "--head", head)
        for what, lines, rc in (("passed", "recheck true", 0),
                                ("the line states its batch, so the command has no run to add it to", 'recheck [ -z "${BG_RUN_DIR+x}" ]', 0),
                                ("failed", "recheck echo no; exit 1", 1),
                                ("nothing to run", "", 0), ("unread config", "nonsense", 2)):
            with self.subTest(what=what):
                args = ("--recheck-only", *pair, "--config", self.config(f"command true\ninput *.sh\n{lines}\n"))
                done = self.dry(*args, extra_env={"BG_RUN_DIR": run})
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                # The variable alone is another run's: this output is not in its log.
                self.assertEqual(done.stdout.splitlines()[-1], f"{lead}{rc}, {runevidence.NO_DIRECTORY}")
                with open(log, "w", encoding="utf-8") as out:
                    done = self.dry(*args, extra_env={"BG_RUN_DIR": run}, out=out)
                self.assertEqual(done.returncode, rc)
                said = self.read(log).splitlines()
                self.assertEqual(said[-1], f"{lead}{rc}, run directory {run}")
                self.assertEqual(sum(line.startswith("pr-review.sh: ") for line in said) > 0, rc != 0, said)
                Path(run, "rc").write_text(f"{rc}\n")
                Path(run, "cpid").write_text("1\n")
                self.assertEqual(runevidence.evidence(run), (f"{said[-1]}; {runevidence.ALONE}", True))
        plan = f"merge-build --plan-only: head {head}, base {tip} (origin/main), exit "
        for said, rc in (("admitted runtest", 0), ("unadmitted runtest", 1), ("unsupported", 3), ("", 0)):
            with self.subTest(plan=said):
                config = f"plan echo 'ship-pr-merge-plan: {said}'\n" if said else ""
                args = ("--plan-only", *pair, "--config", self.config(f"command true\ninput *.sh\n{config}"))
                with open(log, "w", encoding="utf-8") as out:
                    done = self.dry(*args, extra_env={"BG_RUN_DIR": run}, out=out)
                self.assertEqual(done.returncode, rc, self.read(log))
                Path(run, "rc").write_text(f"{rc}\n")
                self.assertEqual(runevidence.evidence(run), (f"{plan}{rc}, run directory {run}; {runevidence.ALONE}", True))
        # Two checks in one run, the first failed: the second's line is given as that check's alone. A batch after
        # them leaves nothing to give.
        with open(log, "w", encoding="utf-8") as out:
            for lines in ("recheck exit 1", "recheck true"):
                self.dry("--recheck-only", *pair, "--config", self.config(f"command true\ninput *.sh\n{lines}\n"),
                         extra_env={"BG_RUN_DIR": run}, out=out)
        Path(run, "rc").write_text("0\n")
        self.assertEqual(self.read(log).count(lead), 2)
        self.assertEqual(runevidence.evidence(run), (f"{lead}0, run directory {run}; {runevidence.ALONE}", True))
        with open(log, "a", encoding="utf-8") as out:
            out.write(f"EXECUTION SLOT box: slot 1 of 1 held for: true\nEXECUTION SLOT box: tree at start: /x at {head}, clean\n")
        line, whole = runevidence.evidence(run)
        self.assertTrue(line.startswith("MISSING command, commit, tree at start and box: "), line)
        self.assertFalse(whole)
        done = self.dry(*pair, "--config", self.config("command true\ninput *.sh\n"))
        self.assertNotRegex(done.stdout + done.stderr, "(?m)^merge-build .*: head")
        done = self.dry("--recheck-only", "--base", "nosuch", "--head", head, "--config", self.config("command true\n"))
        self.assertEqual((done.returncode, done.stdout), (2, ""), "nothing was resolved, so nothing was checked")

    def test_recheck_only_builds_whatever_the_trigger_and_comments_say(self) -> None:
        """Each pair is ``no build`` to the full dry run, whose trigger or ``comments`` line leaves it
        out, and is still refused by the recheck."""
        self.commit_ml()
        head = self.ml_sides("let b = 3 (* two *)", "(* The library, reworded\n   over two lines. *)")
        self.fetched()
        fork = git(self.clone, "merge-base", self.tip, head)
        for what, base, lines in (
            ("no shared build input", self.tip, "input *.sh"),
            ("a comments-only side", self.tip, "input *.ml\ncomments *.ml"),
            ("a base with nothing new", fork, "input *.ml\ntrigger any-input"),
        ):
            with self.subTest(what=what):
                pair = ("--base", base, "--head", head, "--config", self.config(f"command false\nrecheck false\n{lines}\n"))
                done = self.dry(*pair)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("no build — ", done.stdout)
                done = self.dry("--recheck-only", *pair)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("FAILED", done.stdout)

    def test_recheck_only_leaves_the_full_dry_runs_evidence(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        cfg = self.config("command echo full\nrecheck echo cheap\ninput *.sh\n")
        for flags in ((), ("--recheck-only",)):
            done = self.dry(*flags, "--base", tip, "--head", head, "--config", cfg, repo="owner/repo")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        logs = Path(self.dir) / "state/merge-builds/logs/owner--repo"
        for run, said in (("dry-run", "full"), ("recheck-only", "cheap")):
            log, = (logs / run / head / tip / "build").glob("*/build.log")
            self.assertEqual(log.read_text().strip(), said)

    def test_a_rename_counts_by_its_other_name(self) -> None:
        git(self.work, "mv", "api.sh", "lib.sh")
        git(self.work, "commit", "-q", "-m", "rename")
        renamed = git(self.work, "rev-parse", "HEAD")
        sides = mergedry_sides(self.work, git(self.work, "rev-parse", "HEAD~1"), renamed)
        assert sides is not None
        self.assertEqual(sides[0], ["api.sh", "lib.sh"])
        self.assertEqual(sides[1], {"lib.sh": ["api.sh"], "api.sh": ["lib.sh"]})

    def test_a_graft_in_the_clone_moves_neither_the_revisions_nor_their_merge_base(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        fork = git(self.clone, "merge-base", tip, head)
        cfg = self.config("command true\ninput *.sh\n")
        topic = git(self.clone, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "topic")
        for grafted, named in ((head, head), (topic, f"{topic}~1")):
            with self.subTest(named=named):
                git(self.clone, "replace", "--graft", grafted, tip)
                done = self.dry("--base", tip, "--head", named, "--config", cfg)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"head {named} = {head}, merge base {fork[:8]}; the head changed 1 path(s), the base 1, both 1", done.stdout)
                self.assertIn("PASSED", done.stdout)
                git(self.clone, "replace", "-d", grafted)

    def test_refusals_before_anything_is_built(self) -> None:
        head, tip = self.sides("hook", "seam() { :; }")
        self.fetched()
        done = self.dry("--base", tip, "--head", head)
        self.assertEqual(done.returncode, 2, "no config and no repository")
        self.assertIn("Pass --config <file>", done.stderr)
        self.assertIn("--repo goes before the verb: pr-review.sh --repo owner/name merge-build ...", done.stderr)
        cfg = self.config("command true\ninput *\n")
        done = self.dry("--base", "no-such-rev", "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("is not a commit", done.stderr)
        done = self.dry("--base", tip, "--head", head, "--config", cfg, repo="other/name")
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("has no remote naming other/name", done.stderr)
        done = self.dry("--base", tip, "--config", cfg)
        self.assertEqual(done.returncode, 2, done.stderr)
        done = self.dry("--base", tip, "--head", head, "--config", cfg, "-C", self.dir)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("not a directory inside a git checkout", done.stderr)
        self.assertEqual(self.gh_calls(), "")
        git(self.clone, "config", "remote.origin.promisor", "true")
        done = self.dry("--base", tip, "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("is a shallow or partial clone", done.stderr)
        git(self.clone, "config", "--unset", "remote.origin.promisor")

    def test_a_side_that_changed_nothing_builds_only_under_trigger_always(self) -> None:
        # The config is read first, as in merge: its trigger decides whether an empty side builds.
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        merge_base = git(self.clone, "merge-base", tip, head)
        marker = os.path.join(self.dir, "ran")
        for trigger, built in (("always", True), ("same-input", False), ("any-input", False)):
            cfg = self.config(f"command sh ./api.sh && : >{marker}\ninput *.sh\ntrigger {trigger}\n")
            if os.path.exists(marker):
                os.remove(marker)
            with self.subTest(trigger=trigger):
                done = self.dry("--base", merge_base, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(os.path.exists(marker), built)
                if built:
                    self.assertIn("trigger always: every merge of this repository is built", done.stdout)
                    self.assertIn("PASSED", done.stdout)
                else:
                    self.assertIn(f"no build — the base changed no path since their merge base, so no build is"
                                  f" possible (trigger {trigger})", done.stdout)
        # A forced build that fails refuses, as any build does.
        cfg = self.config("command false\ntrigger always\n")
        done = self.dry("--base", merge_base, "--head", head, "--config", cfg)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        # And with no --config the default branch's copy is read even then.
        done = self.dry("--base", tip, "--head", tip, repo="owner/repo")
        self.assertIn(done.returncode, (2, 3), done.stdout + done.stderr)
        self.assertIn("contents/.github/ship-pr-merge-build", self.gh_calls())

    def test_the_default_branch_copy_is_read_when_no_config_is_given(self) -> None:
        head, tip = self.sides("hook", "seam() { :; }")
        self.fetched()
        done = self.dry("--base", tip, "--head", head, repo="owner/repo")
        self.assertIn(done.returncode, (2, 3), done.stdout + done.stderr)
        self.assertIn("contents/.github/ship-pr-merge-build", self.gh_calls())
        self.assertIn("merge-build: could not read owner/repo's .github/ship-pr-merge-build", done.stderr)

    def test_dry_run_sets_base_ref_and_refresh_and_overrides_inherited_values(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        self.fetched()
        seen = os.path.join(self.dir, "dry-seen")
        cfg = self.config("\n".join([
            f'plan printf "plan %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)} && echo "ship-pr-merge-plan: nothing-owed"',
            f'command printf "command %s %s\\n" "${{SHIP_PR_MERGE_BASE_REF-<unset>}}" "${{SHIP_PR_MERGE_REFRESH-<unset>}}" >> {shlex.quote(seen)} && sh ./api.sh',
            "input *.sh",
            "",
        ]))
        inherited = {mergebuild.BASE_REF_VAR: "inherited-ref", mergebuild.REFRESH_VAR: "1"}
        done = self.dry("--base", "origin/main", "--head", head, "--config", cfg, extra_env=inherited)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(Path(seen).read_text().splitlines(), ["plan main 0", "command main 0"])

        os.unlink(seen)
        done = self.dry("--plan-only", "--base", "origin/main", "--head", head, "--config", cfg, extra_env=inherited)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(Path(seen).read_text().splitlines(), ["plan main 0"])

    def test_dry_run_names_the_base_as_merge_would(self) -> None:
        """#1953: a remote-tracking ``--base`` reaches the commands as GitHub's bare branch name,
        and a base that is not one of the repository's remote-tracking refs as given."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        for name in ("origin/release/1.3", "origin/main\u00a0", "origin/origin/main", "fork/main", "team/a/main",
                     "peer/a/main", "twin/a/main", "up\u2028stream/main"):
            git(self.clone, "update-ref", f"refs/remotes/{name}", tip)
        git(self.clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        # Of `team` and `team/a`, either may have fetched refs/remotes/team/a/main, whichever of
        # them names the repository (`team`, `peer/a`), or both (`twin`).
        ours, other = "https://github.com/owner/repo.git", "https://github.com/other/repo.git"
        for name, url in (("fork", other), ("team", ours), ("team/a", other), ("peer", other), ("peer/a", ours),
                          ("twin", ours), ("twin/a", ours), ("up\u2028stream", ours)):
            git(self.clone, "config", f"remote.{name}.url", url)
        git(self.clone, "branch", "origin/local", tip)
        seen = Path(self.dir, "named")
        cfg = self.config(
            f'plan printf "%s\\n" "$SHIP_PR_MERGE_BASE_REF" > {shlex.quote(str(seen))} && echo "ship-pr-merge-plan: nothing-owed"\n'
            "command true\ninput *.sh\n"
        )
        for base, repo, named in (
            ("origin/main", "owner/repo", "main"),
            ("refs/remotes/origin/main", "owner/repo", "main"),
            ("origin/HEAD", "owner/repo", "main"),
            ("origin/release/1.3", "owner/repo", "release/1.3"),
            ("origin/main\u00a0", "owner/repo", "main\u00a0"),
            ("origin/origin/main", "owner/repo", "origin/main"),
            ("up\u2028stream/main", "owner/repo", "main"),
            ("up\u2028stream/main", "", "main"),
            ("fork/main", "", "main"),
            ("fork/main", "owner/repo", "fork/main"),
            ("team/a/main", "owner/repo", "team/a/main"),
            ("peer/a/main", "owner/repo", "peer/a/main"),
            ("twin/a/main", "owner/repo", "twin/a/main"),
            ("twin/a/main", "", "twin/a/main"),
            ("origin/local", "owner/repo", "origin/local"),
            ("origin/main~0", "owner/repo", "origin/main~0"),
            (tip, "owner/repo", tip),
        ):
            with self.subTest(base=base, repo=repo):
                seen.unlink(missing_ok=True)
                done = self.dry("--plan-only", "--base", base, "--head", head, "--config", cfg, repo=repo)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(seen.read_text(), f"{named}\n")

    def test_dry_run_says_when_its_base_names_no_branch(self) -> None:
        """#1958: a plan given a SHA finds nothing recorded under it, so its report line says that no
        branch was named, whatever the verdict; a base that names one branch adds nothing."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        git(self.clone, "tag", "v1", tip)
        git(self.clone, "branch", "local", tip)
        git(self.clone, "update-ref", "refs/remotes/fork/main", tip)
        git(self.clone, "config", "remote.fork.url", "https://github.com/other/repo.git")
        # HEAD's branch ends in the word typed for it, and is still not named by it.
        git(self.clone, "checkout", "-q", "-b", "topic/HEAD", tip)
        said = "no branch was named to the plan"

        def config(line: str) -> str:
            return self.config(f'plan echo "{mergebuild.PLAN_PREFIX}{line}"\ncommand true\ninput *.sh\n')

        def report(done: subprocess.CompletedProcess[str], marker: str) -> str:
            """The one line holding ``marker``: the plan's report line."""
            found = [line for line in (done.stdout + done.stderr).splitlines() if marker in line]
            self.assertEqual(len(found), 1, done.stdout + done.stderr)
            return found[0]

        cfg = config(" nothing-owed")
        for base, names_one in (
            (tip, False), (tip[:12], False), ("v1", False), ("origin/main~0", False), ("HEAD", False),
            ("origin/main", True), ("local", True), ("heads/local", True),
            ("refs/heads/local", True), ("topic/HEAD", True), ("fork/main", True),
        ):
            with self.subTest(base=base):
                done = self.dry("--plan-only", "--base", base, "--head", head, "--config", cfg, repo="owner/repo")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                line = report(done, "plan verdict (")
                self.assertEqual(said not in line, names_one, line)
                if not names_one:
                    self.assertIn(f"--base {shlex.quote(base)} is not one branch's name", line)

        for plan, flags, rc, marker in (
            (" unadmitted runtest", ("--plan-only",), 1, "merge would REFUSE it"),
            (" unsupported", ("--plan-only",), 3, "gave NO VERDICT"),
            (" unadmitted runtest", (), 1, "merge would REFUSE it"),
            (" unsupported", (), 0, "gave NO VERDICT"),
            (" admitted runtest", (), 0, "a record admits it"),
            (" nothing-owed", (), 0, "the plan owes nothing"),
        ):
            cfg = config(plan)
            for base in (tip, "origin/main"):
                with self.subTest(plan=plan, flags=flags, base=base):
                    done = self.dry(*flags, "--base", base, "--head", head, "--config", cfg, repo="owner/repo")
                    self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                    self.assertEqual(said in report(done, marker), base == tip)

    def test_a_name_that_matches_two_refs_is_refused_and_one_ref_reads_as_before(self) -> None:
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        cfg = self.config("command true\ninput *.sh\n")
        git(self.clone, "branch", "both", tip)
        git(self.clone, "tag", "both", head)
        git(self.clone, "tag", "origin", tip)
        git(self.clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        git(self.clone, "branch", "one", tip)
        git(self.clone, "branch", head[:10], tip)  # an abbreviated SHA too, and still one ref
        two = "refs/tags/both and refs/heads/both"
        for flag, rev, refs in (
            ("--base", "both", two), ("--head", "both", two), ("--base", "both~0", two), ("--head", "both^{commit}", two),
            ("--base", "origin", "refs/tags/origin and refs/remotes/origin/HEAD"),
        ):
            pair = {"--base": tip, "--head": head} | {flag: rev}
            with self.subTest(flag=flag, rev=rev):
                done = self.dry(*(word for item in pair.items() for word in item), "--config", cfg)
                self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                self.assertIn(f"merge-build: {flag} {shlex.quote(rev)} is ambiguous in ", done.stderr)
                self.assertIn(f" matches {refs}. Spell the one you mean whole.", done.stderr)
        for rev in ("one", "heads/both", "refs/heads/both", "refs/remotes/origin/HEAD", "both@{0}", tip, head[:10]):
            with self.subTest(rev=rev):
                done = self.dry("--plan-only", "--base", rev, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"base {rev} = {tip},", done.stdout)

    def test_the_head_shorthand_is_looked_up_as_head(self) -> None:
        """git expands ``@`` to ``HEAD`` before its lookup, so a tag named HEAD makes it ambiguous, and
        refs named ``@`` do not."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        cfg = self.config("command true\ninput *.sh\n")
        git(self.clone, "update-ref", "refs/tags/HEAD", tip)
        for flag, rev in (("--head", "@"), ("--base", "@"), ("--head", "@~0"), ("--head", "@^{commit}"), ("--head", "HEAD")):
            pair = {"--base": tip, "--head": head} | {flag: rev}
            with self.subTest(flag=flag, rev=rev):
                done = self.dry(*(word for item in pair.items() for word in item), "--config", cfg)
                self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                self.assertIn(": HEAD matches HEAD and refs/tags/HEAD.", done.stderr)
        git(self.clone, "update-ref", "-d", "refs/tags/HEAD")
        git(self.clone, "update-ref", "refs/heads/@", tip)
        git(self.clone, "update-ref", "refs/tags/@", head)
        now = git(self.clone, "rev-parse", "HEAD")
        for rev in ("@", "@~0"):
            with self.subTest(rev=rev):
                done = self.dry("--plan-only", "--base", rev, "--head", head, "--config", cfg)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"base {rev} = {now},", done.stdout)

    def unanswered(self, pattern: str, status: int = 124) -> None:
        """A ``git`` first on the run's ``PATH`` that fails the calls whose words match ``pattern``."""
        real = shutil.which("git")
        assert real is not None
        shim = Path(self.dir, "bin", "git")
        shim.parent.mkdir(exist_ok=True)
        shim.write_text(f"""#!/bin/sh
case "$*" in {pattern}) echo "timed out" >&2; exit {status} ;; esac
exec {shlex.quote(real)} "$@"
""", encoding="utf-8")
        shim.chmod(0o755)

    def test_a_lookup_git_does_not_answer_is_exit_3(self) -> None:
        """The unread ref could be the second match: here it is, and the one read is the wrong one."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        git(self.clone, "branch", "origin/main", git(self.clone, "merge-base", tip, head))
        self.unanswered('show-ref*" refs/remotes/origin/main"')
        done = self.dry("--base", "origin/main", "--head", head, "--config", self.config("command true\ninput *.sh\n"))
        self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
        self.assertIn("git could not look up refs/remotes/origin/main in ", done.stderr)
        self.assertIn("(timed out)", done.stderr)

    def test_a_checkout_or_revision_read_git_does_not_answer_is_exit_3(self) -> None:
        """#2050: none of them blames the checkout or the revisions, and the partial-clone read does not
        pass for a full clone."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        cfg = self.config("command true\ninput *.sh\n")
        for pattern, asked in (
            ('rev-parse*" --is-shallow-repository"', "say whether the clone is shallow"),
            ('config*partialclone*', "say whether the clone is partial"),
            (f'--no-replace-objects" rev-parse "*" {tip}^{{commit}}"', f"resolve --base {tip}"),
            (f'--no-replace-objects" rev-parse "*" {head}^{{commit}}"', f"resolve --head {head}"),
            (f'--no-replace-objects" merge-base {tip} {head}"', f"find the merge base of {tip[:8]} and {head[:8]}"),
        ):
            for status in (124, 128):
                with self.subTest(asked=asked, status=status):
                    self.unanswered(pattern, status)
                    done = self.dry("--base", tip, "--head", head, "--config", cfg)
                    self.assertEqual((done.returncode, done.stdout), (3, ""), done.stderr)
                    self.assertIn(f"merge-build: git could not {asked} in ", done.stderr)
                    self.assertIn("(timed out)", done.stderr)

    def test_a_base_name_git_does_not_answer_never_reaches_the_plan_as_typed(self) -> None:
        """#2104: a plan looks nothing up under ``origin/main``, and its answer reads as nothing owed."""
        head, _ = self.sides("keep", "seam() { :; }")
        self.fetched()
        cfg = self.config(f'plan echo "{mergebuild.PLAN_PREFIX} unadmitted $SHIP_PR_MERGE_BASE_REF"\ncommand true\ninput *.sh\n')
        for pattern, repo, says in (
            ("*--symbolic-full-name*", "", "merge-build: git could not read the full name of --base origin/main in "),
            (f"*'{REMOTE_URLS}'*", "", "git could not list the remotes of "),
            (f"*'{REMOTE_URLS}'*", "owner/repo", "git could not list the remotes of "),
        ):
            for status in (124, 128):
                with self.subTest(says=says, repo=repo, status=status):
                    self.unanswered(pattern, status)
                    done = self.dry("--plan-only", "--base", "origin/main", "--head", head, "--config", cfg, repo=repo)
                    self.assertEqual(done.returncode, 3, done.stderr)
                    self.assertRegex(done.stdout, rf"\A(?:merge-build --plan-only: head {head}, base [^\n]*, exit 3, [^\n]*\n)?\Z")
                    self.assertIn(says, done.stderr)
                    self.assertIn("(timed out)", done.stderr)

    def test_the_dry_runs_name_the_evidence_the_heads_own_paths_owe(self) -> None:
        """#2413: named before the review, by the same list and rule as merge's refusal, above THE
        CLOSING LINE, with the verdict and the exit as they are without a list."""
        with open(os.path.join(self.work, "old.sh"), "w", encoding="utf-8") as f:
            f.write("one\ntwo\nthree\n")
        git(self.work, "add", "old.sh")
        git(self.work, "commit", "-q", "-m", "old.sh")
        self.write(["seam() { :; }"])
        git(self.work, "mv", "old.sh", "new.sh")
        git(self.work, "commit", "-q", "-a", "-m", "the head's side")
        head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "checkout", "-q", "--detach", "HEAD~1")
        with open(os.path.join(self.work, "base.ml"), "w", encoding="utf-8") as f:
            f.write("let x = 1\n")
        git(self.work, "add", "base.ml")
        git(self.work, "commit", "-q", "-m", "the base's side")
        tip = git(self.work, "rev-parse", "HEAD")
        rest = "requires-grammar 6\ncommand true\ninput *.sh\n"
        lists = {
            "direct": "evidence direct sh gpu.sh 'a b'\nevidence-input direct none/*\nevidence-input direct api.sh\n",
            "renamed": "evidence renamed run old's tests\nevidence-input renamed old.sh\n",
            "bases": "evidence bases run the base's\nevidence-input bases *.ml\n",
        }
        said = {name: f"`{name}` (the project's list: {shlex.quote(what)}), posted as"
                      f" `ship-pr-evidence: clean|finding {name} head={head} run=<box>:<run dir>`"
                for name, what in (("direct", "sh gpu.sh 'a b'"), ("renamed", "run old's tests"))}
        plan = f"plan echo '{mergebuild.PLAN_PREFIX} unadmitted runtest'\n"
        for what, flags, lines, rc in (
            ("no plan line", ("--plan-only",), "", 0),
            ("a plan that refuses", ("--plan-only",), f"trigger always\n{plan}", 1),
            ("no recheck line", ("--recheck-only",), "", 0),
            ("a recheck that passes", ("--recheck-only",), "recheck true\n", 0),
            ("a recheck that fails", ("--recheck-only",), "recheck echo no; exit 1\n", 1),
            ("the full dry run", (), "", 0),
        ):
            with self.subTest(what=what):
                args = (*flags, "--base", tip, "--head", head, "--config")
                bare = self.dry(*args, self.config(rest + lines), cwd=self.work)
                self.assertEqual(bare.returncode, rc, bare.stdout + bare.stderr)
                self.assertNotIn("evidence", bare.stdout + bare.stderr, "a config with no list says nothing of one")
                done = self.dry(*args, self.config(rest + lines + "".join(lists.values())), cwd=self.work)
                self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                label = f"merge build {head[:8]} into {tip} (dry run): "
                out = done.stdout.splitlines()
                named = [line.removeprefix(label) for line in out if line.startswith(f"{label}evidence owed: ")]
                self.assertEqual(named[:-1], [f"evidence owed: {line}" for line in said.values()])
                self.assertIn("2 run(s), without which merge refuses this head; the PR's comments are not read here", named[-1])
                self.assertEqual(out[1:4], [label + line for line in named], "right after the pair, before any verdict")
                if "--recheck-only" in flags:
                    self.assertTrue(out[-1].startswith(f"merge-build --recheck-only: head {head}, base {tip} "), out[-1])
        done = self.dry("--plan-only", "--base", tip, "--head", head, "--config",
                        self.config(rest + lists["bases"]), cwd=self.work)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("no evidence owed — the head changed no path of the config's evidence list; the PR's comments", done.stdout)
        self.assertNotIn("`bases`", done.stdout)

    def test_unrelated_histories_are_exit_2(self) -> None:
        head, _ = self.sides("keep", "seam() { :; }")
        self.fetched()
        other = git(self.clone, "commit-tree", "-m", "unrelated", f"{head}^{{tree}}")
        done = self.dry("--base", other, "--head", head, "--config", self.config("command true\ninput *.sh\n"))
        self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
        self.assertIn(f"{other[:8]} and {head[:8]} have no merge base in ", done.stderr)

    def test_open_recipe_plans_against_the_fetched_base(self) -> None:
        """#1958: a local branch or tag named ``origin/main`` at the merge base wins over the remote's
        in git's short form, where its empty side would be ``no plan``, so that form is refused; a
        tracking ref the clone's refspec does not cover stays stale. ship-pr's *Open* fetches into
        the ref it then spells whole."""
        head, tip = self.sides("keep", "seam() { :; }")
        self.fetched()
        fork = git(self.clone, "merge-base", tip, head)
        cfg = self.config(f'plan echo "{mergebuild.PLAN_PREFIX} unadmitted $SHIP_PR_MERGE_BASE_REF"\ncommand true\ninput *.sh\n')
        tracking = "refs/remotes/origin/main"
        plan = ("--plan-only", "--head", head, "--config", cfg, "--base")
        for kind, local in (("branch", "refs/heads/origin/main"), ("tag", "refs/tags/origin/main")):
            with self.subTest(kind=kind):
                git(self.clone, kind, "origin/main", fork)
                short = self.dry(*plan, "origin/main", repo="owner/repo")
                self.assertEqual((short.returncode, short.stdout), (2, ""), short.stderr)
                self.assertIn(f"origin/main matches {local} and {tracking}.", short.stderr)
                full = self.dry(*plan, tracking, repo="owner/repo")
                self.assertEqual(full.returncode, 1, full.stdout + full.stderr)
                self.assertIn("unadmitted main)", full.stderr)
                self.assertNotIn("no branch was named", full.stderr)
                git(self.clone, kind, "-d", "origin/main")

        git(self.clone, "config", "--replace-all", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        git(self.clone, "update-ref", tracking, fork)
        git(self.clone, "fetch", "-q", "origin", "main")
        self.assertEqual(git(self.clone, "rev-parse", tracking), fork, "a bare fetch leaves the tracking ref stale")
        skill = Path(__file__).resolve().parents[3].joinpath("ship-pr/SKILL.md").read_text(encoding="utf-8")
        fetch = re.search(r"`git fetch (<target-remote> \S+)`, then\n`pr-review\.sh .* --plan-only --base (\S+) --head HEAD`", skill)
        assert fetch is not None, "ship-pr's Open names the fetch and the plan read"
        refs, base = (part.replace("<target-remote>", "origin").replace("<base>", "main") for part in fetch.groups())
        git(self.clone, "branch", "origin/main", fork)
        git(self.clone, "fetch", "-q", *refs.split())
        done = self.dry(*plan, base, repo="owner/repo")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("unadmitted main)", done.stderr)



def mergedry_sides(root: str, base: str, side: str) -> tuple[list[str], dict[str, list[str]]] | None:
    from ludics.prreview import mergedry

    return mergedry.local_sides(root, base, side)
