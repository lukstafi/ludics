#!/usr/bin/env python3
"""cache-misses.py: forwards its whole command line to lib/ludics/cachemisses.py through scripts/py.

The module's docstring is the contract: the usage, both readers (Claude Code subagents' transcripts,
and --agy's streams), the output and the exit codes. The reader lives in the package (ludics#1550)
so it runs ludics.proc.run_tool's bounded, process-tree-killing call instead of a copy of it, and
pyright and the package's suites cover it; this file keeps the command name every prompt calls.

It runs under any python3 (written for 3.9, the oldest a Mac's /usr/bin/python3 is) and imports
nothing of the package: scripts/py picks the interpreter (>= 3.12) and sets the package path. Under
native Windows Python (Git Bash) scripts/py, a bash script, goes through the bash on PATH, as
ludics.proc.command_argv hands it a `#!` script, each word double-quoted by the C runtime's rules
(ludics.proc.windows_command_line's, restated here since this file imports nothing): bash is an
MSYS program, which expands an unquoted word of its command line as a glob, braces included. And
MSYS2_ARG_CONV_EXCL=* keeps that bash from rewriting a Unix-shaped argument into a Windows path as
it starts the native interpreter, the caller's own value noted in LUDICS_CALLER_ARG_CONV_EXCL,
which the entry point puts back before it runs anything (pr-review.sh's forward does the same).
Elsewhere scripts/py replaces this process.
"""
import os
import shutil
import subprocess
import sys

PY = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), 'scripts', 'py')
ARGV = [PY, '-m', 'ludics.cachemisses', *sys.argv[1:]]


def quoted(word):
    out, slashes = [], 0
    for char in word:
        if char == '\\':
            slashes += 1
            continue
        out.append('\\' * (2 * slashes + 1) + '"' if char == '"' else '\\' * slashes + char)
        slashes = 0
    return '"' + ''.join(out) + '\\' * (2 * slashes) + '"'


if os.name == 'nt':
    shell = shutil.which('bash')
    if shell is None:
        sys.stderr.write('cache-misses.py: no bash on PATH to run scripts/py with\n')
        sys.exit(2)
    caller = os.environ.get('MSYS2_ARG_CONV_EXCL')
    env = dict(os.environ, MSYS2_ARG_CONV_EXCL='*',
               LUDICS_CALLER_ARG_CONV_EXCL='' if caller is None else '=' + caller)
    sys.exit(subprocess.run(' '.join(quoted(w) for w in [shell, *ARGV]), env=env, check=False).returncode)
sys.stdout.flush()
os.execv(PY, ARGV)
