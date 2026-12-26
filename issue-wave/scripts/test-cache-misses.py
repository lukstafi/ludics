#!/usr/bin/env python3
"""cache-misses.py over fixture transcripts: what counts as a miss, its cause, and the exit code."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).with_name('cache-misses.py')


def stamp(seconds):
    return f'2026-10-17T{12 + seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.000Z'


def reply(at, mid, read, written, tool=None, command='', stop=None, output=0, short=None,
          model='claude-opus-5-5'):
    content = [{'type': 'text', 'text': 'ok'}]
    if tool:
        content.append({'type': 'tool_use', 'id': f'tu-{mid}', 'name': tool, 'input': {'command': command}})
    usage = {'input_tokens': 2, 'cache_read_input_tokens': read, 'cache_creation_input_tokens': written,
             'output_tokens': output}
    if short is not None:
        usage['cache_creation'] = {'ephemeral_5m_input_tokens': short, 'ephemeral_1h_input_tokens': written - short}
    message = {'id': mid, 'model': model, 'content': content, 'usage': usage}
    if stop:
        message['stop_reason'] = stop
    return {'type': 'assistant', 'timestamp': stamp(at) if isinstance(at, int) else at, 'message': message}


def result(at):
    return {'type': 'user', 'timestamp': stamp(at),
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'x', 'content': 'RUNNING'}]}}


def message(at, text, meta=False):
    entry = {'type': 'user', 'timestamp': stamp(at), 'message': {'role': 'user', 'content': text}}
    if meta:
        entry['isMeta'] = True
    return entry


def boundary(at, precomputed, before=250000, after=13000):
    meta = {'trigger': 'auto', 'preTokens': before, 'postTokens': after}
    if precomputed:
        meta['precomputed'] = True
    return {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': stamp(at), 'compactMetadata': meta}


class CacheMisses(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def transcript(self, name, entries, subdir='subagents', session='session'):
        path = self.root / 'proj' / session / subdir / f'{name}.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(e) + '\n' for e in entries))
        return path

    def run_report(self, *extra):
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--projects', str(self.root),
                               '--since', '2000-01-01', *extra], capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_a_long_block_is_a_miss_put_down_to_its_tool(self):
        self.transcript('agent-a', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 40000, 'Bash', '~/.claude/skills/issue-wave/scripts/bg-run.sh wait /x/run-1'),
            result(541),
            reply(545, 'm2', 0, 41000, 'Bash', 'fleet-worker.sh execution slot -- dune test'),
            result(600),
            reply(602, 'm3', 41000, 300),
        ])
        rc, out = self.run_report('--list')
        self.assertEqual(rc, 1, out)
        self.assertIn('cache-misses: 1 miss turns of 3 in 1 subagent transcripts, 41000 tokens written; '
                      '1 after a block', out)
        self.assertIn('  bg-run wait: 1 turns, 41000 tokens, gaps 540-540 s', out)
        self.assertRegex(out, r'agent-a\.jsonl 2026-10-17T12:09:05\.000Z gap=540 written=41000 bg-run wait')

    def test_the_first_turn_a_warm_turn_and_a_small_write_are_no_miss(self):
        self.transcript('agent-b', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 40000, 'Bash', 'bg-run.sh wait /x/run-1'),
            result(241),
            reply(242, 'm2', 40000, 500, 'Bash', 'ls'),
            result(250),
            reply(251, 'm3', 40500, 9000, 'Read'),
            result(900),
            reply(901, 'm4', 100, 1500),
        ])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines()[0], 'cache-misses: 0 miss turns of 4 in 1 subagent transcripts, '
                                              '0 tokens written; 0 after a block')

    def test_a_resume_is_reported_but_does_not_alert(self):
        self.transcript('agent-c', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 40000, 'SubagentHandback'),
            result(2),
            message(1200, 'EXECUTION_ASSIGNED w-1'),
            reply(1201, 'm2', 0, 40500, 'Bash', 'echo'),
            result(1202),
            reply(1203, 'm3', 0, 40600),
        ])
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('  resume: 1 turns, 40500 tokens', out)
        self.assertIn('  bash: 1 turns, 40600 tokens, gaps 1-1 s', out)
        self.transcript('agent-c', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 40000, 'Bash', 'bg-run.sh wait /x/run-1'),
            result(240),
            message(1200, 'go on'),
            reply(1201, 'm2', 0, 40500),
        ])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('1 miss turns of 2 in 1 subagent transcripts, 40500 tokens written; 0 after a block', out)

    def test_a_streamed_message_counts_once_and_main_sessions_are_not_read(self):
        long_wait = reply(1, 'm1', 0, 40000, 'Bash', 'bg-run.sh wait /x/run-1')
        self.transcript('agent-d', [message(0, 'brief'), long_wait, result(400),
                                    reply(401, 'm2', 0, 40000), reply(402, 'm2', 0, 40000, 'Bash', 'ls')])
        main = self.root / 'proj' / 'main.jsonl'
        main.write_text(json.dumps(reply(1, 'x', 0, 40000)) + '\n' + json.dumps(reply(9000, 'y', 0, 40000)) + '\n')
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('cache-misses: 1 miss turns of 2 in 1 subagent transcripts', out)

    def test_since_skips_older_transcripts(self):
        path = self.transcript('agent-e', [message(0, 'brief'), reply(1, 'm1', 0, 40000, 'Bash', 'x'),
                                           result(400), reply(401, 'm2', 0, 40000)])
        os.utime(path, (946684800, 946684800))  # 2000-01-01
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--projects', str(self.root),
                               '--since', '2026-10-01'], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'cache-misses: 0 miss turns of 0 in 0 subagent transcripts, 0 tokens written; '
                             '0 after a block\ncost: reads 0, writes 0, uncached 0, output 0 tokens; '
                             'reads 0%, writes 0%, uncached 0%, output 0%\n'
                             'compactions: 0 (0 precomputed), 0 tokens before, 0 after\n'))

    def test_a_message_to_a_worker_whose_turn_ended_is_a_resume(self):
        # The runtime delivers SendMessage as a meta entry; the worker's last tool was a Bash wait.
        self.transcript('agent-f', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 40000, 'Bash', 'bg-run.sh wait /x/run-1'),
            result(300),
            reply(301, 'm2', 40000, 100, stop='end_turn'),
            message(3000, 'The coordinator sent a message while you were working:\nEXECUTION_CONCLUDED w-1 pass',
                    meta=True),
            reply(3001, 'm3', 0, 40200, 'Bash', 'ls'),
        ])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('  resume: 1 turns, 40200 tokens, gaps 2699-2699 s', out)

    def test_the_cost_line_weighs_each_kind_by_its_price(self):
        # reads 1e6 x 0.05 = 50000; writes 20000 at 1h x 2 + 40000 at 5m x 1.25 = 90000;
        # uncached 2 x 2 = 4; output 2000 x 5 = 10000: 150004 in all.
        self.transcript('agent-g', [
            message(0, 'brief'),
            reply(1, 'm1', 500000, 40000, 'Bash', 'ls', output=1000, short=40000),
            result(2),
            reply(3, 'm2', 500000, 20000, output=400),
            reply(4, 'm2', 500000, 20000, output=1000),  # the same message streamed: its latest record counts
        ])
        rc, out = self.run_report()
        self.assertEqual(out.splitlines()[1], 'cost: reads 1000000, writes 60000, uncached 4, output 2000 tokens; '
                                              'reads 33%, writes 60%, uncached 0%, output 7%')

    def test_a_cache_read_is_weighed_by_its_messages_model(self):
        # One message per case: 1e6 read x the model's rate, 25000 written at 1h x 2 = 50000, uncached 2.
        for model, reads, writes in (('claude-opus-5-6', 50, 50), ('claude-opus-5-5', 50, 50),
                                     ('claude-sonnet-5-6', 50, 50), ('claude-fable-5-2', 33, 67),
                                     ('claude-opus-5', 67, 33), ('claude-haiku-5-5', 67, 33),
                                     ('claude-haiku-4-5-20251001', 67, 33)):
            with self.subTest(model=model):
                self.transcript('agent-m', [message(0, 'brief'), reply(1, 'm1', 1000000, 25000, model=model)])
                rc, out = self.run_report()
                self.assertEqual(out.splitlines()[1],
                                 'cost: reads 1000000, writes 25000, uncached 2, output 0 tokens; '
                                 f'reads {reads}%, writes {writes}%, uncached 0%, output 0%')

    def test_one_transcripts_models_are_each_weighed_at_their_own_rate(self):
        # 1e6 x 0.05 + 1e6 x 0.025 + 1e6 x 0.1 = 175000 of reads; 87500 at 1h x 2 = 175000 of writes.
        self.transcript('agent-n', [
            message(0, 'brief'),
            reply(1, 'm1', 1000000, 87500, 'Bash', 'ls', model='claude-opus-5-6'),
            result(2), reply(3, 'm2', 1000000, 0, 'Bash', 'ls', model='claude-fable-5-2'),
            result(4), reply(5, 'm3', 1000000, 0, model='claude-opus-5'),
        ])
        rc, out = self.run_report()
        self.assertEqual(out.splitlines()[1], 'cost: reads 3000000, writes 87500, uncached 6, output 0 tokens; '
                                              'reads 50%, writes 50%, uncached 0%, output 0%')

    def test_session_reads_only_that_sessions_workers(self):
        for session in ('mine', 'other'):
            self.transcript('agent-h', [message(0, 'brief'), reply(1, 'm1', 0, 40000, 'Bash', 'x'),
                                        result(400), reply(401, 'm2', 0, 40000)], session=session)
        rc, out = self.run_report('--session', 'mine')
        self.assertIn('1 miss turns of 2 in 1 subagent transcripts', out)
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--session', '../x'], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_a_compaction_is_counted_and_the_turn_after_it_is_no_miss(self):
        # The precomputed summary's own entry is stamped when it was written, before the boundary.
        summary = message(3300, 'This session is being continued from a previous conversation.')
        self.transcript('agent-i', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 250000, 'Bash', 'ls'),
            result(2),
            reply(3, 'm2', 250000, 500, stop='end_turn'),
            message(4000, 'The coordinator sent a message while you were working:\nEXECUTION_CONCLUDED w-1 pass',
                    meta=True),
            boundary(4000, precomputed=True), summary,
            reply(4002, 'm3', 0, 13500, 'Bash', 'ls'),
            result(4003),
            reply(4004, 'm4', 13500, 200),
        ])
        self.transcript('agent-j', [message(0, 'brief'), reply(1, 'm1', 0, 900000, 'Read'), result(2),
                                    boundary(3, precomputed=False, before=960000, after=9000),
                                    reply(4, 'm2', 0, 9500)])
        rc, out = self.run_report('--list')
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines()[0], 'cache-misses: 0 miss turns of 6 in 2 subagent transcripts, '
                                              '0 tokens written; 0 after a block')
        self.assertEqual(out.splitlines()[2], 'compactions: 2 (1 precomputed), 1210000 tokens before, 22000 after')
        self.assertRegex(out, r'agent-i\.jsonl 2026-10-17T13:06:40\.000Z compaction trigger=auto precomputed=yes '
                              r'before=250000 after=13000')
        self.assertRegex(out, r'agent-j\.jsonl \S+ compaction trigger=auto precomputed=no before=960000 after=9000')

    def test_a_resume_past_the_hour_without_a_compaction_is_a_miss(self):
        self.transcript('agent-k', [
            message(0, 'brief'),
            reply(1, 'm1', 0, 250000, 'Bash', 'ls'),
            result(2),
            reply(3, 'm2', 250000, 500, stop='end_turn'),
            message(3900, 'go on'),
            reply(3901, 'm3', 0, 250600),
        ])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('  resume: 1 turns, 250600 tokens, gaps 3897-3897 s', out)
        self.assertIn('compactions: 0 (0 precomputed)', out)

    def test_a_line_separator_inside_a_json_string_is_no_record_boundary(self):
        # json.dumps escapes U+2028 by default; a CLI writing UTF-8 does not, so write it raw.
        entries = [message(0, 'brief'), reply(1, 'm1', 0, 40000, 'Bash', 'echo \u2028\x85'), result(400),
                   reply(401, 'm2', 0, 40000)]
        path = self.transcript('agent-l', [])
        path.write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in entries))
        rc, out = self.run_report()
        self.assertIn('cache-misses: 1 miss turns of 2 in 1 subagent transcripts', out)

    def test_a_unix_shaped_path_reaches_the_reader_as_given(self):
        # Under Git Bash the shim's bash would rewrite it as a Windows path under Git's own root as it
        # starts the native interpreter, unless MSYS2_ARG_CONV_EXCL stops it.
        given = '/no/such/board.json'
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--agy', '--wave', 'wave-x', '--board', given],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn(f'cannot read the board {Path(given)}: ', done.stderr)

    def test_an_isolated_start_keeps_its_isolation_across_scripts_py(self):
        # What -I ignored stays ignored after the forward: a PYTHONHOME naming no installation (every
        # interpreter scripts/py probed would fail to start), and a PYTHONPATH whose sitecustomize
        # would run in the probes and the reader.
        self.transcript('agent-k', [message(0, 'brief'), reply(1, 'm1', 0, 40000)])
        hooks = self.root / 'hooks'
        hooks.mkdir()
        marker = self.root / 'sitecustomize-ran'
        (hooks / 'sitecustomize.py').write_text(f'open({str(marker)!r}, "w").close()\n')
        env = dict(os.environ, PYTHONHOME=str(self.root / 'removed-python'), PYTHONPATH=str(hooks))
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--projects', str(self.root), '--since', '2000-01-01'],
                              capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('cache-misses: 0 miss turns of 1 in 1 subagent transcripts', done.stdout)
        self.assertFalse(marker.exists())

    def test_a_bad_date_is_a_usage_error(self):
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--since', 'yesterday'],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)


def agy_init(conversation='c1'):
    return {'event': 'init', 'conversation_id': conversation, 'init': {'model': 'gemini-4-neon-high'}}


def agy_step(index, read, uncached, output=0, thinking=0, kind='agent_response', conversation='c1'):
    usage = {'input_tokens': uncached, 'output_tokens': output, 'thinking_tokens': thinking,
             'cache_read_tokens': read, 'total_tokens': uncached + output}
    return {'event': 'step_update', 'step_update': {'conversation_id': conversation, 'step_index': index,
                                                   'state': 'DONE', 'step_type': kind, 'duration_seconds': 1.0,
                                                   'usage': usage}}


def agy_tool(index, name='run_command', command='ls', seconds=1.0, conversation='c1'):
    return {'event': 'step_update', 'step_update': {
        'conversation_id': conversation, 'step_index': index, 'state': 'DONE', 'step_type': 'tool',
        'tool_name': name, 'duration_seconds': seconds,
        'tool_info': {'name': name, 'parameters': {'CommandLine': command}, 'output': 'ok'}}}


def agy_active(index, conversation='c1'):
    return {'event': 'step_update', 'step_update': {'conversation_id': conversation, 'step_index': index,
                                                   'state': 'ACTIVE', 'step_type': 'agent_response'}}


FAKE_SSH = """#!/bin/sh
# ssh -o K=V... HOST CMD: the command line runs here, as ssh's remote shell would run it, under the
# fixture home that stands for HOST's: the far box of fleet-worker.sh's `stream`, reached through its
# own run_on. Each HOST asked is logged.
case $1 in -E*) shift ;; esac
while [ "$1" = -o ]; do shift 2; done
host=$1; shift
echo "$host" >> "$FAKE_HOMES/../ssh.log"
# slow: never answers, and a descendant in a session of its own keeps the pipes open after the kill.
if [ "$host" = slow ]; then
  perl -MPOSIX -e 'POSIX::setsid(); sleep 60' & echo $! > "$FAKE_HOMES/../escaped.pid"
  echo $$ > "$FAKE_HOMES/../slow.pid"
  exec sleep 60
fi
[ -d "$FAKE_HOMES/$host" ] || { echo "ssh: connect to host $host port 22: Operation timed out" >&2; exit 255; }
HOME="$FAKE_HOMES/$host" exec sh -c "$*"
"""


# A worker's stream is read through this checkout's fleet-worker.sh, whose Python imports fcntl, so
# under native Windows (the Git Bash leg) every such case is a boundary, not a run; FakeFleetWorker's
# cases run the reader's side of that call there (ludics#1550).
NO_FLEET_WORKER = ('fleet-worker.sh runs on POSIX only (its package imports fcntl, lib/ludics/README.md); '
                   'FakeFleetWorker runs the reader here')


class AgyCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # This box's state and a far box's, each under its fixture home, as ISSUE_WAVE_STATE names them.
        self.state = self.root / 'homes' / 'here' / '.local' / 'state' / 'issue-wave'
        self.far = self.root / 'homes' / 'far' / '.local' / 'state' / 'issue-wave'
        self.rows = []
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'ssh').write_text(FAKE_SSH)
        (bin_dir / 'ssh').chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        FAKE_HOMES=str(self.root / 'homes'), HOME=str(self.root / 'homes' / 'here'),
                        ISSUE_WAVE_STATE='$HOME/.local/state/issue-wave', FLEET_LOCAL_BOX='here', FLEET_BOXES='here far gone slow')

    def write(self, path, entries):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(e) + '\n' for e in entries))
        return path

    def worker(self, task, name, host, entries, state=None, kind='gemini', transport='cli', box=None):
        if os.name == 'nt':
            self.skipTest(NO_FLEET_WORKER)
        record = (state or self.state) / 'workers' / name
        self.write(record / 'stream.jsonl', entries)
        (record / 'meta').write_text(f'kind={kind}\ncwd=/x\nbox={box or host}\n')
        self.board_row(task, name, host, kind, transport)
        return record

    def board_row(self, task, name, host, kind='gemini', transport='cli'):
        """A row alone, for a case refused before any stream is read: it runs on every platform."""
        self.rows.append({'task': task, 'fields': {'kind': kind, 'transport': transport, 'worker': name,
                                                   'agent_host': host}})

    def run_report(self, *extra, wave='wave-x', board_wave=None):
        board = self.root / 'board.json'
        board.write_text(json.dumps({'board': 1, 'wave': board_wave or wave, 'tasks': self.rows}))
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--agy', '--wave', wave, '--board', str(board),
                               *extra], capture_output=True, text=True, env=self.env)
        return done.returncode, done.stdout + done.stderr

    def test_a_resume_that_reads_the_context_is_no_miss_and_a_block_that_does_not_is(self):
        self.worker('t1', 'w-1', 'here', [
            agy_init(), agy_active(1), agy_step(1, 0, 30000, output=500, thinking=200),
            agy_tool(2, command='~/.claude/skills/issue-wave/scripts/bg-run.sh wait /x/run-1', seconds=40),
            agy_step(3, 1000, 30500, output=100),       # read under half of 30500: a miss after a block
            agy_tool(4, name='read_file', seconds=2),
            agy_step(5, 31000, 1000),
            agy_init(), agy_step(7, 32000, 3000),      # the resumed process reads the whole context
        ])
        rc, out = self.run_report('--list')
        self.assertEqual(rc, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], 'agy-cache: 1 miss steps of 4 in 1 agy streams (1 worker, 0 plan, 0 review); '
                                   '0 after a resume')
        self.assertEqual(lines[1], 'cost: reads 64000, uncached 64500, output 600 (thinking 200) tokens; '
                                   'reads 50% of input; agy reports no cache-write field')
        self.assertIn('  bg-run wait: 1 steps, 30500 uncached tokens, blocks 40-40 s', out)
        self.assertIn('  t1 w-1: 4 steps, 2 processes, read 50%, uncached 64500, output 600, peak context 35000, '
                      '1 misses, 0 compactions', out)
        self.assertIn('t1 w-1 step=3 prev=30000 read=1000 uncached=30500 bg-run wait', out)

    def test_a_resume_that_misses_is_put_down_to_the_resume(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 40000), agy_tool(2, seconds=5000),
                                          agy_step(3, 40000, 500), agy_init(), agy_step(5, 0, 41000)])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('1 after a resume', out.splitlines()[0])
        self.assertIn('  resume: 1 steps, 41000 uncached tokens\n', out)

    def test_the_step_after_a_checkpoint_is_no_miss(self):
        self.worker('t1', 'w-1', 'here', [
            agy_init(), agy_step(1, 0, 20000), agy_step(2, 20000, 490000),
            agy_step(3, 510000, 12000, output=6600, kind='checkpoint'), agy_step(4, 6600, 18000),
        ])
        rc, out = self.run_report()
        self.assertEqual(out.splitlines()[0][:22], 'agy-cache: 0 miss step')
        self.assertIn('compactions: 1 checkpoints, 522000 tokens before, 24600 after', out)

    def test_replaced_records_plans_and_reviews_are_read_and_other_clis_are_not(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)])
        self.write(self.state / 'replaced' / 'w-1-20261203T120000Z-4242' / 'stream.jsonl',
                   [agy_init('c0'), agy_step(1, 0, 22000, conversation='c0')])
        self.write(self.state / 'replaced' / 'w-10-20261203T120000Z-4242' / 'stream.jsonl',
                   [agy_init('c9'), agy_step(1, 0, 22000, conversation='c9')])   # another worker's
        plan = self.root / 'plans' / 'wave-x-2'
        self.write(plan / 'plan.jsonl', [agy_init('p'), agy_step(1, 0, 9000, conversation='p')])
        self.write(plan / 'critique.jsonl', [{'type': 'thread.started', 'thread_id': 't'}])   # codex's
        self.rows.append({'task': 't2', 'fields': {'kind': 'codex', 'transport': 'cli', 'worker': 'w-2',
                                                   'agent_host': 'here', 'plan_dir': str(plan)}})
        self.write(self.state / 'wave-x' / 'reviews' / '7-r1-abc.run.json',
                   [agy_init('r'), agy_step(1, 0, 8000, conversation='r')])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('in 4 agy streams (2 worker, 1 plan, 1 review)', out)
        self.assertIn('  t1 w-1 (w-1-20261203T120000Z-4242): 1 steps', out)
        self.assertIn('  t2 plan plan.jsonl: 1 steps', out)
        self.assertIn('  review 7-r1-abc.run.json: 1 steps', out)
        self.assertNotIn('w-10', out)

    def test_a_worker_on_another_box_is_read_over_ssh_and_an_unreachable_one_is_unread(self):
        far = self.far
        self.worker('t1', 'w-1', 'far', [agy_init(), agy_step(1, 0, 25000), agy_init(), agy_step(3, 25000, 100)],
                    state=far)
        self.write(far / 'replaced' / 'w-1-20261203T120000Z-4242' / 'stream.jsonl',
                   [agy_init('c0'), agy_step(1, 0, 22000, conversation='c0')])
        self.rows.append({'task': 't3', 'fields': {'kind': 'gemini', 'transport': 'cli', 'worker': 'w-3',
                                                   'agent_host': 'gone'}})
        self.rows.append({'task': 't4', 'fields': {'kind': 'gemini', 'transport': 'cli', 'worker': 'w-4',
                                                   'agent_host': 'far'}})
        self.rows.append({'task': 't5', 'fields': {'kind': 'gemini', 'transport': 'subagent'}})  # native: no stream
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('in 2 agy streams (2 worker, 0 plan, 0 review)', out)
        self.assertIn('  t1 w-1: 2 steps, 2 processes, read 50%', out)
        self.assertIn('  t1 w-1 (w-1-20261203T120000Z-4242): 1 steps', out)
        self.assertIn('unread: t3 w-3: stream gone: STREAM UNREACHABLE gone', out)
        self.assertIn('unread: t4 w-4: no stream on far', out)
        self.assertNotIn('t5', out)

    def test_a_host_that_does_not_answer_in_time_is_unread_and_the_rest_reported(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)])
        self.rows.append({'task': 't2', 'fields': {'kind': 'gemini', 'transport': 'cli', 'worker': 'w-2',
                                                   'agent_host': 'slow'}})
        self.env['CACHE_MISSES_STREAM_TIMEOUT'] = '3'
        self.addCleanup(self.kill_escaped)
        began = time.monotonic()
        rc, out = self.run_report()
        # The escaped holder of the pipes was abandoned, not waited out ...
        self.assertLess(time.monotonic() - began, 30, out)
        self.assertTrue((self.root / 'escaped.pid').exists(), out)
        # ... and the stalled ssh itself, in the read's process group, was killed.
        slow = int((self.root / 'slow.pid').read_text())
        for _ in range(50):
            # Gone, or a zombie: an init that reaps no orphans (some containers) leaves the killed one so.
            state = subprocess.run(['ps', '-o', 'stat=', '-p', str(slow)], capture_output=True,
                                   text=True).stdout.strip()
            if not state or state.startswith('Z'):
                break
            time.sleep(0.1)
        else:
            self.fail(f'the stalled ssh (pid {slow}) outlived the read')
        self.assertEqual(rc, 1, out)
        self.assertIn('  t1 w-1: 1 steps', out)
        self.assertIn('unread: t2 w-2: stream slow: no answer in 3 s', out)

    def kill_escaped(self):
        for name in ('escaped.pid', 'slow.pid'):
            try:
                os.kill(int((self.root / name).read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass

    def test_a_timeout_that_is_not_whole_seconds_refuses_agy_alone(self):
        self.board_row('t1', 'w-1', 'here')
        self.env['CACHE_MISSES_STREAM_TIMEOUT'] = '30s'
        rc, out = self.run_report()
        self.assertEqual(rc, 2, out)
        self.assertIn("CACHE_MISSES_STREAM_TIMEOUT must be a positive whole number of seconds, not '30s'", out)
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--projects', str(self.root / 'none')],
                              capture_output=True, text=True, env=self.env)
        self.assertNotIn('Traceback', done.stderr)
        self.assertNotIn('CACHE_MISSES_STREAM_TIMEOUT', done.stdout + done.stderr)

    def test_a_worker_two_rows_name_is_read_once_under_both_tasks_and_unread(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)])
        self.rows.append({'task': 't2', 'fields': {'kind': 'gemini', 'transport': 'cli', 'worker': 'w-1',
                                                   'agent_host': 'here'}})
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('in 1 agy streams (1 worker, 0 plan, 0 review)', out)
        self.assertIn('  t1,t2 w-1: 1 steps', out)
        self.assertIn('unread: t1,t2 w-1: 2 board rows name this worker on here; its usage is not split between them',
                      out)

    def test_a_record_of_this_name_from_another_box_is_not_read_here(self):
        # The board says far; this box's record of the same name says otherwise: ssh far, which has none.
        self.worker('t1', 'w-1', 'far', [agy_init(), agy_step(1, 0, 25000)], box='here')
        (self.root / 'homes' / 'far').mkdir(parents=True)
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn(f"unread: t1 w-1: stream far: STREAM UNKNOWN far: no state directory {self.far}", out)

    def test_the_box_fleet_local_box_names_is_read_here_never_over_ssh(self):
        # Locality is fleet-worker.sh's (FLEET_LOCAL_BOX), not the record's meta.
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)], box='elsewhere')
        self.worker('t2', 'w-2', 'far', [agy_init(), agy_step(1, 0, 8000)], state=self.far)
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('  t1 w-1: 1 steps', out)
        self.assertIn('  t2 w-2: 1 steps', out)
        self.assertEqual((self.root / 'ssh.log').read_text(), 'far\n')

    def test_state_names_the_state_directory_the_streams_are_read_from(self):
        other = self.root / 'other-state'
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)], state=other)
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn(f'unread: t1 w-1: stream here: STREAM UNKNOWN here: no state directory {self.state}', out)
        rc, out = self.run_report('--state', str(other))
        self.assertEqual(rc, 0, out)
        self.assertIn('  t1 w-1: 1 steps', out)

    def test_a_local_host_is_this_box_whatever_its_record_calls_it(self):
        # prep keeps `local` on the row; launch writes the box's fleet name into the meta.
        self.worker('t1', 'w-1', 'local', [agy_init(), agy_step(1, 0, 25000)], box='mac-studio')
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('  t1 w-1: 1 steps', out)

    def test_an_archive_of_a_longer_worker_name_is_not_this_workers(self):
        for state, host in ((self.state, 'here'), (self.far, 'far')):
            name = f'w-{host}'
            self.worker(f't-{host}', name, host, [agy_init(), agy_step(1, 0, 25000)], state=state)
            self.write(state / 'replaced' / f'{name}-followup-20261203T120000Z-7' / 'stream.jsonl',
                       [agy_init('x'), agy_step(1, 0, 22000, conversation='x')])
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('in 2 agy streams (2 worker, 0 plan, 0 review)', out)
        self.assertNotIn('followup', out)

    def test_a_stream_that_cannot_be_read_is_unread_and_the_rest_still_reported(self):
        record = self.worker('t1', 'w-1', 'far', [agy_init(), agy_step(1, 0, 25000)], state=self.far)
        self.write(self.far / 'replaced' / 'w-1-20261203T120000Z-4242' / 'stream.jsonl',
                   [agy_init('c0'), agy_step(1, 0, 22000, conversation='c0')])
        (record / 'stream.jsonl').chmod(0)
        plan = self.root / 'plans' / 'wave-x-2'
        self.write(plan / 'plan.jsonl', [agy_init('p'), agy_step(1, 0, 9000, conversation='p')]).chmod(0)
        self.rows.append({'task': 't2', 'fields': {'kind': 'codex', 'plan_dir': str(plan)}})
        self.worker('t3', 'w-3', 'here', [agy_init(), agy_step(1, 0, 8000)])
        if os.access(record / 'stream.jsonl', os.R_OK):
            self.skipTest('a mode-0 file is still readable here (running as root)')
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('  t1 w-1 (w-1-20261203T120000Z-4242): 1 steps', out)
        self.assertIn('  t3 w-3: 1 steps', out)
        self.assertIn('unread: t1 w-1: workers/w-1/stream.jsonl on far: read exit 1', out)
        self.assertRegex(out, r'unread: t2 plan plan\.jsonl: cannot read \S+plan\.jsonl: Permission denied')

    def test_a_missing_current_stream_is_unread_whatever_archives_it_has(self):
        for state, host in ((self.state, 'here'), (self.far, 'far')):
            name = f'w-{host}'
            record = self.worker(f't-{host}', name, host, [], state=state)
            (record / 'stream.jsonl').unlink()
            self.write(state / 'replaced' / f'{name}-20261203T120000Z-7' / 'stream.jsonl',
                       [agy_init('x'), agy_step(1, 0, 22000, conversation='x')])
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('  t-here w-here (w-here-20261203T120000Z-7): 1 steps', out)
        self.assertIn('  t-far w-far (w-far-20261203T120000Z-7): 1 steps', out)
        self.assertIn('unread: t-here w-here: no stream on here', out)
        self.assertIn('unread: t-far w-far: no stream on far', out)

    def test_reviews_are_read_beside_the_wave_file_named(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)])
        elsewhere = self.root / 'waves' / 'mine'
        self.write(elsewhere / 'reviews' / '7-r1-abc.run.json', [agy_init('r'), agy_step(1, 0, 8000, conversation='r')])
        (elsewhere / 'wave.json').write_text(json.dumps({'wave': 'wave-x'}))
        rc, out = self.run_report('--wave-dir', str(elsewhere))
        self.assertEqual(rc, 0, out)
        self.assertIn('  review 7-r1-abc.run.json: 1 steps', out)
        (elsewhere / 'wave.json').write_text(json.dumps({'wave': 'wave-y'}))
        rc, out = self.run_report('--wave-dir', str(elsewhere))
        self.assertEqual(rc, 1, out)
        self.assertIn('is not the wave file of wave-x', out)

    def test_a_gemini_row_with_no_worker_or_host_is_unread(self):
        self.worker('t1', 'w-1', 'here', [agy_init(), agy_step(1, 0, 25000)])
        self.rows.append({'task': 't2', 'fields': {'kind': 'gemini', 'transport': 'cli', 'agent_host': 'here'}})
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertIn('unread: t2: no worker or agent_host on its row', out)

    def test_a_board_of_another_wave_is_refused(self):
        self.board_row('t1', 'w-1', 'here')
        rc, out = self.run_report(board_wave='wave-y')
        self.assertEqual(rc, 1, out)
        self.assertIn('is not the board of wave-x', out)
        self.assertNotIn('agy-cache:', out)

    def test_a_line_separator_inside_a_json_string_is_no_record_boundary(self):
        record = self.worker('t1', 'w-1', 'here', [])
        step = agy_step(2, 0, 30000)
        step['step_update']['text_delta'] = 'a\u2028b\x85c'
        entries = [agy_init(), agy_step(1, 0, 25000), step]
        (record / 'stream.jsonl').write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in entries))
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertIn('agy-cache: 1 miss steps of 2 in 1 agy streams', out)

    def test_agy_needs_a_wave(self):
        done = subprocess.run([sys.executable, '-I', str(SCRIPT), '--agy'], capture_output=True, text=True,
                              env=self.env)
        self.assertEqual(done.returncode, 2, done.stderr)
        rc, out = self.run_report(wave='../x')
        self.assertEqual(rc, 2, out)


FAKE_FLEET_WORKER = """#!/bin/sh
# fleet-worker.sh's `stream <host> --archives -- <name>...`, faked: each call is logged, one
# bracketed word per argument, and a host named slow... never answers, its tree (on POSIX a
# background subshell that keeps writing to the output, then the script itself as a sleep) noted
# by pid under the host's name; the writer stops once $FAKE_FLEET/live is gone. Any other host's
# answer is $FAKE_FLEET/<host>.out, verbatim. Under Git Bash the fake starts no background writer:
# taskkill /T does not reliably reach one, and one it misses holds the pipes past run_tool's bound
# (306 s in dispatch 47720428753), a limit this case does not cover (ludics#1550's hand-back
# proposes its follow-up).
printf '[%s]' "$@" >> "$FAKE_FLEET/calls.log"
echo >> "$FAKE_FLEET/calls.log"
case "$2" in
slow*)
  case "$(uname -s)" in
  MINGW* | MSYS*) ;;
  *)
    (while [ -e "$FAKE_FLEET/live" ]; do echo x; sleep 0.2; done) &
    echo $! > "$FAKE_FLEET/$2.child.pid"
    ;;
  esac
  echo $$ > "$FAKE_FLEET/$2.pid"
  exec sleep 60
  ;;
esac
cat "$FAKE_FLEET/$2.out"
"""


class FakeFleetWorker(unittest.TestCase):
    """The --agy reader against a copy of this checkout whose fleet-worker.sh is a fake: what reaches
    the reader on every platform, and under native Windows the only way it reaches it, since the
    real one runs on POSIX only. There the call goes through proc.run_tool's Windows branches: the
    `#!` script handed to the bash on PATH, and past the bound the tree killed by `taskkill /T`."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.checkout = Path(cls.tmp.name) / 'checkout'
        real = SCRIPT.resolve().parents[2]
        shutil.copytree(real / 'lib' / 'ludics', cls.checkout / 'lib' / 'ludics',
                        ignore=shutil.ignore_patterns('tests', '__pycache__'))
        (cls.checkout / 'scripts').mkdir()
        shutil.copy2(real / 'scripts' / 'py', cls.checkout / 'scripts' / 'py')
        scripts = cls.checkout / 'issue-wave' / 'scripts'
        scripts.mkdir(parents=True)
        shutil.copy2(SCRIPT, scripts / SCRIPT.name)
        with open(scripts / 'fleet-worker.sh', 'w', newline='\n') as fake:  # LF under Windows too
            fake.write(FAKE_FLEET_WORKER)
        (scripts / 'fleet-worker.sh').chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # A writer the kill did not reach stops when this goes (before the directory: cleanups run
        # last-in first-out), never by a signal to a pid that may since name another process.
        (self.root / 'live').write_text('')
        self.addCleanup((self.root / 'live').unlink, True)
        self.env = dict(os.environ, FAKE_FLEET=self.root.as_posix(), HOME=str(self.root / 'home'))
        self.rows = []

    def answer(self, host, name, entries, archive=None):
        record = {'worker': name, 'archive': archive, 'path': f'workers/{name}/stream.jsonl', 'read': True,
                  'text': ''.join(json.dumps(e) + '\n' for e in entries)}
        with open(self.root / f'{host}.out', 'a', encoding='utf-8', newline='\n') as out:
            out.write(json.dumps(record, ensure_ascii=True) + '\n')

    def row(self, task, name, host):
        self.rows.append({'task': task, 'fields': {'kind': 'gemini', 'transport': 'cli', 'worker': name,
                                                   'agent_host': host}})

    def run_report(self):
        board = self.root / 'board.json'
        board.write_text(json.dumps({'board': 1, 'wave': 'wave-x', 'tasks': self.rows}))
        script = self.checkout / 'issue-wave' / 'scripts' / SCRIPT.name
        done = subprocess.run([sys.executable, '-I', str(script), '--agy', '--wave', 'wave-x', '--board', str(board),
                               '--wave-dir', str(self.wave_dir())], capture_output=True, text=True, env=self.env)
        return done.returncode, done.stdout + done.stderr

    def wave_dir(self):
        wave_dir = self.root / 'wave'
        wave_dir.mkdir(exist_ok=True)
        (wave_dir / 'wave.json').write_text(json.dumps({'wave': 'wave-x'}))
        return wave_dir

    def gone(self, pid):
        """Whether the process the fake noted is gone: a zombie counts (an init that reaps no orphans
        leaves the killed one so), and under Windows the pid is MSYS's, read by Git Bash's kill."""
        if os.name == 'nt':
            return subprocess.run([shutil.which('bash'), '-c', 'kill -0 "$1" 2>/dev/null', '_', str(pid)]).returncode != 0
        state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
        return not state or state.startswith('Z')

    def test_a_local_workers_streams_are_read_from_its_fleet_worker_answer(self):
        self.row('t1', 'w-1', 'here')
        self.answer('here', 'w-1', [agy_init(), agy_step(1, 0, 30000), agy_tool(2, seconds=40),
                                    agy_step(3, 1000, 30500)])
        self.answer('here', 'w-1', [agy_init('c0'), agy_step(1, 0, 22000, conversation='c0')],
                    archive='w-1-20261203T120000Z-4242')
        rc, out = self.run_report()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.splitlines()[0], 'agy-cache: 1 miss steps of 3 in 2 agy streams (2 worker, 0 plan, '
                                              '0 review); 0 after a resume')
        self.assertIn('  bash: 1 steps, 30500 uncached tokens, blocks 40-40 s', out)
        self.assertIn('  t1 w-1 (w-1-20261203T120000Z-4242): 1 steps', out)
        self.assertEqual((self.root / 'calls.log').read_text(), '[stream][here][--archives][--][w-1]\n')
        # Under Windows the shim imports the package's quoting: it writes no bytecode into the checkout.
        self.assertEqual(list(self.checkout.rglob('__pycache__')), [])

    def test_a_fleet_worker_that_cannot_start_leaves_its_workers_unread_and_the_rest_reported(self):
        # No `#!` line: neither POSIX nor Windows can start the file, and the launch raises.
        fake = self.checkout / 'issue-wave' / 'scripts' / 'fleet-worker.sh'
        self.addCleanup(fake.write_bytes, fake.read_bytes())
        fake.write_bytes(b'\x7fnot a program\n')
        self.row('t1', 'w-1', 'here')
        plan = self.root / 'plans' / 'wave-x-1'
        plan.mkdir(parents=True)
        (plan / 'plan.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in [agy_init('p'), agy_step(1, 0, 9000)]))
        self.rows.append({'task': 't2', 'fields': {'kind': 'codex', 'plan_dir': str(plan)}})
        rc, out = self.run_report()
        self.assertEqual(rc, 1, out)
        self.assertNotIn('Traceback', out)
        self.assertIn('  t2 plan plan.jsonl: 1 steps', out)
        self.assertIn('unread: t1 w-1: stream here: cannot start fleet-worker.sh: ', out)

    def test_hosts_that_never_answer_are_killed_with_their_trees_and_the_rest_reported(self):
        # Two timeouts in one reader, each fake leaving a writer behind; the host that answers is
        # read after both, as hosts go in name order.
        for task, name, host in (('t1', 'w-1', 'slow'), ('t2', 'w-2', 'slow2'), ('t3', 'w-3', 'there')):
            self.row(task, name, host)
        self.answer('there', 'w-3', [agy_init(), agy_step(1, 0, 25000)])
        self.env['CACHE_MISSES_STREAM_TIMEOUT'] = '3'
        began = time.monotonic()
        rc, out = self.run_report()
        self.assertLess(time.monotonic() - began, 30, out)
        self.assertEqual(rc, 1, out)
        self.assertIn('  t3 w-3: 1 steps', out)
        self.assertIn('unread: t1 w-1: stream slow: no answer in 3 s', out)
        self.assertIn('unread: t2 w-2: stream slow2: no answer in 3 s', out)
        self.assertEqual((self.root / 'calls.log').read_text().splitlines(),
                         [f'[stream][{h}][--archives][--][{w}]' for h, w in (('slow', 'w-1'), ('slow2', 'w-2'),
                                                                            ('there', 'w-3'))])
        # Each fake is gone (under Windows by taskkill /T), and on POSIX its background writer, in
        # its process group, too.
        names = ['slow.pid', 'slow2.pid']
        if os.name != 'nt':
            names += ['slow.child.pid', 'slow2.child.pid']
        for name in names:
            pid = int((self.root / name).read_text())
            for _ in range(50):
                if self.gone(pid):
                    break
                time.sleep(0.1)
            else:
                self.fail(f'{name} (pid {pid}) outlived the bound')


if __name__ == '__main__':
    unittest.main()
