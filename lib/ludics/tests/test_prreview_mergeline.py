"""How ``pr-review.sh`` reads its command line, end to end: usage errors, the repository a line names,
the clone of ``-C``, ``--wait`` and ``checks``, each through ``scripts/py -m ludics.prreview`` and
through the shell script.

The fixture is merge_harness.MergeCase. test_prreview_merge.py holds the merge call and
test_prreview_mergeholds.py what refuses before it. The module sorts last of the three, into a shard
of its own cut (#2160).
"""

import os
import subprocess
from pathlib import Path

from ludics.prreview import runevidence
from ludics.tests.merge_harness import GREEN, MergeCase, PR_REVIEW, ROOT, Route


class CommandLine(MergeCase):
    def test_checks_ends_with_its_trailer_and_a_red_is_one(self) -> None:
        red = [(["check-runs"], 0, "ci\tfailure\thttps://u\t1\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(GREEN)
                done = self.run_cmd(entry, "checks", "o/r#7")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (0, "checks: verdict=green branch=current"))
                self.route(red)
                done = self.run_cmd(entry, "checks", "o/r#7")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (1, "checks: verdict=red branch=current"))
                self.assertIn("  RED      ci (failure)  https://u", done.stdout)

    def test_a_checks_under_bg_run_leaves_its_facts_above_its_trailer(self) -> None:
        """#2365: read back by ``run-evidence``. Output that is not the run directory's log is as it was."""
        sha = "0123456789abcdef0123456789abcdef01234567"
        bg_run = os.path.join(ROOT, "issue-wave", "scripts", "bg-run.sh")
        green: list[Route] = [
            ([w.replace("headsha", sha) for w in when] if isinstance(when, list) else when, rc, out.replace("headsha", sha), err)
            for when, rc, out, err in GREEN]
        red: list[Route] = [(["check-runs"], 0, "ci\tfailure\thttps://u\t1\n", ""), *green]
        unread: list[Route] = [([".updated_at"], 1, "", "gh: HTTP 502\n"), *green]
        # `--repo=` clears the caller's REPO, and the number is then the checkout's own PR.
        own: list[Route] = [([".head.ref // \"\", .head.repo.full_name"], 0, "topic\no/r\no/r\n", ""), *green]
        work = os.path.join(self.dir, "work")
        subprocess.run(["git", "init", "-q", "-b", "topic", work], check=True)
        subprocess.run(["git", "-C", work, "remote", "add", "origin", "https://github.com/o/r.git"], check=True)
        for entry in self.entries():
            for routes, rc, trailer, lead, args, commit in (
                (green, 0, "verdict=green branch=current", (), ("o/r#7", "--wait=60", "--head", sha), f"commit {sha}, the head judged"),
                (red, 1, "verdict=red branch=current", ("--repo", "o/r"), ("7", "--check", "^c i|ci$"), f"commit {sha}, the head judged"),
                (green, 0, "verdict=green branch=current", ("--repo=o/r",), ("7",), f"commit {sha}, the head judged"),
                (own, 0, "verdict=green branch=current", ("--repo=",), ("7",), f"commit {sha}, the head judged"),
                (unread, 3, "verdict=unknown branch=unread", (), ("o/r#7",), "MISSING commit: the wait judged no head"),
            ):
                with self.subTest(entry=entry[0], rc=rc, lead=lead):
                    self.route(routes)
                    plain = self.run_cmd(entry, *lead, "checks", *args, cwd=work, REPO="x/y", BG_RUN_DIR=self.dir)
                    self.assertEqual((plain.returncode, plain.stdout.splitlines()[-1]), (rc, f"checks: {trailer}"), plain.stderr)
                    self.assertNotIn(runevidence.CI_RUN, plain.stdout, "an inherited BG_RUN_DIR is another run's")
                    run = subprocess.run([bg_run, "new", os.path.join(self.dir, "runs")], capture_output=True, text=True, check=True).stdout.strip()
                    done = self.run_cmd([bg_run, "start", run, "--", *entry], *lead, "checks", *args, cwd=work, REPO="x/y", FLEET_LOCAL_BOX="testbox")
                    self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
                    said = Path(run, "log").read_text().splitlines()
                    self.assertTrue(said[-2].startswith(runevidence.CI_RUN), said)
                    self.assertEqual(said[-1], f"checks: {trailer}")
                    self.assertEqual(sorted([*said[:-2], said[-1]]), sorted((plain.stdout + plain.stderr).splitlines()), "and nothing else")
                    words = runevidence.shell_line(["pr-review.sh", *lead, "checks", *args])
                    self.assertEqual(runevidence.evidence(run), (
                        f"`{words}`; exit {rc}; {trailer}; pull request o/r#7; {commit}; {runevidence.NO_TREE}; on testbox;"
                        f" {runevidence.ALONE}; run directory `{run}`", rc != 3))

    def test_the_variable_list_is_the_callers_and_skips_the_file(self) -> None:
        red_claude = [(["check-runs"], 0, "claude\tfailure\tu\t1\nci\tsuccess\tu\t1\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                self.route(red_claude)
                done = self.run_cmd(entry, "checks", "o/r#7", SHIP_PR_ADVISORY_CHECKS="^macos$")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertFalse(any("ship-pr-advisory-checks" in " ".join(c) for c in self.calls()))

    def test_usage_errors(self) -> None:
        self.route(GREEN)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "merge", "o/r#7", "--override", "yes")
                self.assertEqual(done.returncode, 2)
                self.assertIn("--override takes a REASON in words, not 'yes'", done.stderr)
                done = self.run_cmd(entry, "checks", "o/r#7", "--wait=soon")
                self.assertEqual(done.returncode, 2)
                done = self.run_cmd(entry, "merge", "7")
                self.assertEqual(done.returncode, 2, "a bare number with no repo is refused")
                self.assertEqual(self.calls(), [], "and nothing is read")
                # --rerun-failed-once (#1065): waited for, and never beside an override or an unread merge.
                for extra, says in (
                    ([], "needs a --wait of more than 0 seconds"),
                    (["--wait=0"], "needs a --wait of more than 0 seconds"),
                    (["--wait", "--override", "the red is the base's own"], "cannot be combined with --override"),
                    (["--wait", "--allow-no-verdict"], "cannot be combined with --allow-no-verdict"),
                ):
                    done = self.run_cmd(entry, "merge", "o/r#7", "--rerun-failed-once", *extra)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "and nothing is read")

    def clones(self) -> tuple[str, str]:
        """A clone of o/r, and a stranger: a clone whose only remote names another repository."""
        remote = os.path.join(self.dir, "remotes", "o", "r.git")
        other = os.path.join(self.dir, "remotes", "o", "other.git")
        for bare in (remote, other):
            subprocess.run(["git", "init", "-q", "-b", "main", "--bare", bare], check=True)
        clone = os.path.join(self.dir, "clone")
        stranger = os.path.join(self.dir, "stranger")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", other, stranger], check=True, capture_output=True)
        return clone, stranger

    def test_a_checkout_is_checked_before_anything_is_read(self) -> None:
        """``merge -C <dir>`` (ludics-lite#730): the merge build's clone, read first -- a directory
        inside a git checkout with a remote naming the PR's repository, or exit 2 with nothing read."""
        clone, stranger = self.clones()
        plain = os.path.join(self.dir, "plain")
        os.mkdir(plain)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                for where, says in (
                    (os.path.join(self.dir, "missing"), "is not a directory inside a git checkout"),
                    (plain, "is not a directory inside a git checkout"),
                    (stranger, "has no remote naming o/r"),
                ):
                    self.route(GREEN)
                    done = self.run_cmd(entry, "merge", "o/r#7", "-C", where, "--wait=60")
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "-C")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("-C needs a directory", done.stderr)
                done = self.run_cmd(entry, "merge", "o/r#7", "-C", os.path.join(clone, "."))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
                # -C before the PR, as `git -C` takes it (wave-20261031 post-1-task-16): the same
                # reading, the stranger refused before anything is read and the clone merged.
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "-C", stranger, "o/r#7", "--wait=60")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("has no remote naming o/r", done.stderr)
                self.assertEqual(self.calls(), [], "nothing was read, -C first")
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "-C", os.path.join(clone, "."), "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
                done = self.run_cmd(entry, "merge", "-C", clone)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("usage: merge <pr>", done.stdout + done.stderr)

    def test_every_pr_command_refuses_conflicting_repositories_before_gh(self) -> None:
        body = Path(self.dir, "body.md")
        body.write_text("Updated description.\n")
        for entry in self.entries():
            for args in (
                ("merge", "o/r#7"), ("watch", "o/r#7"), ("checks", "o/r#7"),
                ("rerun", "o/r#7"), ("rerun", "o/r#7", "jobs", "123"),
                ("poll", "o/r#7"), ("status", "o/r#7"), ("rounds", "o/r#7"),
                ("reply", "o/r#7", "123", "Done"), ("resolve", "o/r#7", "123"),
                ("comment", "o/r#7", "Done"), ("body", "o/r#7", str(body)),
                ("status-state", "o/r#7"),
            ):
                if args[0] == "status-state" and entry == [PR_REVIEW]:
                    continue  # Internal to the Python dispatcher.
                with self.subTest(entry=entry[0], args=args):
                    self.route([])
                    done = self.run_cmd(entry, "--repo", "x/y", *args, WATCH_TIMEOUT="1", WATCH_INTERVAL="1")
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn("PR o/r#7 and --repo x/y are two explicit targets that disagree", done.stderr)
                    self.assertEqual(self.calls(), [])

    def test_every_command_naming_a_repository_alone_refuses_a_conflicting_one_before_gh(self) -> None:
        """#1924: the entries that name a repository and no PR, so ``pr_arg`` never checks them
        (``base``'s is test_prreview_base.py's)."""
        for entry in self.entries():
            for args in (
                ("--repo", "x/y", "rerun", "tip", "o/r", "main"),
                ("--repo=x/y", "rerun", "tip", "o/r", "main", "101"),
                ("--repo", "x/y", "advisory-reds", "o/r", "main"),
                ("--repo=x/y", "advisory-reds", "o/r", "main", "--post"),
                ("--repo", "x/y", "advisory-reds", "o/r", "main", "--sightings-json"),
                ("--repo", "x/y", "retry", "run", "watch", "o/r#101"),
                ("--repo", "x/y", "retry", "--read", "run", "watch", "101", "-R", "o/r"),
                ("--repo", "x/y", "retry", "run", "watch", "o/r#101", "-R", "O/R"),
                ("--repo", "o/r", "retry", "run", "watch", "o/r#101", "-R", "x/y"),
                ("retry", "run", "watch", "o/r#101", "--repo", "x/y"),
                # A later flag never hides an earlier one.
                ("--repo", "o/r", "retry", "run", "watch", "101", "-R", "x/y", "--repo=o/r"),
                ("retry", "run", "watch", "o/r#101", "-R", "x/y", "-R", "o/r"),
                ("retry", "run", "watch", "101", "-R=x/y", "--repo", "o/r"),
            ):
                with self.subTest(entry=entry[0], args=args):
                    self.route([])
                    done = self.run_cmd(entry, *args)
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn("two explicit targets that disagree; name the repo once", done.stderr)
                    self.assertIn("o/r", done.stderr)
                    self.assertIn("x/y", done.stderr)
                    self.assertEqual(self.calls(), [])
            for flag in ("-R", "--repo"):
                with self.subTest(entry=entry[0], empty=flag):
                    self.route([])
                    done = self.run_cmd(entry, "--repo", "o/r", "retry", "run", "watch", "101", f"{flag}=")
                    self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                    self.assertIn(f"run watch: {flag} needs owner/name", done.stderr)
                    self.assertEqual(self.calls(), [])

    def test_rerun_tip_and_run_watch_accept_a_case_difference_and_override_the_default(self) -> None:
        sha = "0123456789abcdef0123456789abcdef01234567"
        routes: list[Route] = [
            (["repos/o/r/git/ref/heads/main"], 0, f"{sha}\n", ""),
            ([f"repos/o/r/actions/runs?head_sha={sha}"], 0,
             "2026-09-01T00:00:00Z\t101\tci\tpush\tcompleted\tcancelled\t1\n", ""),
            (["run", "rerun", "101", "--repo", "o/r"], 0, "", ""),
            (["run", "view", "101", "--repo", "o/r"], 0, "completed\tsuccess\n", ""),
        ]
        for entry in self.entries():
            for leading, default in (
                (("--repo", "O/R"), ""), (("--repo", "o/r"), "x/y"), ((), "x/y"), ((), ""),
            ):
                for args, says in (
                    (("rerun", "tip", "o/r", "main", "101"), f"rerun: head={sha} sent=1"),
                    (("retry", "run", "watch", "o/r#101"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "101", "-R", "o/r"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "o/r#101", "-R", "O/R"), "run 101 in o/r: success"),
                    (("retry", "run", "watch", "101", "-R", "O/R", "--repo=o/r"), "run 101 in o/r: success"),
                ):
                    with self.subTest(entry=entry[0], leading=leading, default=default, args=args):
                        self.route(routes)
                        done = self.run_cmd(entry, *leading, *args, REPO=default)
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertEqual(done.stdout.splitlines()[-1], says)
            for leading, default in ((("--repo", "o/r"), "x/y"), ((), "o/r")):
                with self.subTest(entry=entry[0], leading=leading, default=default, args="a bare run id"):
                    self.route(routes)
                    done = self.run_cmd(entry, *leading, "retry", "run", "watch", "101", REPO=default)
                    self.assertEqual((done.returncode, done.stdout), (0, "run 101 in o/r: success\n"), done.stderr)

    def test_merge_uses_the_qualified_repo_over_a_default_and_accepts_matching_flags(self) -> None:
        for entry in self.entries():
            for args in (("merge", "o/r#7"), ("--repo=O/R", "merge", "o/r#7"), ("--repo", "o/r", "merge", "7")):
                with self.subTest(entry=entry[0], args=args):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *args, REPO="x/y")
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)

    def test_a_checkout_is_taken_in_every_position_on_the_line(self) -> None:
        """ludics#1759: six workers of one wave spelled the merge line four ways, and
        ``-C <dir> merge <pr> --wait`` (git's position, before the subcommand) printed the usage and
        exited 2. Every spelling reads the same clone: the stranger refused before anything is read,
        the clone merged. A second -C anywhere (merge's parser, which knows its option values), and
        -C before a subcommand that takes none, refuse (2)."""
        clone, stranger = self.clones()
        spellings = (
            ("-C", "{dir}", "merge", "o/r#7", "--wait=60"),  # before the subcommand
            ("--repo", "o/r", "-C", "{dir}", "merge", "o/r#7", "--wait=60"),  # after --repo
            ("-C", "{dir}", "--repo=o/r", "merge", "o/r#7", "--wait=60"),  # before --repo
            ("merge", "-C", "{dir}", "o/r#7", "--wait=60"),  # before the PR
            ("merge", "o/r#7", "-C", "{dir}", "--wait=60"),  # after the PR
            ("merge", "o/r#7", "--wait=60", "-C", "{dir}"),  # last
        )
        for entry in self.entries():
            for spelling in spellings:
                with self.subTest(entry=entry[0], line=" ".join(spelling)):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *(stranger if w == "{dir}" else w for w in spelling))
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn("has no remote naming o/r", done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")
                    self.route(GREEN)
                    done = self.run_cmd(entry, *(os.path.join(clone, ".") if w == "{dir}" else w for w in spelling))
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertTrue(done.stdout.endswith("o/r#7 merged=true state=closed\n"), done.stdout)
            for line, says in (
                (["-C", stranger, "merge", "o/r#7", "-C", clone], "merge: -C is given twice"),
                (["merge", "-C", stranger, "o/r#7", "--wait=60", "-C", clone], "merge: -C is given twice"),
                (["merge", "o/r#7", "-C", clone, "-C", clone], "merge: -C is given twice"),
                (["-C", clone, "-C", clone, "merge", "o/r#7"], "-C is given twice before the subcommand"),
                (["--repo", "o/r", "--repo", "o/r", "merge", "o/r#7"], "--repo is given twice before the subcommand"),
                (["-C", clone, "--repo=x/y", "merge", "o/r#7"], "two explicit targets that disagree"),
                (["-C", clone, "status", "o/r#7"], "status takes none"),
                (["-C"], "-C needs a directory"),
            ):
                with self.subTest(entry=entry[0], line=" ".join(line)):
                    self.route(GREEN)
                    done = self.run_cmd(entry, *line)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertIn(says, done.stderr)
                    self.assertEqual(self.calls(), [], "nothing was read")

    def test_an_empty_wait_is_no_wait(self) -> None:
        # The shell's `--wait=` set wait_for to '' and its arithmetic read that as 0.
        self.route(GREEN)
        for entry in self.entries():
            with self.subTest(entry=entry[0]):
                done = self.run_cmd(entry, "checks", "o/r#7", "--wait=")
                self.assertEqual((done.returncode, done.stdout.splitlines()[-1]), (0, "checks: verdict=green branch=current"))

    def test_a_wait_refuses_a_conflict_before_reading_the_build(self) -> None:
        # ludics-lite#729: a conflicting PR is refused at the start of `merge --wait`, exit 1, with
        # the rebase hint; a clean one is read once and merges; a merge with no wait reads nothing.
        conflict = [(["\\(.mergeable)"], 0, "false\tdirty\tmain\n", ""), *GREEN]
        for entry in self.entries():
            with self.subTest(entry=entry[0], pr="conflicting"):
                self.route(conflict)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("REFUSING to merge o/r#7 before the wait: it CONFLICTS with its base", done.stderr)
                self.assertIn("Merge or rebase origin/main in", done.stderr)
                self.assertFalse(any("check-runs" in " ".join(c) for c in self.calls()), "the gate read nothing")
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], pr="no wait"):
                self.route(conflict)
                self.run_cmd(entry, "merge", "o/r#7")
                self.assertFalse(any("\\(.mergeable)" in " ".join(c) for c in self.calls()))
            with self.subTest(entry=entry[0], pr="clean"):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(sum("\\(.mergeable)" in " ".join(c) for c in self.calls()), 1)

    def test_a_wait_from_no_clone_refuses_before_the_wait_when_the_repository_builds(self) -> None:
        """#944: ``merge --wait`` without ``-C``, run where no checkout has a remote naming o/r, while
        o/r's default branch has a merge-build config: exit 2 before the gate reads anything, naming
        ``-C``. No config (a 404) waits and merges as before; a clone of o/r as the working directory
        reads no config before the gate; no --wait reads nothing early. After the gate the build
        step reads the config on every merge (its trigger may be ``always``), so an unread one is
        then exit 3, and a config whose trigger does not hold builds nothing and needs no clone."""
        # The preflight does not read the body's grammar: this one has a line the build step refuses.
        config = [(["ship-pr-merge-build"], 0, "command sh ./build.sh\ninputs *.ml\n", ""), *GREEN]
        valid = [(["ship-pr-merge-build"], 0, "command sh ./build.sh\ninput *.ml\n", ""), *GREEN]
        unread = [(["ship-pr-merge-build"], 1, "", "gh: Service Unavailable (HTTP 503)\n"), *GREEN]
        remote = os.path.join(self.dir, "remotes", "o", "r.git")
        subprocess.run(["git", "init", "-q", "-b", "main", "--bare", remote], check=True)
        clone = os.path.join(self.dir, "clone")
        subprocess.run(["git", "clone", "-q", remote, clone], check=True, capture_output=True)

        def gated(calls: list[list[str]]) -> bool:
            return any("check-runs" in " ".join(c) for c in calls)

        def config_reads(calls: list[list[str]]) -> list[int]:
            return [i for i, c in enumerate(calls) if "ship-pr-merge-build" in " ".join(c)]

        def gate_read(calls: list[list[str]]) -> int:
            return next(i for i, c in enumerate(calls) if "check-runs" in " ".join(c))

        for entry in self.entries():
            with self.subTest(entry=entry[0], config="present"):
                self.route(config)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("REFUSING to merge o/r#7 before the wait: o/r's .github/ship-pr-merge-build", done.stderr)
                self.assertIn("does not run inside a git checkout", done.stderr)
                self.assertIn("name one with -C <clone>", done.stderr)
                self.assertFalse(gated(self.calls()), "the gate read nothing")
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], config="present, from a clone"):
                self.route(valid)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30", cwd=clone)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                reads = config_reads(self.calls())
                self.assertEqual(len(reads), 1, "the build step's read alone")
                self.assertGreater(reads[0], gate_read(self.calls()), "after the gate, never before the wait")
                self.assertIn("changed no path since their merge base, so no build is possible", done.stdout)
            if entry != self.entries()[0]:
                continue  # The rest is the Python's alone; the forward is pinned by the two above.
            with self.subTest(entry=entry[0], config="absent"):
                self.route(GREEN)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(len(config_reads(self.calls())), 2, "before the wait, and at the build step")
            with self.subTest(entry=entry[0], config="unread"):
                self.route(unread)
                done = self.run_cmd(entry, "merge", "o/r#7", "--wait=30")
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn("could not be read before the wait", done.stderr)
                self.assertIn("Whether the merge needs a build is UNKNOWN", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
            with self.subTest(entry=entry[0], config="present, no wait"):
                self.route(valid)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                reads = config_reads(self.calls())
                self.assertEqual(len(reads), 1, "the build step's read alone")
                self.assertGreater(reads[0], gate_read(self.calls()), "nothing is read early")
            with self.subTest(entry=entry[0], config="unparseable, no wait"):
                self.route(config)
                done = self.run_cmd(entry, "merge", "o/r#7")
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn("is not a merge-build config", done.stderr)
                self.assertEqual([c for c in self.calls() if c[:2] == ["pr", "merge"]], [])
