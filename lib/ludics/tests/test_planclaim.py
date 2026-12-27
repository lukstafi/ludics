"""``issue-planning/scripts/plan.sh`` run whole, on two boxes' clones of a scratch origin (ludics#2112).

A box is a HOME with its own ``self-improve`` clone. Git is the real one. A race inside a push is a
``pre-push`` hook, which git runs after it has read origin's refs and before it sends anything; an
answer that is lost is a ``git`` first on PATH that runs the real one and then fails.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

# Run by path, the module still clears the caller's GIT_* through the package first (#1437).
import ludics.tests  # pyright: ignore[reportUnusedImport]
from ludics import planclaim
from ludics.tests.fake import git_warning_once, half_made_worktree
from ludics.tests.madeonce import copied

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
SCRIPT = os.path.join(ROOT, "issue-planning", "scripts", "plan.sh")
REF = "refs/planning/x"
PLAN = "plans/x.md"

# Stands before git on PATH. $FLAKY maps a word to a mode: the first $FLAKY_TIMES calls with that
# word fail after the real git ran them ("answer") or in its place ("refuse"); "cut" refuses every
# call once a push was made.
FLAKY = r'''
import json, os, subprocess, sys
here, argv = os.path.dirname(os.path.abspath(__file__)), sys.argv[1:]
real = os.environ["REAL_GIT"]
for word, mode in json.loads(os.environ["FLAKY"]).items():
    if word not in argv:
        continue
    if mode == "cut":
        if os.path.exists(os.path.join(here, "seen-push")):
            sys.exit("fatal: unable to access origin")
        continue
    with open(os.path.join(here, "seen-" + word), "a+") as f:
        f.write("x")
        f.seek(0)
        seen = len(f.read())
    if seen <= int(os.environ["FLAKY_TIMES"]):
        if mode == "answer":
            subprocess.run([real, *argv], capture_output=True)
        sys.exit("fatal: unable to access origin")
os.execv(real, ["git", *argv])
'''


ENV = {**os.environ, **{f"GIT_{role}_{what}": said for role in ("AUTHOR", "COMMITTER")
                        for what, said in (("NAME", "t"), ("EMAIL", "t@example.com"))}}


def git(where: str, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", "-C", where, *args], env=env or ENV, check=True, stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf-8").stdout.strip()


def write(where: str, path: str, text: str) -> None:
    os.makedirs(os.path.dirname(os.path.join(where, path)), exist_ok=True)
    with open(os.path.join(where, path), "w", encoding="utf-8") as f:
        f.write(text)


def world(top: str) -> None:
    """The origin, what seeded it, and the clones of boxes a and b."""
    origin, seed = os.path.join(top, "hub.git"), os.path.join(top, "seed")
    git(top, "init", "-q", "--bare", "-b", "main", origin)
    git(top, "init", "-q", "-b", "main", seed)
    write(seed, PLAN, "top\n\n\n\nmiddle\n\n\n\nend\n")
    write(seed, "plans/y.md", "one\n")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "init")
    git(seed, "push", "-q", origin, "main")
    for name in ("a", "b"):
        os.mkdir(os.path.join(top, name))
        git(top, "clone", "-q", origin, os.path.join(top, name, "self-improve"))


class PlanCase(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="ludics-planclaim.")
        self.addCleanup(scratch.cleanup)
        self.top = os.path.realpath(scratch.name)
        self.env = {**ENV, "TMPDIR": self.top}
        # Not "origin.git": git takes a remote it does not know for a path, and would find that one here.
        self.origin = os.path.join(self.top, "hub.git")
        copied(world, self.top)
        self.a, self.b = os.path.join(self.top, "a"), os.path.join(self.top, "b")
        self.message = os.path.join(self.top, "message")
        with open(self.message, "w", encoding="utf-8") as f:
            f.write("Plan x\n\n#7 landed\n\nPlans-checked: 2026-12-26T10:00:00Z\n")

    # --- the scratch world ---

    def git(self, where: str, *args: str, env: dict[str, str] | None = None) -> str:
        return git(where, *args, env=env or self.env)

    def repo(self, home: str) -> str:
        return os.path.join(home, "self-improve")

    def write(self, where: str, path: str, text: str) -> None:
        write(where, path, text)

    def read(self, where: str, path: str = PLAN) -> str:
        with open(os.path.join(where, path), encoding="utf-8") as f:
            return f.read()

    def plan(self, home: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([SCRIPT, *args], env={**self.env, "HOME": home, **env}, stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", check=False)

    def ends(self, done: subprocess.CompletedProcess[str], rc: int, *texts: str) -> str:
        self.assertEqual(done.returncode, rc, done.stdout + done.stderr)
        for text in texts:
            self.assertIn(text, done.stdout + done.stderr)
        return done.stdout

    def claim(self, home: str) -> str:
        """The tree of a claim that must succeed."""
        out = self.ends(self.plan(home, "claim", "x"), 0, "CLAIMED x ")
        return out.splitlines()[-1].removeprefix("tree: ")

    def held(self) -> str:
        """The commit that holds the plan on origin, or nothing."""
        return self.git(self.origin, "for-each-ref", "--format=%(objectname)", REF)

    def on_main(self, path: str = PLAN) -> str:
        return self.git(self.origin, "show", f"main:{path}")

    def land(self, path: str, text: str) -> None:
        """Another session pushes one file to main."""
        seed = os.path.join(self.top, "seed")
        self.git(seed, "pull", "-q", self.origin, "main")
        self.write(seed, path, text)
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-qm", f"edit {path}")
        self.git(seed, "push", "-q", self.origin, "main")

    def dead_claim(self) -> str:
        """A claim as old as a dead run's, made by the commands the skill's text had before the script."""
        when = f"{int(time.time()) - planclaim.DEAD - 5} +0000"
        repo = self.repo(self.b)
        old = self.git(repo, "commit-tree", "-p", "origin/main", "-m", "planning x: b, 1", "origin/main^{tree}",
                       env={**self.env, "GIT_COMMITTER_DATE": when})
        self.git(repo, "push", "-q", f"--force-with-lease={REF}:", "origin", f"{old}:{REF}")
        return old

    def during_push(self, home: str, script: str) -> None:
        """Run ``script`` inside a push from ``home``, once origin's refs are read. The push it
        fails in goes no further, and only the one it succeeds in ends it."""
        hook = os.path.join(self.repo(home), ".git", "hooks", "pre-push")
        with open(hook, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nset -e\nunset $(git rev-parse --local-env-vars)\n{script}\nrm "$0"\n')
        os.chmod(hook, 0o755)

    def other_git(self) -> str:
        return f"git -C {shlex.quote(self.repo(self.b))}"

    def flaky(self, modes: dict[str, str], times: int = 1) -> dict[str, str]:
        bin_dir = tempfile.mkdtemp(prefix="bin.", dir=self.top)
        real = shutil.which("git")
        assert real is not None
        program = os.path.join(bin_dir, "git")
        with open(program, "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\n{FLAKY}")
        os.chmod(program, 0o755)
        return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "REAL_GIT": real,
                "FLAKY": json.dumps(modes), "FLAKY_TIMES": str(times)}


class Claim(PlanCase):
    def test_a_claim_makes_a_tree_of_main_as_it_is_now(self) -> None:
        self.land("plans/y.md", "landed later\n")
        tree = self.claim(self.a)
        self.assertEqual(self.read(tree, "plans/y.md"), "landed later\n")
        self.assertRegex(self.git(self.origin, "log", "-1", "--format=%s", REF), "^planning x: .+, .{36}$")
        self.assertEqual(self.read(self.repo(self.a), "plans/y.md"), "one\n", "the served checkout was moved")

    def test_a_tree_is_made_over_another_adds_empty_commondir(self) -> None:
        with half_made_worktree(self.repo(self.a)) as adds:
            done = self.plan(self.a, "claim", "x", PATH=os.environ["PATH"])
            self.assertEqual(len(adds()), 2)
        self.ends(done, 0, "CLAIMED x ")

    def test_a_second_claimant_is_held_off(self) -> None:
        self.claim(self.a)
        first = self.held()
        done = self.plan(self.b, "claim", "x")
        self.ends(done, 3, "HELD: ", "'planning x: ")
        self.assertRegex(done.stderr, r", [0-9]+ s old\. Stop here")
        self.assertEqual(self.held(), first)
        self.ends(self.plan(self.b, "claim", "y"), 0, "CLAIMED y ")

    def test_a_claimant_that_comes_first_inside_the_push_wins(self) -> None:
        other = self.git(self.repo(self.b), "commit-tree", "-m", "planning x: b, 2", "origin/main^{tree}")
        self.during_push(self.a, f"{self.other_git()} push -q origin {other}:{REF}")
        self.ends(self.plan(self.a, "claim", "x"), 3, "'planning x: b, 2'")
        self.assertEqual(self.held(), other)

    def test_a_dead_claim_is_taken_over(self) -> None:
        old = self.dead_claim()
        self.ends(self.plan(self.a, "claim", "x"), 0, "taken over from a dead run: 'planning x: b, 1'")
        self.assertNotIn(self.held(), ("", old))

    def test_of_two_that_take_over_one_dead_claim_one_wins(self) -> None:
        old = self.dead_claim()
        other = self.git(self.repo(self.b), "commit-tree", "-m", "planning x: b, 3", "origin/main^{tree}")
        # Git tells the hook what the ref holds. A's first push finds the dead claim and stops before the
        # hook, so the push the other run comes into is the takeover.
        self.during_push(self.a, f'grep -q " {old}$"\n{self.other_git()} push -q --force origin {other}:{REF}')
        self.ends(self.plan(self.a, "claim", "x"), 3, "'planning x: b, 3'")
        self.assertEqual(self.held(), other)

    def test_a_claim_whose_answer_is_lost_is_held(self) -> None:
        self.ends(self.plan(self.a, "claim", "x", **self.flaky({"push": "answer"})), 0, "CLAIMED x ")
        self.assertNotEqual(self.held(), "")

    def test_an_origin_that_does_not_answer_gives_no_claim(self) -> None:
        self.ends(self.plan(self.a, "claim", "x", **self.flaky({"push": "refuse"}, 9)), 1, "could not be claimed")
        self.ends(self.plan(self.a, "claim", "x", **self.flaky({"fetch": "refuse"}, 9)), 1, "Plan nothing")
        self.assertEqual(self.held(), "")

    def test_a_claim_with_no_tree_is_given_up(self) -> None:
        done = self.plan(self.a, "claim", "x", **self.flaky({"worktree": "refuse"}))
        self.ends(done, 1, "no tree could be made", "is given up")
        self.assertEqual(self.held(), "")
        self.assertEqual([name for name in os.listdir(self.top) if name.startswith("plan-")], [])


class Release(PlanCase):
    def test_a_release_deletes_the_claim_and_the_tree(self) -> None:
        tree = self.claim(self.a)
        self.ends(self.plan(self.a, "release", tree), 0, "RELEASED x")
        self.assertEqual(self.held(), "")
        self.assertFalse(os.path.exists(tree))
        self.claim(self.b)

    def test_a_lost_claim_is_left_to_its_new_holder(self) -> None:
        tree = self.claim(self.a)
        self.git(self.origin, "update-ref", "-d", REF)
        self.claim(self.b)
        other = self.held()
        self.ends(self.plan(self.a, "release", tree), 4, "LOST: ", "'planning x: ", "may not be published yet")
        self.assertEqual(self.held(), other)
        self.assertFalse(os.path.exists(tree))

    def test_a_tree_that_stays_is_reported(self) -> None:
        for taken, rc, says in ((False, 0, "RELEASED x"), (True, 4, "LOST: ")):
            with self.subTest(says):
                tree = self.claim(self.a)
                self.git(tree, "worktree", "lock", tree)
                if taken:
                    self.git(self.origin, "update-ref", "-d", REF)
                done = self.plan(self.a, "release", tree)
                self.ends(done, rc, says, f"THE TREE {tree} IS STILL THERE")
                self.assertNotIn("is removed", done.stdout + done.stderr)

    def test_a_release_is_tried_twice(self) -> None:
        self.ends(self.plan(self.a, "release", self.claim(self.a), **self.flaky({"push": "refuse"})), 0, "RELEASED x")
        tree = self.claim(self.a)
        self.ends(self.plan(self.a, "release", tree, **self.flaky({"push": "refuse"}, 2)), 1, "may stand for two hours")
        self.assertNotEqual(self.held(), "")
        self.assertFalse(os.path.exists(tree))

    def test_only_a_tree_of_a_claim_is_taken(self) -> None:
        for path in (self.repo(self.a), os.path.join(self.top, "seed"), os.path.join(self.top, "absent")):
            with self.subTest(path):
                self.ends(self.plan(self.a, "release", path), 2, "is no tree that `plan.sh claim` made")
                self.ends(self.plan(self.a, "publish", path, self.message), 2, "is no tree")
        self.assertTrue(os.path.isfile(os.path.join(self.repo(self.a), PLAN)))


class Publish(PlanCase):
    def setUp(self) -> None:
        super().setUp()
        self.tree = self.claim(self.a)

    def publish(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.plan(self.a, "publish", self.tree, self.message, **env)

    def published(self, done: subprocess.CompletedProcess[str], text: str) -> None:
        out = self.ends(done, 0, "PUBLISHED x ")
        self.assertEqual(self.on_main(), text)
        self.assertEqual(self.held(), "")
        self.assertFalse(os.path.exists(self.tree))
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%H", "main", "--", PLAN), out.split()[2].rstrip(";"))

    def test_the_plan_lands_and_the_claim_goes(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.published(self.publish(), "mine")
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%B", "main"), self.read(self.top, "message").strip())

    def test_a_first_plan_lands(self) -> None:
        self.ends(self.plan(self.a, "claim", "new"), 0)
        self.git(self.repo(self.a), "config", "status.showUntrackedFiles", "no")
        tree = next(os.path.join(self.top, name) for name in os.listdir(self.top) if name.startswith("plan-new."))
        self.write(tree, "plans/new.md", "first\n")
        self.ends(self.plan(self.a, "publish", tree, self.message), 0, "PUBLISHED new ")
        self.assertEqual(self.on_main("plans/new.md"), "first")

    def test_a_main_that_moved_elsewhere_is_rebased_onto(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.land("plans/y.md", "two\n")
        self.published(self.publish(), "mine")
        self.assertEqual(self.on_main("plans/y.md"), "two")

    def test_a_main_that_moves_inside_the_push_loses_nothing(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        repo = self.repo(self.b)
        self.write(repo, "plans/y.md", "raced\n")
        self.git(repo, "commit", "-qam", "race")
        self.during_push(self.a, f"{self.other_git()} push -q origin main")
        self.published(self.publish(), "mine")
        self.assertEqual(self.on_main("plans/y.md"), "raced")

    def test_a_claim_lost_inside_the_push_publishes_nothing(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        repo, before = self.repo(self.b), self.on_main()
        other = self.git(repo, "commit-tree", "-m", "planning x: b, 4", "origin/main^{tree}")
        self.during_push(self.a, f"{self.other_git()} push -q --force origin {other}:{REF}")
        self.ends(self.publish(), 4, "LOST: ", "'planning x: b, 4'")
        self.assertEqual((self.on_main(), self.held()), (before, other))
        self.assertFalse(os.path.exists(self.tree))

    def test_a_claim_lost_to_a_run_that_has_ended_publishes_nothing(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.git(self.origin, "update-ref", "-d", REF)
        before = self.on_main()
        self.ends(self.publish(), 4, "LOST: ", "it has ended")
        self.assertEqual(self.on_main(), before)

    def test_a_push_whose_answer_is_lost_is_found_published(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.published(self.publish(**self.flaky({"push": "answer"})), "mine")

    def test_a_publication_nobody_could_confirm_is_found_by_the_next_call(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        done = self.publish(**self.flaky({"push": "answer", "ls-remote": "cut"}, 9))
        self.ends(done, 1, "NOT KNOWN TO BE PUBLISHED")
        self.published(self.publish(), "mine")

    def test_an_unreachable_origin_leaves_the_tree_for_another_call(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.ends(self.publish(**self.flaky({"push": "refuse"}, 9)), 1, "NOT KNOWN TO BE PUBLISHED", self.tree)
        self.assertNotEqual(self.held(), "")
        self.land("plans/y.md", "two\n")
        self.published(self.publish(), "mine")

    def test_what_changed_after_a_landed_push_is_kept(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.ends(self.publish(**self.flaky({"push": "answer", "ls-remote": "cut"}, 9)), 1)
        self.write(self.tree, PLAN, "mine, and more\n")
        self.ends(self.publish(), 1, "an earlier call published the plan of x", self.tree)
        self.assertEqual((self.on_main(), self.read(self.tree)), ("mine", "mine, and more\n"))

    def test_a_hand_edit_is_shown_and_left_to_the_run(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.land(PLAN, "hand\n")
        self.land("plans/y.md", "two\n")
        self.ends(self.publish(), 5, "+hand\n", "EDITED: ")
        self.assertEqual((self.read(self.tree), self.on_main()), ("mine\n", "hand"))
        self.assertNotEqual(self.held(), "")
        self.land(PLAN, "hand again\n")
        self.assertNotIn("+hand\n", self.ends(self.publish(), 5, "+hand again\n"))
        self.write(self.tree, PLAN, "hand again and mine\n")
        self.published(self.publish(), "hand again and mine")
        self.assertEqual(self.on_main("plans/y.md"), "two")

    def test_a_hand_edit_is_seen_only_once_it_was_shown(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.land(PLAN, "hand\n")
        for mode in ("refuse", "answer"):
            self.ends(self.publish(**self.flaky({"diff": mode})), 1, "NOT KNOWN TO BE PUBLISHED")
        self.ends(self.publish(), 5, "+hand\n")

    def test_a_hand_edit_of_the_mode_alone_is_shown_and_kept(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        seed = os.path.join(self.top, "seed")
        self.git(seed, "update-index", "--chmod=+x", PLAN)
        self.git(seed, "commit", "-qm", "mode")
        self.git(seed, "push", "-q", self.origin, "main")
        self.ends(self.publish(), 5, "new mode 100755", "EDITED: ")
        self.published(self.publish(), "mine")
        self.assertTrue(self.git(self.origin, "ls-tree", "main", "--", PLAN).startswith("100755 "))

    def test_a_plan_on_main_that_is_no_regular_file_is_refused(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        seed = os.path.join(self.top, "seed")
        blob = self.git(seed, "rev-parse", f"HEAD:{PLAN}")  # the same bytes, as a symlink's target
        self.git(seed, "update-index", "--cacheinfo", f"120000,{blob},{PLAN}")
        self.git(seed, "commit", "-qm", "link")
        self.git(seed, "push", "-q", self.origin, "main")
        head = self.git(self.origin, "rev-parse", "main")
        self.ends(self.publish(), 1, "plans/x.md is not a regular file in", "mode 120000")
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), head)
        self.assertNotEqual(self.held(), "")

    def test_a_takeover_that_published_and_ended_is_a_lost_claim(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.git(self.origin, "update-ref", "-d", REF)
        theirs = self.claim(self.b)
        self.write(theirs, PLAN, "theirs\n")
        self.ends(self.plan(self.b, "publish", theirs, self.message), 0, "PUBLISHED x ")
        self.ends(self.publish(), 4, "LOST: ", "it has ended")
        self.assertEqual(self.on_main(), "theirs")

    def test_a_commit_holds_the_plan_alone_whatever_the_index_holds(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.write(self.tree, "plans/y.md", "hidden\n")
        self.git(self.tree, "add", "plans/y.md")
        self.git(self.tree, "commit", "-qm", "by hand")
        self.published(self.publish(), "mine")
        self.assertEqual(self.on_main("plans/y.md"), "one")

    def test_a_tree_that_stays_is_reported(self) -> None:
        self.write(self.tree, PLAN, "mine\n")
        self.git(self.tree, "worktree", "lock", self.tree)
        self.ends(self.publish(), 0, "PUBLISHED x ", f"THE TREE {self.tree} IS STILL THERE")
        self.assertEqual((self.on_main(), self.held()), ("mine", ""))

    def test_a_tree_git_does_not_read_whole_is_refused_with_nothing_pushed(self) -> None:
        """ludics#2191: the tree goes once the plan is published, and what git could not list with it."""
        self.write(self.tree, PLAN, "mine\n")
        with git_warning_once() as reads:
            self.ends(self.publish(PATH=os.environ["PATH"]), 2,
                      "git did not read the whole of this tree (warning: could not open directory 'shut/'); nothing was pushed")
            self.assertEqual(reads(), 1)
            self.assertTrue(self.held())
            self.published(self.publish(PATH=os.environ["PATH"]), "mine")

    def test_what_is_no_plan_is_refused_with_nothing_pushed(self) -> None:
        before = self.git(self.origin, "rev-parse", "main")
        self.ends(self.publish(), 2, "nothing to publish")
        self.write(self.tree, PLAN, "mine\n")
        self.write(self.tree, "plans/y.md", "mine too\n")
        self.write(self.tree, "a b", "stray\n")
        self.ends(self.publish(), 2, "a run changes plans/x.md alone", r"a\ b, plans/y.md")
        os.remove(os.path.join(self.tree, "a b"))
        self.git(self.tree, "add", "plans/y.md")
        self.write(self.tree, "plans/y.md", "one\n")
        self.ends(self.publish(), 2, "this tree changes plans/y.md;")
        self.git(self.tree, "reset", "-q", "--", "plans/y.md")
        self.ends(self.plan(self.a, "publish", self.tree, self.message + "s"), 2, "no message file")
        os.remove(os.path.join(self.tree, PLAN))
        self.ends(self.publish(), 2, "not a regular file")
        self.assertEqual(self.git(self.origin, "rev-parse", "main"), before)
        self.write(self.tree, PLAN, "mine\n")
        self.published(self.publish(), "mine")


class Serve(PlanCase):
    def served(self) -> str:
        return self.ends(self.plan(self.a, "serve", "x"), 0, "SERVED x")

    def unserved(self, core: str = "x") -> str:
        done = self.plan(self.a, "serve", core)
        self.assertEqual(self.ends(done, 1, "NOT KNOWN TO BE SERVED"), "")
        return done.stderr

    def test_the_checkout_is_brought_to_the_published_plan(self) -> None:
        self.served()
        self.land(PLAN, "newer\n")
        self.served()
        self.assertEqual(self.read(self.repo(self.a)), "newer\n")

    def test_a_copy_that_differs_is_reported_and_left(self) -> None:
        repo = self.repo(self.a)
        for flag in ("", "--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag or "a plain edit"):
                if flag:
                    self.git(repo, "update-index", flag, PLAN)
                self.write(repo, PLAN, "hand\n")
                self.assertIn("plans/x.md differs", self.unserved())
                self.assertEqual(self.read(repo), "hand\n")

    def test_a_plan_published_as_the_checkout_moves_is_not_passed_over(self) -> None:
        self.land(PLAN, "newer\n")
        hook = os.path.join(self.repo(self.a), ".git", "hooks", "post-merge")
        script = f"echo newest > {shlex.quote(os.path.join(self.repo(self.b), PLAN))}\n"
        self.git(self.repo(self.b), "pull", "-q", "origin", "main")
        with open(hook, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nset -e\nunset $(git rev-parse --local-env-vars)\n{script}"
                    f"{self.other_git()} commit -qam newest\n{self.other_git()} push -q origin main\n")
        os.chmod(hook, 0o755)
        self.assertIn("plans/x.md differs", self.unserved())
        self.assertEqual(self.on_main(), "newest")

    def test_a_plan_the_checkout_leaves_out_is_not_served(self) -> None:
        self.git(self.repo(self.a), "sparse-checkout", "set", "--no-cone", "/plans/y.md")
        self.assertIn("No such file", self.unserved())

    def test_a_plan_never_published_is_not_served(self) -> None:
        self.unserved("none")
        for text in ("local\n", ""):
            self.write(self.repo(self.a), "plans/none.md", text)
            self.unserved("none")

    def test_an_origin_out_of_reach_leaves_it_unknown(self) -> None:
        self.served()
        self.land(PLAN, "newer\n")
        self.git(self.repo(self.a), "remote", "set-url", "origin", os.path.join(self.top, "gone.git"))
        self.assertIn("git fetch failed", self.unserved())

    def test_another_sessions_work_is_left_alone(self) -> None:
        repo = self.repo(self.a)
        self.git(repo, "checkout", "-q", "-b", "side")
        self.served()  # the same bytes, whatever the branch
        self.land(PLAN, "newer\n")
        self.assertIn("the checkout is on side", self.unserved())
        self.git(repo, "checkout", "-q", "main")
        self.write(repo, PLAN, "their edit\n")
        self.assertIn("git merge failed", self.unserved())
        self.assertEqual(self.read(repo), "their edit\n")
        self.git(repo, "commit", "-qam", "their commit")
        theirs = self.git(repo, "rev-parse", "HEAD")
        self.assertIn("git merge failed", self.unserved())
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), theirs)

    def test_an_ignored_draft_is_not_overwritten(self) -> None:
        repo = self.repo(self.a)
        with open(os.path.join(repo, ".git", "info", "exclude"), "a", encoding="utf-8") as f:
            f.write("plans/new.md\n")
        self.write(repo, "plans/new.md", "draft\n")
        self.land("plans/new.md", "published\n")
        self.assertIn("git merge failed", self.unserved("new"))
        self.assertEqual(self.read(repo, "plans/new.md"), "draft\n")

    def test_a_fifo_in_the_plans_place_is_not_waited_on(self) -> None:
        full = os.path.join(self.repo(self.a), PLAN)
        os.remove(full)
        os.mkfifo(full)
        self.assertIn("not a regular file", self.unserved())


class CommandLine(PlanCase):
    def test_usage(self) -> None:
        self.assertEqual(self.ends(self.plan(self.a, "--help"), 0), planclaim.USAGE + "\n")
        for argv in ([], ["claim"], ["claim", "a/b"], ["claim", "x", "y"], ["publish", "t"], ["serve", ""], ["take", "x"]):
            with self.subTest(argv):
                self.ends(self.plan(self.a, *argv), 2, planclaim.USAGE)
        self.assertEqual(self.held(), "")

    def test_a_box_without_the_checkout_is_refused(self) -> None:
        for verb in ("claim", "serve"):
            self.ends(self.plan(self.top, verb, "x"), 2, "no such directory: ")
            enclosed = os.path.join(self.repo(self.a), "home")
            os.makedirs(os.path.join(enclosed, "self-improve"), exist_ok=True)
            self.ends(self.plan(enclosed, verb, "x"), 2, "not the root of a git work tree: ")
        self.assertEqual(self.held(), "")

    def test_a_callers_git_dir_is_not_followed(self) -> None:
        other = os.path.join(self.top, "seed", ".git")
        self.ends(self.plan(self.a, "claim", "x", GIT_DIR=other), 0, "CLAIMED x")
        self.assertNotEqual(self.held(), "")

    def test_the_skill_calls_the_script_and_holds_no_push(self) -> None:
        with open(os.path.join(ROOT, "issue-planning", "SKILL.md"), encoding="utf-8") as f:
            skill = f.read()
        self.assertEqual({verb for verb in re.findall(r"plan\.sh ([a-z]+)", skill)},
                         {"claim", "release", "publish", "serve"})
        self.assertNotRegex(skill, r"git [^\n]*\b(push|commit|merge|rebase|worktree|ls-remote|commit-tree)\b")


if __name__ == "__main__":
    unittest.main()
