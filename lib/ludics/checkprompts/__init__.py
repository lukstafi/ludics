"""check-prompts: prompt hygiene, the small deterministic checks on the prompts themselves.

The Python form of ``scripts/check-prompts.sh`` (ludics-lite#403), which is now the one-line
forward to ``scripts/py -m ludics.checkprompts``. It is the one CI job that runs on every head
regardless of what changed (ludics-lite#55): a prompt-only PR would otherwise reach the merge gate
with no verdict at all, which ``pr-review.sh merge`` refuses as ABSENT.

    check-prompts.sh [root]        every check over the given root or this checkout by default.
                                   Only the default run requires the word-ceiling register.
    check-prompts.sh --one <dir>   one prompt directory, frontmatter only: no index and no
                                   directory-name equality, since installed scheduler IDs may
                                   differ from prompt names
    check-prompts.sh --ceilings [root]   no check: prints the word-ceiling register with each
                                   line at its file's size today (ceilings.py, #1553)

Exit 0 when everything passes, 1 otherwise, 2 on a usage error. Each verdict is a line on stdout,
``ok: …`` or ``FAIL: <file>: …``, and under GitHub Actions each failure is also an ``::error``
annotation on the file it names.

The checks, each in its own module:
  frontmatter  every ``*/SKILL.md`` and ``routines/*/SKILL.md``: a flat YAML map, values in a
               string-only subset, ``name`` equal to the directory;
  registers    the README index of those directories, and the test-fixture register (README and
               CI workflows);
  slots        the mac-studio correctness-slot count, fleet-worker.sh against every statement;
  roster       the planners' box-name lists and issue-wave's fleet list against the worker's
               ``DEFAULT_BOXES`` (#853);
  drift        each routine sync-routines.sh installs runs it (ludics-lite#199);
  cleanup      ship-pr/SKILL.md against post-merge-cleanup.sh's usage text (ludics-lite#276);
  links        relative Markdown links and their anchors (ludics-lite#260).
  verdicts     no shell or skill-text reader compares bg-run.sh wait's whole verdict line
               (ludics-lite#826).
  suitemap     lib/ludics/README.md's map of the suites that drive each module: every module
               has a line, and every suite and section it names exists (#718).
  readwhen     ship-pr's "What to read when" paragraph, and issue-wave's Landing bullet that
               points to it: every italic section name is a heading of ship-pr/SKILL.md.
  ceilings     every ``SKILL.md`` and ``references/*.md`` within its word ceiling in
               scripts/prompt-word-ceilings.txt (#1479).

Every reader works on the C-locale (byte) view of the files, as the shell's did under
``LC_ALL=C``; ``bytes_view`` says why that is part of the contract. Every scanner here reads LINE
SHAPES, and text crafted to carry a shape without the substance, or the substance in another shape,
is outside it (README, Tests; ludics-lite#75): each module states its grammar as that boundary.
"""
