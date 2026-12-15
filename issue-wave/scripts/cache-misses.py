#!/usr/bin/env python3
"""cache-misses.py: forwards its whole command line to lib/ludics/cachemisses.py through scripts/py.

The module's docstring is the contract: the usage, both readers (Claude Code subagents' transcripts,
and --agy's streams), the output and the exit codes. The reader lives in the package (ludics#1550)
so it runs ludics.proc.run_tool's bounded, process-tree-killing call instead of a copy of it, and
pyright and the package's suites cover it; this file keeps the command name every prompt calls.

It runs under any python3 (written for 3.9, the oldest a Mac's /usr/bin/python3 is):
scripts/py picks the interpreter (>= 3.12) and sets the package path. Elsewhere scripts/py
replaces this process. Under native Windows Python (Git Bash) scripts/py, a bash script, goes
through the bash on PATH, as ludics.proc.command_argv hands it a `#!` script. Each word is
double-quoted, since bash is an MSYS program, which expands an unquoted word of its command
line as a glob, braces included, and reads a doubled backslash as one; the quoting is
lib/ludics/winargs.py's (and so ludics.proc's), the one module of the package this file loads,
written to load under any python3. And MSYS2_ARG_CONV_EXCL=* keeps that bash from rewriting a Unix-shaped argument into a
Windows path as it starts the native interpreter, the caller's own value noted in
LUDICS_CALLER_ARG_CONV_EXCL, which the entry point puts back before it runs anything
(pr-review.sh's forward does the same). The import writes no bytecode: the checkout is a served
skills checkout, which scripts/py's -B keeps free of __pycache__ too.

Started isolated (`python3 -I cache-misses.py`), it keeps that isolation across scripts/py: every
PYTHON* variable of its environment is dropped before scripts/py probes for an interpreter, and
PYTHONNOUSERSITE=1 set, so neither the probes nor the reader see a PYTHONHOME, a PYTHONPATH (and
a sitecustomize there) or a user site that -I ignored. Without -I the environment passes as it is.
"""
import os
import shutil
import subprocess
import sys

CHECKOUT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PY = os.path.join(CHECKOUT, 'scripts', 'py')
ARGV = [PY, '-m', 'ludics.cachemisses', *sys.argv[1:]]
ENV = dict(os.environ)
if sys.flags.isolated:
    ENV = {k: v for k, v in ENV.items() if not k.upper().startswith('PYTHON')}
    ENV['PYTHONNOUSERSITE'] = '1'

if os.name == 'nt':
    shell = shutil.which('bash')
    if shell is None:
        sys.stderr.write('cache-misses.py: no bash on PATH to run scripts/py with\n')
        sys.exit(2)
    caller = ENV.get('MSYS2_ARG_CONV_EXCL')
    ENV.update(MSYS2_ARG_CONV_EXCL='*', LUDICS_CALLER_ARG_CONV_EXCL='' if caller is None else '=' + caller)
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.join(CHECKOUT, 'lib'))
    from ludics.winargs import windows_command_line
    sys.exit(subprocess.run(windows_command_line([shell, *ARGV]), env=ENV, check=False).returncode)
sys.stdout.flush()
os.execve(PY, ARGV, ENV)
