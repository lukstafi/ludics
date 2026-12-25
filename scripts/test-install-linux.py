#!/usr/bin/env python3
"""Isolated bootstrap safety checks; never installs packages or contacts the fleet."""
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('install-linux.sh').resolve()
SETUP_JQ = SCRIPT.parents[1] / '.github/actions/setup-jq/action.yml'

# A git hook or `git rebase --exec` exports git's repository-local variables (GIT_DIR,
# GIT_INDEX_FILE ...), and the fixtures' scratch-repository git would then write into the caller's
# repository and index (#1437). Cleared as `git rev-parse --local-env-vars` lists them.
for _name in subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True,
                            capture_output=True, text=True).stdout.split():
    os.environ.pop(_name, None)
# The user's Git configuration stays out too (#502): the system files, the global one, and the ignore
# and attributes files Git reads under XDG_CONFIG_HOME whatever GIT_CONFIG_GLOBAL names.
os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                  XDG_CONFIG_HOME=os.devnull)


class CallRecorder:
    """The calls a test records, in order: every sudo call and every call of a `fake`, each with its
    whole argv, and the events a hand-written fake chooses to `record`.

    SHELL runs before every run_shell body, so no body reaches a real sudo. as_root always goes
    through the fake sudo: the installer's own runs the command itself at UID 0. A call is logged
    as its word count and then its words, NUL-terminated, so an argument that is empty or holds a
    space or a newline stays one argument.
    """
    # POSIX sh: the fake venv python below is a /bin/sh script that records through it too.
    RECORD = 'record() { printf "%s\\0" "$#" "$@" >> "$CALLS"; }; '

    @staticmethod
    def fake(name, body=':'):
        """Shell that makes `name` a function recording its argv, then running `body`."""
        return '%s() { record %s "$@"; %s; }; ' % (name, name, body)

    # `sudo cmp` answers $CMP_RC, by default 1: the installed file differs.
    SHELL = ('export CALLS=$PWD/calls; ' + RECORD +
             'sudo() { record sudo "$@"; [ "$1" != cmp ] || return "${CMP_RC:-1}"; }; as_root() { sudo "$@"; }; ')

    def __init__(self, root):
        self.log = root / 'calls'

    def argvs(self):
        # Bytes, not read_text, which turns a CR into a newline.
        words = iter(self.log.read_bytes().decode().split('\0')[:-1] if self.log.exists() else ())
        return [[next(words) for _ in range(int(count))] for count in words]

    def of(self, *words):
        """The calls whose argv starts with `words`."""
        return [argv for argv in self.argvs() if argv[:len(words)] == list(words)]

    def commands(self):
        return [argv[0] for argv in self.argvs()]

    def clear(self):
        self.log.unlink()


class BootstrapSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = CallRecorder(self.root)

    # The installer's `set -e` ignores a `!` command, so a `! fn` before a body's last command
    # asserts nothing. `refused fn args` does, anywhere in a body, and `admitted fn args` is its
    # pair. Both call fn as a condition, as the installer calls its predicates, so errexit is off
    # inside it. A refusal is status 1 exactly: a misspelt fn (127) refuses nothing.
    PREDICATES = ('admitted() { if "$@"; then :; else echo "not admitted: $*" >&2; return 1; fi; }; '
                  'refused() { local rc=0; "$@" || rc=$?; [ "$rc" = 1 ] || { echo "not refused (status $rc): $*" >&2; return 1; }; }; ')

    # Boundary: a fail-closed allowlist over the body's text. A `!` is taken only in `!=`, `$!` and
    # `#!`, none of which can negate a command; any other is refused, the last command, a condition,
    # `${!name}` and quoted text included. Not read: a `!` the text does not show (built at run time),
    # the other places errexit is off (left of && or ||, a condition) and the files a body runs.
    NEGATION = re.compile(r'(?<![$#])!(?!=)')

    def run_shell(self, body, success=True):
        if self.NEGATION.search(body):
            raise ValueError('a `!` command asserts nothing under errexit; use `refused fn args`: ' + body)
        result = subprocess.run(
            ['bash', '-c', 'source "$1"; cd "$2"; ' + CallRecorder.SHELL + self.PREDICATES + body,
             'test', str(SCRIPT), str(self.root)],
            text=True, capture_output=True, stdin=subprocess.DEVNULL)
        if success is False:  # a refusal, not a misspelt command
            self.assertNotEqual(result.returncode, 127, result.stdout + result.stderr)
        if success is not None:
            self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def test_import_has_no_install_side_effects(self):
        self.run_shell(':')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_run_shell_refuses_a_negated_command(self):
        for body in ('! false; :', ':; ! false; :', ':;! false', ':\n! false', '(! false)', 'x=$(! false)',
                     ': && ! false', 'if ! false; then :; fi', '!(false)', '!>/dev/null true; :', '!</dev/null true; :',
                     "eval '! true; :'", 'eval "! true; :"', '`! true`; :', '!\\\n true; :'):
            with self.assertRaisesRegex(ValueError, 'use `refused fn args`', msg=body):
                self.run_shell(body)
        self.run_shell('[ a != b ]; : & wait $!; printf "#!/bin/sh\\n"')

    def test_admitted_and_refused_assert_mid_body(self):
        self.run_shell('admitted true; refused false; :')
        for body in ('admitted false; :', 'refused true; :', 'refused no_such_function; :'):
            self.run_shell(body, False)
        with self.assertRaises(AssertionError):
            self.run_shell('no_such_function', False)

    def test_recorder_keeps_every_argument_apart_and_as_root_off_the_box(self):
        self.run_shell('as_root touch "$PWD/made"; sudo install "a b" "" $\'c\\r\\nd\'; ' + CallRecorder.fake('curl') + 'curl')
        self.assertEqual(self.calls.argvs(), [['sudo', 'touch', str(self.root / 'made')],
                                              ['sudo', 'install', 'a b', '', 'c\r\nd'], ['curl']])
        self.assertFalse((self.root / 'made').exists())
        # The installer's as_root reads EUID, which no body can set: only the fake's text shows
        # here that a run as root records too.
        self.assertNotIn('EUID', self.run_shell('declare -f as_root').stdout)

    def test_skill_link_rerun(self):
        self.run_shell('mkdir src; link_skill "$PWD/src" "$PWD/link"; link_skill "$PWD/src" "$PWD/link"')
        self.assertTrue((self.root / 'link').is_symlink())
        self.assertEqual(list((self.root / 'src').iterdir()), [])

    def test_skill_link_through_compat_symlink_accepted(self):
        self.run_shell('mkdir -p new/skill; ln -s new old; ln -s "$PWD/old/skill" link; link_skill "$PWD/new/skill" "$PWD/link"')
        self.assertEqual(os.readlink(self.root / 'link'), str(self.root / 'old/skill'))

    def test_skill_link_to_other_directory_refused(self):
        self.run_shell('mkdir -p new/skill other; ln -s "$PWD/other" link; link_skill "$PWD/new/skill" "$PWD/link"', False)
        self.assertEqual(os.readlink(self.root / 'link'), str(self.root / 'other'))

    def test_real_skill_directory_preserved(self):
        self.run_shell('mkdir src link; echo KEEP > link/local; link_skill "$PWD/src" "$PWD/link"', False)
        self.assertEqual((self.root / 'link/local').read_text(), 'KEEP\n')

    def test_wrong_symlink_preserved(self):
        self.run_shell('ln -s missing link; link_skill "$PWD/src" "$PWD/link"', False)
        self.assertEqual(os.readlink(self.root / 'link'), 'missing')

    def test_new_startup_and_idempotence(self):
        self.run_shell("source_at_start rc 'export FLEET_LOCAL_BOX=native'; source_at_start rc 'export FLEET_LOCAL_BOX=native'")
        self.assertEqual((self.root / 'rc').read_text(), 'export FLEET_LOCAL_BOX=native\n')
        self.assertEqual(list(self.root.glob('*.fleet-backup.*')), [])

    def test_startup_precedes_early_return_and_backs_up(self):
        (self.root / 'rc').write_text('return\n')
        (self.root / 'rc').chmod(0o640)
        self.run_shell("source_at_start rc 'export FLEET_LOCAL_BOX=native'; source_at_start rc 'export FLEET_LOCAL_BOX=native'; source rc; test \"$FLEET_LOCAL_BOX\" = native")
        backups = list(self.root.glob('rc.fleet-backup.*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), 'return\n')
        self.assertEqual((self.root / 'rc').stat().st_mode & 0o777, 0o640)

    def test_startup_symlink_preserved(self):
        self.run_shell("echo KEEP > real; ln -s real rc; source_at_start rc 'source env'", False)
        self.assertEqual((self.root / 'real').read_text(), 'KEEP\n')

    def test_append_line_ends_the_file_once(self):
        (self.root / 'env.sh').write_text('export A=1')
        self.run_shell("append_line env.sh '. token'; append_line env.sh '. token'")
        self.assertEqual((self.root / 'env.sh').read_text(), 'export A=1\n. token\n')

    def test_append_line_moves_an_earlier_copy_last(self):
        (self.root / 'env.sh').write_text('. token\nexport GH_TOKEN=stale\n')
        (self.root / 'env.sh').chmod(0o640)
        self.run_shell("append_line env.sh '. token'")
        self.assertEqual((self.root / 'env.sh').read_text(), 'export GH_TOKEN=stale\n. token\n')
        self.assertEqual((self.root / 'env.sh').stat().st_mode & 0o777, 0o640)

    def test_drop_line_removes_only_that_line_and_keeps_the_mode(self):
        (self.root / 'env.sh').write_text('export A=1\n. token\nexport B=2\n. token\n')
        (self.root / 'env.sh').chmod(0o640)
        self.run_shell("drop_line env.sh '. token'; drop_line env.sh '. token'; drop_line absent '. token'")
        self.assertEqual((self.root / 'env.sh').read_text(), 'export A=1\nexport B=2\n')
        self.assertEqual((self.root / 'env.sh').stat().st_mode & 0o777, 0o640)
        self.assertFalse((self.root / 'absent').exists())

    def test_drop_line_never_follows_a_symlink_and_refuses_an_unreadable_file(self):
        self.run_shell("printf '. token\\n' > real; ln -s real link; drop_line link '. token'")
        self.assertEqual((self.root / 'real').read_text(), '. token\n')
        (self.root / 'env.sh').write_text('. token\n')
        (self.root / 'env.sh').chmod(0o200)
        self.run_shell("drop_line env.sh '. token'", False)
        (self.root / 'env.sh').chmod(0o600)
        self.assertEqual((self.root / 'env.sh').read_text(), '. token\n')

    def test_store_gh_token_feeds_the_file_token_on_stdin_with_no_token_variable(self):
        # ludics-lite#567: gh refuses to log in while GH_TOKEN or GITHUB_TOKEN is set, and the
        # token must never be an argument; the fake gh records what it was given.
        (self.root / 'bin').mkdir()
        (self.root / 'bin/gh').write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" > "$REC.args"\n'
            'printf "%s|%s\\n" "${GH_TOKEN+set}" "${GITHUB_TOKEN+set}" > "$REC.env"\ncat > "$REC.stdin"\n')
        (self.root / 'bin/gh').chmod(0o755)
        (self.root / 'tok.sh').write_text('export GH_TOKEN=ghp_fixture\n')
        self.run_shell('export PATH="$PWD/bin:$PATH" REC="$PWD/rec" GH_TOKEN=ghp_session GITHUB_TOKEN=ghp_session; '
                       'store_gh_token "$PWD/tok.sh"')
        self.assertEqual((self.root / 'rec.args').read_text(),
                         'auth login -h github.com --with-token --insecure-storage\n')
        self.assertEqual((self.root / 'rec.env').read_text(), '|\n')
        self.assertEqual((self.root / 'rec.stdin').read_text(), 'ghp_fixture\n')

    def test_startup_line_below_an_early_return_moves_first(self):
        (self.root / 'rc').write_text('return\nsource env\n')
        self.run_shell("source_at_start rc 'source env'")
        self.assertEqual((self.root / 'rc').read_text(), 'source env\nreturn\n')

    def test_append_line_refuses_an_unreadable_file_without_truncating_it(self):
        (self.root / 'env.sh').write_text('export FLEET_LOCAL_BOX=rog\n')
        (self.root / 'env.sh').chmod(0o200)
        self.run_shell("append_line env.sh '. token'", False)
        (self.root / 'env.sh').chmod(0o600)
        self.assertEqual((self.root / 'env.sh').read_text(), 'export FLEET_LOCAL_BOX=rog\n')

    def test_startup_symlink_already_first_is_accepted(self):
        self.run_shell("printf 'source env\\nreturn\\n' > real; ln -s real rc; source_at_start rc 'source env'")
        self.assertEqual((self.root / 'real').read_text(), 'source env\nreturn\n')

    def test_key_pair_matches_needs_two_readable_matching_halves(self):
        self.run_shell("scratch=$PWD; ssh-keygen -q -t ed25519 -N '' -f good; admitted key_pair_matches good good.pub; "
                       "echo junk > bad; echo junk > bad.pub; refused key_pair_matches bad bad.pub; "
                       "ssh-keygen -q -t ed25519 -N '' -f other; refused key_pair_matches good other.pub")

    def test_private_key_mode_ok_refuses_a_key_others_can_read(self):
        self.run_shell("touch k; chmod 600 k; admitted private_key_mode_ok k; chmod 400 k; admitted private_key_mode_ok k; "
                       "chmod 644 k; refused private_key_mode_ok k; chmod 640 k; refused private_key_mode_ok k")

    # A fake `ls` (a shell function, ahead of PATH) prints $LND for -lnd and $LNDE for -lnde, if
    # set, and returns $LND_RC / $LNDE_RC (default 0) apart from what it printed, so a failed listing
    # can still print an admissible line. Its calls are recorded, so every listing shape #933 names
    # is tested on every platform and the record proves the fake answered.
    FAKE_LS = CallRecorder.fake('ls', 'case $1 in '
               '-lnd) [ -z "${LND+x}" ] || printf "%s\\n" "$LND"; return "${LND_RC:-0}" ;; '
               '-lnde) [ -z "${LNDE+x}" ] || printf "%s\\n" "$LNDE"; return "${LNDE_RC:-0}" ;; '
               '*) return 2 ;; esac')

    def fake_mode_ok(self, mode, admitted, acl=None, flags=('-lnd',), rcs=''):
        line = mode + ' 1 501 20 0 Dec  6 10:00 k'
        lnde = '' if acl is None else 'LNDE=' + shlex.quote(line + acl) + '; '
        self.run_shell(rcs + 'LND=' + shlex.quote(line) + '; ' + lnde + self.FAKE_LS
                       + ('admitted private_key_mode_ok k' if admitted else 'refused private_key_mode_ok k'))
        self.assertEqual(self.calls.argvs(), [['ls', flag, '--', 'k'] for flag in flags], mode)
        self.calls.clear()

    def test_private_key_mode_ok_admits_0600_and_0400_with_no_acl_marker(self):
        for mode in ('-rw-------', '-r--------', '-rw-------.', '-r--------.'):
            self.fake_mode_ok(mode, True)
        # xattr-only: BSD's @ passes once ls -lnde adds no ACL entry to the line.
        for mode in ('-rw-------@', '-r--------@'):
            self.fake_mode_ok(mode, True, acl='', flags=('-lnd', '-lnde'))

    def test_private_key_mode_ok_refuses_an_acl_or_a_readable_mode_behind_any_marker(self):
        for mode in ('-rw-r--r--', '-rw-r--r--@', '-rw-r--r--.', '-rw-r--r--+', '-rw-r-----@',
                     '-rw-------+', '-r--------+', '-rw-------*', '-rw-------@+', '-rwx------',
                     '-rw-------@.', 'lrwxrwxrwx', 'drw-------'):
            self.fake_mode_ok(mode, False)
        # A failed listing refuses, with no ACL read, even when it printed an admissible line.
        self.fake_mode_ok('-rw-------', False, rcs='LND_RC=1; ')
        self.run_shell(self.FAKE_LS + 'refused private_key_mode_ok k')
        self.assertEqual(self.calls.argvs(), [['ls', '-lnd', '--', 'k']])
        self.calls.clear()
        # xattr plus ACL: BSD shows @ over +, and -e adds the entry, so the listings differ.
        self.fake_mode_ok('-rw-------@', False, acl='\n 0: group:everyone allow read',
                          flags=('-lnd', '-lnde'))
        # An ACL listing that fails refuses too, even when it repeats the first listing exactly.
        self.fake_mode_ok('-rw-------@', False, acl='', flags=('-lnd', '-lnde'), rcs='LNDE_RC=1; ')
        self.fake_mode_ok('-rw-------@', False, flags=('-lnd', '-lnde'), rcs='LNDE_RC=1; ')

    @unittest.skipUnless(sys.platform == 'darwin', 'BSD ls, xattr and chmod +a')
    def test_private_key_mode_ok_on_real_macos_xattr_and_acl_files(self):
        # BSD's /bin/ls, for the probes and the function alike: a GNU ls ahead on PATH shows no @.
        self.run_shell(
            'ls() { /bin/ls "$@"; }; ' + "touch k; chmod 600 k; xattr -w org.ludics.test 1 k; ls -lnd k | grep -q '^-rw-------@ '; "
            "admitted private_key_mode_ok k; chmod 644 k; refused private_key_mode_ok k; chmod 600 k; "
            "chmod +a 'everyone allow read' k; ls -lnd k | grep -q '^-rw-------@ '; refused private_key_mode_ok k; "
            "chmod -N k; admitted private_key_mode_ok k")

    @unittest.skipUnless(sys.platform == 'darwin', 'BSD ls, xattr and chmod +a')
    def test_private_key_mode_ok_on_a_real_macos_acl_only_file(self):
        # Explicit ACL with no xattr: + must show, so this never repeats the xattr-plus-ACL case.
        # Once a process has executed a file that carries com.apple.provenance, macOS puts that attribute
        # on every file it and its children write or chmod, and neither xattr -c nor -d clears it. A
        # worktree checked out by such a process carries it on scripts/py and on this file. Any other
        # attribute left over fails the case below.
        left = self.run_shell('touch a; chmod 600 a; xattr -c a; xattr a').stdout.split()
        if left == ['com.apple.provenance']:
            self.skipTest('com.apple.provenance stays on every file this process writes, so ls shows @, never +. '
                          'The fake ls is enough here: the function reads only the listing, and + is refused in it. '
                          'The weekly macOS job runs this case, as does python3 on this file from a plain shell')
        self.run_shell('ls() { /bin/ls "$@"; }; ' "ls -lnd a | grep -q '^-rw------- '; chmod +a 'everyone allow read' a; ls -lnd a | grep -q '^-rw-------+ '; "
                       "refused private_key_mode_ok a; chmod -N a; admitted private_key_mode_ok a")

    @unittest.skipUnless(shutil.which('setfacl'), 'POSIX ACL tools')
    def test_private_key_mode_ok_on_a_real_posix_acl_file(self):
        if self.run_shell('touch k; setfacl -m u:0:r k', success=None).returncode:
            self.skipTest('no ACL support on this file system')
        # chmod 600 sets the ACL mask to ---. GNU ls shows +, refused; an ls that shows an SELinux
        # `.` over the + gets the documented admission (the mask leaves the ACL no access).
        self.run_shell('chmod 600 k; m=$(ls -lnd k); case "${m%% *}" in '
                       '-rw-------+) refused private_key_mode_ok k ;; -rw-------.) admitted private_key_mode_ok k ;; *) exit 1 ;; esac; '
                       'setfacl -b k; admitted private_key_mode_ok k')

    def test_private_fingerprint_ignores_the_sibling_public_key(self):
        self.run_shell("scratch=$PWD; ssh-keygen -q -t ed25519 -N pw -f a; ssh-keygen -q -t ed25519 -N '' -f b; "
                       "mv b.pub a.pub; test \"$(private_fingerprint a)\" != \"$(ssh-keygen -l -f a.pub | awk '{print $2}')\"; "
                       "rm b; ssh-keygen -q -t ed25519 -N '' -f c; test \"$(private_fingerprint c)\" = \"$(ssh-keygen -l -f c.pub | awk '{print $2}')\"")

    def test_append_line_never_follows_a_symlink_or_creates(self):
        self.run_shell("echo KEEP > real; ln -s real env.sh; append_line env.sh '. token'")
        self.assertEqual((self.root / 'real').read_text(), 'KEEP\n')
        self.run_shell("append_line missing '. token'", False)
        self.assertFalse((self.root / 'missing').exists())

    def test_wrong_repository_preserved(self):
        self.run_shell('git init -q repo; git -C repo remote add origin https://github.com/other/repo.git; clone_if_missing lukstafi/ludics "$PWD/repo"', False)
        self.assertTrue((self.root / 'repo/.git').is_dir())

    def test_former_repository_name_accepted(self):
        self.run_shell('git init -q repo; git -C repo remote add origin https://github.com/lukstafi/ludics-lite.git; clone_if_missing lukstafi/ludics "$PWD/repo" lukstafi/ludics-lite')
        self.run_shell('git init -q repo2; git -C repo2 remote add origin https://github.com/lukstafi/ludics-lite.git; clone_if_missing lukstafi/ludics "$PWD/repo2"', False)

    def test_dirty_repository_preserved(self):
        self.run_shell('git init -q repo; git -C repo remote add origin https://github.com/lukstafi/ludics.git; echo KEEP > repo/local; clone_if_missing lukstafi/ludics "$PWD/repo"')
        self.assertEqual((self.root / 'repo/local').read_text(), 'KEEP\n')

    def test_download_failure_does_not_execute(self):
        self.run_shell('scratch=$PWD; curl() { return 22; }; installer nonexistent-fleet-test https://example.invalid bash', False)
        self.assertEqual(list(self.root.iterdir()), [])

    def make_console_key(self):
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f',
                        str(self.root / 'console')], check=True, capture_output=True)
        return (self.root / 'console.pub').read_text().strip()

    def test_console_key_rerun(self):
        key = self.make_console_key()
        self.run_shell('key=$(cat console.pub); authorize_console_key "$key" "$PWD/ssh"; authorize_console_key "$key" "$PWD/ssh"')
        authorized = self.root / 'ssh/authorized_keys'
        self.assertEqual(authorized.read_text(), key + '\n')
        self.assertEqual(authorized.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / 'ssh').stat().st_mode & 0o777, 0o700)

    def test_existing_key_restrictions_preserved(self):
        key = self.make_console_key()
        (self.root / 'ssh').mkdir()
        authorized = self.root / 'ssh/authorized_keys'
        original = 'restrict ' + key  # Deliberately no trailing newline.
        authorized.write_text(original)
        self.run_shell('key=$(cat console.pub); authorize_console_key "$key" "$PWD/ssh"')
        self.assertEqual(authorized.read_text(), original)

    def test_console_key_append_preserves_existing_file(self):
        key = self.make_console_key()
        (self.root / 'ssh').mkdir()
        authorized = self.root / 'ssh/authorized_keys'
        authorized.write_text('# existing configuration')
        self.run_shell('key=$(cat console.pub); authorize_console_key "$key" "$PWD/ssh"')
        self.assertEqual(authorized.read_text(), '# existing configuration\n' + key + '\n')

    def test_invalid_console_key_preserves_authorization(self):
        (self.root / 'ssh').mkdir()
        authorized = self.root / 'ssh/authorized_keys'
        authorized.write_text('# KEEP\n')
        self.run_shell('authorize_console_key "ssh-ed25519 invalid" "$PWD/ssh"', False)
        self.assertEqual(authorized.read_text(), '# KEEP\n')
        self.assertEqual(list((self.root / 'ssh').glob('key-check.*')), [])

    def test_authorized_keys_symlink_refused(self):
        self.make_console_key()
        self.run_shell('mkdir ssh; echo KEEP > real; ln -s ../real ssh/authorized_keys; key=$(cat console.pub); authorize_console_key "$key" "$PWD/ssh"', False)
        self.assertEqual((self.root / 'real').read_text(), 'KEEP\n')

    def test_inhibit_rule_names_user_and_action(self):
        rule = self.run_shell('inhibit_rule lukstafi').stdout
        self.assertIn('subject.user == "lukstafi"', rule)
        self.assertIn('action.id == "org.freedesktop.login1.inhibit-block-sleep"', rule)

    def test_inhibit_rule_refuses_injected_user(self):
        self.run_shell('inhibit_rule \'x" || true || "\'', False)

    def test_inhibit_grant_installs_only_on_difference(self):
        stub = 'scratch=$PWD; id() { echo lukstafi; }; '
        files = [str(self.root / 'inhibit.rules'), '/etc/polkit-1/rules.d/50-fleet-inhibit.rules']
        self.run_shell(stub + 'CMP_RC=0 install_inhibit_grant')
        self.assertEqual(self.calls.argvs(), [['sudo', 'cmp', '-s'] + files])
        self.calls.clear()
        self.run_shell(stub + 'CMP_RC=1 install_inhibit_grant')
        self.assertEqual(self.calls.argvs(), [['sudo', 'cmp', '-s'] + files, ['sudo', 'install', '-m', '644'] + files])

    # THE WSL MODE (#1470). Detection reads FLEET_OSRELEASE and FLEET_WSL_INTEROP_GLOB; the
    # Windows driver's nvidia-smi is a fake under WSL_LIB. Every root or package command is a
    # recorded stub, so a refusal is checked to come before any of them.
    WSL_KERNEL = 'printf "6.6.87.2-microsoft-standard-WSL2\\n" > osrelease; export FLEET_OSRELEASE=$PWD/osrelease; '
    NATIVE_KERNEL = 'printf "7.0.0-15-generic\\n" > osrelease; export FLEET_OSRELEASE=$PWD/osrelease; '
    INTEROP = 'mkdir -p binfmt; touch binfmt/WSLInterop-late; export FLEET_WSL_INTEROP_GLOB="$PWD/binfmt/WSLInterop*"; '
    NO_INTEROP = 'export FLEET_WSL_INTEROP_GLOB="$PWD/no-binfmt/WSLInterop*"; '
    RECORD = (CallRecorder.fake('apt-get') + CallRecorder.fake('curl') +
              'dpkg() { [ "$1" = --print-architecture ] && echo amd64 || record dpkg "$@"; }; '
              'uname() { case ${1-} in -m) echo x86_64 ;; *) echo Linux ;; esac; }; ')

    def test_wsl_mode_from_the_interop_registration_or_a_wsl_kernel_with_its_distro_name(self):
        mode = 'unset WSL_DISTRO_NAME; setup_mode'
        self.assertEqual(self.run_shell(self.WSL_KERNEL + self.INTEROP + mode).stdout, 'wsl')
        self.assertEqual(self.run_shell(self.WSL_KERNEL + self.NO_INTEROP + 'WSL_DISTRO_NAME=Ubuntu setup_mode').stdout, 'wsl')
        refused = self.run_shell(self.WSL_KERNEL + self.NO_INTEROP + mode, False)
        self.assertIn("neither WSL's interop registration nor WSL_DISTRO_NAME confirms", refused.stderr)
        # The registration is WSL's init's alone: a custom guest kernel or an unreadable osrelease.
        self.assertEqual(self.run_shell(self.NATIVE_KERNEL + self.INTEROP + mode).stdout, 'wsl')
        self.assertEqual(self.run_shell('export FLEET_OSRELEASE=$PWD/none; ' + self.INTEROP + mode).stdout, 'wsl')
        # A stray WSL_DISTRO_NAME on native Linux is not WSL.
        self.assertEqual(self.run_shell(self.NATIVE_KERNEL + self.NO_INTEROP + 'WSL_DISTRO_NAME=Ubuntu setup_mode').stdout, 'native')
        self.assertEqual(self.run_shell('export FLEET_OSRELEASE=$PWD/none; ' + self.NO_INTEROP + mode).stdout, 'native')

    def test_endpoint_native_refuses_a_wsl_name_and_wsl_requires_one(self):
        self.run_shell('admitted valid_box native rog-nv-linux; admitted valid_box wsl elite-nv-wsl')
        for mode, box in [('native', 'elite-nv-wsl'), ('native', 'rog-wsl-x'), ('wsl', 'elite'),
                          ('wsl', 'elite-nv-win'), ('wsl', 'lukstafi@elite-nv-wsl'), ('wsl', 'x-wsl;-wsl'), ('wsl', '-wsl')]:
            self.run_shell('refused valid_box %s %s' % (mode, shlex.quote(box)))

    def test_wsl_root_command_names_the_distro_and_this_script(self):
        named = self.run_shell('WSL_DISTRO_NAME=Ubuntu wsl_root_command').stdout
        self.assertEqual(named, 'wsl.exe -d Ubuntu -u root -- bash %s --wsl-root' % SCRIPT)
        self.assertIn('wsl.exe -d <distro> -u root', self.run_shell('unset WSL_DISTRO_NAME; wsl_root_command').stdout)

    def test_cuda_toolkit_pick_takes_the_newest_at_or_below_the_ceiling(self):
        names = ('cuda-toolkit-12-8\ncuda-toolkit-13-1\ncuda-toolkit-13-3\ncuda-toolkit-13\n'
                 'cuda-toolkit-13-1-config-common\ncuda-toolkit-config-common\ncuda-toolkit-13-10\n')
        (self.root / 'names').write_text(names)
        self.assertEqual(self.run_shell('admitted cuda_toolkit_pick 13.2 < names').stdout, 'cuda-toolkit-13-1\n')
        self.assertEqual(self.run_shell('admitted cuda_toolkit_pick 13.3 < names').stdout, 'cuda-toolkit-13-3\n')
        self.assertEqual(self.run_shell('admitted cuda_toolkit_pick 13.10 < names').stdout, 'cuda-toolkit-13-10\n')
        self.assertEqual(self.run_shell('admitted cuda_toolkit_pick 14.0 < names').stdout, 'cuda-toolkit-13-10\n')
        for ceiling in ['12.6', '13', '13.2; true', '']:
            self.run_shell('refused cuda_toolkit_pick %s < names' % shlex.quote(ceiling))

    @property
    def FAKE_SMI(self):
        lib = self.root / 'wsl-lib'
        lib.mkdir(exist_ok=True)
        smi = lib / 'nvidia-smi'
        smi.write_text('#!/bin/sh\necho "| NVIDIA-SMI 595.71   Driver Version: 596.71   CUDA Version: ${FAKE_CEILING-13.2}     |"\n')
        smi.chmod(0o755)
        return 'WSL_LIB=$PWD/wsl-lib; '

    # apt-cache's pkgnames lists every name the cache knows ($LOCAL_ONLY too: installed from a
    # local .deb, dropped from every source, pinned out, or from a deb-src index alone); policy
    # gives those no candidate. dpkg-query reports the packages in $INSTALLED installed.
    APT_CACHE = (CallRecorder.fake('apt-cache', 'case $1 in '
                 'pkgnames) printf "%s\\n" cuda-toolkit-12-8 cuda-toolkit-13-1 cuda-toolkit-13-3 cuda-toolkit-13 ${LOCAL_ONLY-} ;; '
                 'policy) shift; for p; do printf "%s:\\n  Installed: (none)\\n" "$p"; case " ${LOCAL_ONLY-} " in '
                 '*" $p "*) printf "  Candidate: (none)\\n" ;; *) printf "  Candidate: 1.0-1\\n" ;; esac; '
                 'printf "  Version table:\\n     1.0-1 500\\n        500 %s  Packages\\n" "$NVIDIA_REPO"; done ;; '
                 'esac') +
                 'dpkg-query() { local p last=${@: -1}; for p in ${INSTALLED-}; do case $last in "$p") printf installed; return ;; '
                 '"cuda-toolkit-*") printf "%s installed\\n" "$p" ;; esac; done; }; scratch=$PWD; ')

    def test_apt_toolkits_are_what_a_configured_source_supplies(self):
        self.assertEqual(self.run_shell(self.APT_CACHE + 'LOCAL_ONLY=cuda-toolkit-13-2 apt_toolkits').stdout,
                         'cuda-toolkit-12-8\ncuda-toolkit-13-1\ncuda-toolkit-13-3\n')
        # Ubuntu's archive counts as NVIDIA's repository does (elite-nv-wsl's 13.1 is Ubuntu's);
        # a foreign-architecture entry with a candidate does not.
        ubuntu = ('apt-cache() { case $1 in pkgnames) printf "%s\\n" cuda-toolkit-13-1 cuda-toolkit-13-2 ;; '
                  'policy) printf "%s\\n" "cuda-toolkit-13-1:" "  Installed: 13.1.1-0ubuntu1" "  Candidate: 13.1.1-0ubuntu1" '
                  '"  Version table:" " *** 13.1.1-0ubuntu1 500" "        500 http://archive.ubuntu.com/ubuntu resolute/multiverse amd64 Packages" '
                  '"cuda-toolkit-13-2:i386:" "  Installed: (none)" "  Candidate: 13.2-1" ;; esac; }; ')
        self.assertEqual(self.run_shell(ubuntu + 'apt_toolkits').stdout, 'cuda-toolkit-13-1\n')
        # The parse reads apt's C locale, whatever the guest's (German: "Installationskandidat:").
        german = ('apt-cache() { case $1 in pkgnames) echo cuda-toolkit-13-1 ;; policy) label=Candidate; '
                  '[ "${LC_ALL-}" = C ] || label=Installationskandidat; printf "%s\\n" "cuda-toolkit-13-1:" "  $label: 13.1.1-0ubuntu1" ;; esac; }; ')
        self.assertEqual(self.run_shell(german + 'LANG=de_DE.UTF-8 LC_ALL=de_DE.UTF-8 apt_toolkits').stdout, 'cuda-toolkit-13-1\n')

    def test_wsl_cuda_ceiling_reads_the_windows_drivers_nvidia_smi(self):
        self.assertEqual(self.run_shell(self.FAKE_SMI + 'admitted wsl_cuda_ceiling').stdout, '13.2\n')
        self.run_shell(self.FAKE_SMI + 'export FAKE_CEILING=N/A; refused wsl_cuda_ceiling')
        self.run_shell('WSL_LIB=$PWD/none refused wsl_cuda_ceiling')

    def test_wsl_cuda_installs_the_toolkit_under_the_ceiling_and_no_driver(self):
        # /usr/local/cuda still points at a newer toolkit (a driver rollback): it is moved back.
        self.run_shell(self.RECORD + self.FAKE_SMI + self.APT_CACHE +
                       'mkdir cuda-13.5; ln -s cuda-13.5 cuda; CUDA_LINK=$PWD/cuda; install_wsl_cuda')
        calls = self.calls.argvs()
        keyring = str(self.root / 'cuda-keyring.deb')
        (download,) = self.calls.of('curl')
        self.assertTrue(download[-3].endswith('/cuda-keyring_1.1-1_all.deb'), download)
        self.assertEqual(download[-2:], ['-o', keyring])
        self.assertEqual(self.installs(), [self.CUDA_13_1])
        self.assertIn(['sudo', 'update-alternatives', '--set', 'cuda', '/usr/local/cuda-13.1'], calls)
        self.assertLess(calls.index(['sudo', 'dpkg', '-i', keyring]), calls.index(['apt-cache', 'pkgnames', 'cuda-toolkit-']))
        for driver in ('ubuntu-drivers', 'cuda-drivers', 'nvidia-driver', 'linux-headers'):
            self.assertEqual([argv for argv in calls if any(driver in word for word in argv)], [])
        # A 13-2 apt has no candidate for (pinned out, deb-src only, or local) and nobody
        # installed is never the pick: the eligible 13-1 below it is.
        self.calls.clear()
        self.run_shell(self.RECORD + self.FAKE_SMI + self.APT_CACHE + 'LOCAL_ONLY=cuda-toolkit-13-2 install_wsl_cuda')
        self.assertEqual(self.installs(), [self.CUDA_13_1])

    CUDA_13_1 = ['sudo', 'apt-get', 'install', '-y', 'cuda-toolkit-13-1']

    def installs(self):
        return self.calls.of('sudo', 'apt-get', 'install') + self.calls.of('apt-get', 'install')

    def test_wsl_cuda_keeps_an_installed_toolkit_no_source_supplies(self):
        # 13-1 installed, no source supplying it any more, the sources at 13-3 and up, ceiling 13.2.
        stub = (self.RECORD + self.FAKE_SMI + self.APT_CACHE + 'mkdir cuda-13.1; ln -s cuda-13.1 cuda; '
                'CUDA_LINK=$PWD/cuda; readlink() { echo /usr/local/cuda-13.1; }; ')
        result = self.run_shell(stub + 'LOCAL_ONLY=cuda-toolkit-13-1 INSTALLED=cuda-toolkit-13-1 install_wsl_cuda')
        self.assertIn('cuda-toolkit-13-1 is installed', result.stdout)
        self.assertEqual(self.installs(), [])
        self.assertEqual(self.calls.of('sudo', 'update-alternatives'), [])
        # Installed and newer under the ceiling wins over the repository's older candidate.
        self.calls.clear()
        self.run_shell(self.RECORD + self.FAKE_SMI + self.APT_CACHE +
                       'LOCAL_ONLY=cuda-toolkit-13-2 INSTALLED=cuda-toolkit-13-2 CUDA_LINK=$PWD/none install_wsl_cuda')
        self.assertEqual(self.installs(), [])
        self.assertIn(['sudo', 'update-alternatives', '--set', 'cuda', '/usr/local/cuda-13.2'], self.calls.argvs())

    def test_wsl_cuda_skips_without_a_gpu_and_refuses_a_ceiling_below_every_toolkit(self):
        skipped = self.run_shell(self.RECORD + 'WSL_LIB=$PWD/none; install_wsl_cuda')
        self.assertIn('no NVIDIA GPU reaches this guest', skipped.stdout)
        self.assertEqual(self.calls.argvs(), [])
        refused = self.run_shell(self.RECORD + self.FAKE_SMI + self.APT_CACHE + 'export FAKE_CEILING=12.6; install_wsl_cuda', False)
        self.assertIn('No cuda-toolkit-X-Y installed or offered by a configured apt source', refused.stderr)
        self.assertEqual(self.installs(), [])

    def test_wsl_root_only_refuses_a_native_box_and_a_user_before_any_package_step(self):
        native = self.run_shell(self.RECORD + self.NATIVE_KERNEL + self.NO_INTEROP + 'WSL_DISTRO_NAME=Ubuntu wsl_root_only', False)
        self.assertIn("a WSL guest's root stage", native.stderr)
        if os.geteuid() == 0:
            self.skipTest('as root the simulated guest would pass the root check and reach apt')
        user = self.run_shell(self.RECORD + self.WSL_KERNEL + self.INTEROP + 'WSL_DISTRO_NAME=Ubuntu wsl_root_only', False)
        self.assertIn('Run the root stage as root: wsl.exe -d Ubuntu -u root -- bash ', user.stderr)
        self.run_shell(self.RECORD + self.WSL_KERNEL + self.INTEROP + 'wsl_root_only extra', False)
        self.assertEqual(self.calls.argvs(), [])

    # dpkg-query reports every package but $MISSING installed and held ("hi " to an abbreviated
    # status); JQ_DEST holds a binary whose sum the test pins, as the jq cases do. No GPU and no
    # systemd unless a case adds them.
    ROOT_STAGE = ('dpkg-query() { [ "${@: -1}" = "${MISSING-}" ] || case $2 in *Status-Status*) printf installed ;; *) printf "hi " ;; esac; }; '
                  'printf "jq\\n" > jq; chmod +x jq; JQ_DEST=$PWD/jq; JQ_SHA256_amd64=$(sha256_of jq); WSL_LIB=$PWD/none; SYSTEMD_RUN=$PWD/none; ')

    def test_system_stage_in_wsl_checks_the_root_stage_and_never_sudoes(self):
        found = self.run_shell(self.RECORD + self.ROOT_STAGE + 'system_stage wsl')
        self.assertIn('WSL root stage found', found.stdout)
        for missing in ('gcc-aarch64-linux-gnu', 'opam', 'software-properties-common'):
            refused = self.run_shell(self.RECORD + self.ROOT_STAGE + 'WSL_DISTRO_NAME=Ubuntu MISSING=%s system_stage wsl' % missing, False)
            self.assertIn('missing: %s.' % missing, refused.stderr)
            self.assertIn('wsl.exe -d Ubuntu -u root -- bash ', refused.stderr)
        for broken in ('JQ_SHA256_amd64=0', 'chmod -x jq'):
            unpinned = self.run_shell(self.RECORD + self.ROOT_STAGE + broken + '; system_stage wsl', False)
            self.assertIn('missing: jq 1.8.2 at ' + str(self.root / 'jq'), unpinned.stderr)
        self.assertEqual(self.calls.argvs(), [])

    def fake_nvcc(self, home, release):
        (self.root / home / 'bin').mkdir(parents=True)
        nvcc = self.root / home / 'bin/nvcc'
        nvcc.write_text('#!/bin/sh\necho "Cuda compilation tools, release %s, V%s.115"\n' % (release, release))
        nvcc.chmod(0o755)

    def test_system_stage_in_wsl_wants_the_toolkit_under_the_ceiling_and_sshd(self):
        self.fake_nvcc('cuda-13.1', '13.1')
        self.fake_nvcc('cuda-13.5', '13.5')
        self.fake_nvcc('mislabelled/cuda-13.1', '13.5')  # the directory's name is not the release
        (self.root / 'empty/cuda-13.1').mkdir(parents=True)
        gpu = self.RECORD + self.ROOT_STAGE + self.FAKE_SMI + 'CUDA_LINK=$PWD/cuda; '
        self.run_shell(gpu + 'ln -s cuda-13.1 cuda; system_stage wsl')
        for link in ('ln -s cuda-13.5 cuda', 'ln -s mislabelled/cuda-13.1 cuda', 'ln -s empty/cuda-13.1 cuda', ':'):
            refused = self.run_shell(gpu + 'rm -f cuda; %s; system_stage wsl' % link, False)
            self.assertIn("missing: a CUDA toolkit at or below the Windows driver's 13.2 (nvcc at %s/bin)." % (self.root / 'cuda'), refused.stderr)
        sshd = self.RECORD + self.ROOT_STAGE + 'mkdir -p systemd; SYSTEMD_RUN=$PWD/systemd; '
        self.run_shell(sshd + 'systemctl() { [ "${@: -1}" = ssh.socket ]; }; system_stage wsl')
        refused = self.run_shell(sshd + 'systemctl() { return 3; }; system_stage wsl', False)
        self.assertIn('missing: a running sshd.', refused.stderr)
        self.assertEqual(self.calls.argvs(), [])

    def test_system_stage_natively_installs_the_apt_set_and_jq_through_sudo(self):
        self.run_shell(self.RECORD + self.JQ_STUB + 'JQ_SHA256_amd64=$(sha256_of "$FAKE_JQ"); system_stage native')
        self.assertIn(['sudo', '-v'], self.calls.argvs())
        self.assertEqual(len(self.calls.of('sudo', 'apt-get', 'install', '-y', 'ca-certificates', 'curl', 'git', 'gh', 'jq')), 1)
        self.assertEqual(len(self.calls.of('sudo', 'install', '-m', '0755', str(self.root / 'jq'))), 1)

    HOST_STUB = (CallRecorder.fake('ask') + 'prompt() { REPLY=$2; }; id() { echo lukstafi; }; '
                 'mkdir -p lid/LID0; export FLEET_LID_GLOB="$PWD/lid/*"; scratch=$PWD; ')

    def test_host_stage_skips_sshd_and_power_steps_in_wsl(self):
        result = self.run_shell(self.RECORD + self.HOST_STUB + 'host_stage wsl')
        self.assertIn('the Windows host owns power', result.stdout)
        self.assertEqual(self.calls.argvs(), [])

    def test_host_stage_natively_offers_sshd_and_every_power_step(self):
        self.run_shell(self.RECORD + self.HOST_STUB + 'host_stage native')
        asked = [argv[1] for argv in self.calls.of('ask')]
        for question in ('Enable OpenSSH', 'Let fleet runs over SSH hold a sleep inhibitor', 'Keep this laptop running',
                         'Wake this laptop'):
            self.assertTrue(any(text.startswith(question) for text in asked), question)
        for unit in ('ssh', 'fleet-sweep-wake.timer'):
            self.assertIn(['sudo', 'systemctl', 'enable', '--now', unit], self.calls.argvs())
        installed = [argv[-1] for argv in self.calls.of('sudo', 'install')]
        for path in ('/etc/polkit-1/rules.d/50-fleet-inhibit.rules', '/etc/systemd/logind.conf.d/50-fleet-lid.conf'):
            self.assertIn(path, installed)

    def test_setup_gpu_in_wsl_installs_and_asks_nothing(self):
        stub = self.RECORD + self.FAKE_SMI + CallRecorder.fake('ask') + CallRecorder.fake('prompt') + CallRecorder.fake('lspci')
        with_nvcc = self.run_shell(stub + 'nvcc() { echo "nvcc release 13.1"; }; setup_gpu wsl')
        self.assertIn('CUDA Version: 13.2', with_nvcc.stdout)
        self.assertIn('nvcc release 13.1', with_nvcc.stdout)
        self.assertIn('No nvcc', self.run_shell(stub + 'mkdir -p nobin; PATH=$PWD/nobin; setup_gpu wsl').stdout)
        self.assertEqual(self.calls.argvs(), [])

    def test_lid_dropin_ignores_lid_on_external_power_only(self):
        conf = self.run_shell('lid_dropin').stdout
        self.assertIn('[Login]\nHandleLidSwitchExternalPower=ignore\n', conf)
        self.assertNotIn('HandleLidSwitch=', conf)

    def test_has_lid_follows_the_acpi_button(self):
        self.run_shell('mkdir -p lid/LID0; FLEET_LID_GLOB="$PWD/lid/*" admitted has_lid')
        self.run_shell('FLEET_LID_GLOB="$PWD/nolid/*" refused has_lid')

    def test_lid_dropin_installs_on_difference_and_reloads_every_run(self):
        files = [str(self.root / 'lid.conf'), '/etc/systemd/logind.conf.d/50-fleet-lid.conf']
        cmp, reload = ['sudo', 'cmp', '-s'] + files, ['sudo', 'systemctl', 'reload', 'systemd-logind']
        self.run_shell('scratch=$PWD; CMP_RC=0 install_lid_dropin')
        self.assertEqual(self.calls.argvs(), [cmp, reload])
        self.calls.clear()
        self.run_shell('scratch=$PWD; CMP_RC=1 install_lid_dropin')
        self.assertEqual(self.calls.argvs(), [cmp, ['sudo', 'install', '-D', '-m', '644'] + files, reload])

    def test_wake_timer_wakes_the_system_at_the_given_time(self):
        timer = self.run_shell('wake_timer 06:58').stdout
        self.assertIn('[Timer]\nOnCalendar=*-*-* 06:58:00\nWakeSystem=true\n', timer)
        self.assertIn('Persistent=false\n', timer)
        self.assertIn('[Install]\nWantedBy=timers.target\n', timer)

    def test_wake_timer_refuses_a_malformed_time(self):
        for bad in ['7:00', '24:00', '06:60', '06:58; rm -rf /', '']:
            self.run_shell('wake_timer ' + repr(bad), False)

    def test_wake_service_runs_nothing(self):
        service = self.run_shell('wake_service').stdout
        self.assertIn('[Service]\nType=oneshot\nExecStart=/bin/true\n', service)

    def test_wake_timer_installs_on_difference_and_reloads_every_run(self):
        def files(unit):
            return [str(self.root / unit), '/etc/systemd/system/' + unit]
        units = ('fleet-sweep-wake.service', 'fleet-sweep-wake.timer')
        converge = [['sudo', 'systemctl', 'daemon-reload'], ['sudo', 'systemctl', 'enable', '--now', 'fleet-sweep-wake.timer']]
        self.run_shell('scratch=$PWD; CMP_RC=0 install_wake_timer 06:58')
        self.assertEqual(self.calls.argvs(), [['sudo', 'cmp', '-s'] + files(unit) for unit in units] + converge)
        self.calls.clear()
        self.run_shell('scratch=$PWD; CMP_RC=1 install_wake_timer 06:58')
        self.assertEqual(self.calls.of('sudo', 'install'),
                         [['sudo', 'install', '-D', '-m', '644'] + files(unit) for unit in units])
        self.assertEqual(self.calls.argvs()[-2:], converge)
        self.assertIn('OnCalendar=*-*-* 06:58:00', (self.root / 'fleet-sweep-wake.timer').read_text())

    def test_wake_timer_install_refuses_a_malformed_time_before_sudo(self):
        self.run_shell('scratch=$PWD; install_wake_timer 7am', False)
        self.assertEqual(self.calls.argvs(), [])

    def test_wake_timer_default_precedes_the_sweep(self):
        self.assertEqual(self.run_shell('echo "$DEFAULT_WAKE_TIME"').stdout, '06:55\n')
        self.run_shell('admitted valid_wake_time "$DEFAULT_WAKE_TIME"')

    def test_wake_timer_only_installs_the_default_or_a_given_time(self):
        stub = 'uname() { echo Linux; }; '
        self.run_shell(stub + 'wake_timer_only; cp "$scratch/fleet-sweep-wake.timer" default.timer')
        self.assertIn('OnCalendar=*-*-* 06:55:00', (self.root / 'default.timer').read_text())
        self.assertIn(['sudo', 'systemctl', 'enable', '--now', 'fleet-sweep-wake.timer'], self.calls.argvs())
        self.run_shell(stub + 'wake_timer_only 06:40; cp "$scratch/fleet-sweep-wake.timer" given.timer')
        self.assertIn('OnCalendar=*-*-* 06:40:00', (self.root / 'given.timer').read_text())

    def test_wake_timer_only_refuses_before_sudo(self):
        self.run_shell('uname() { echo Linux; }; wake_timer_only 6am', False)
        self.run_shell('uname() { echo Linux; }; wake_timer_only 06:55 extra', False)
        self.run_shell('uname() { echo Darwin; }; wake_timer_only', False)
        self.assertEqual(self.calls.argvs(), [])

    def test_librocwmma_pin_blocks_the_distro_package(self):
        pin = self.run_shell('librocwmma_pin').stdout
        self.assertIn('Package: librocwmma-dev\nPin: release *\nPin-Priority: -1\n', pin)

    ROCWMMA_STUB = ('scratch=$PWD; ' + CallRecorder.fake('git',
                    'd=${@: -1}; mkdir -p "$d/library/include/rocwmma/internal"; '
                    'touch "$d/library/include/rocwmma/rocwmma.hpp"; [ -n "${PARTIAL-}" ] || '
                    'touch "$d/library/include/rocwmma/internal/types.hpp"'))

    def test_rocwmma_installs_the_full_upstream_tree_and_pins_the_package(self):
        self.run_shell(self.ROCWMMA_STUB + 'CMP_RC=1 install_rocwmma')
        (clone,) = self.calls.of('git', 'clone')
        self.assertEqual(clone[-4:], ['--branch', 'rocm-7.1.0', 'https://github.com/ROCm/rocWMMA.git', str(self.root / 'rocWMMA')])
        self.assertEqual(self.calls.of('sudo', 'install', '-D'), [
            ['sudo', 'install', '-D', '-m', '644', str(self.root / 'no-librocwmma-dev'), '/etc/apt/preferences.d/no-librocwmma-dev']])
        self.assertEqual(self.calls.of('sudo', 'cp'), [
            ['sudo', 'cp', '-r', str(self.root) + '/rocWMMA/library/include/rocwmma/.', '/usr/include/rocwmma/']])

    def test_rocwmma_pin_rewritten_only_on_difference(self):
        self.run_shell(self.ROCWMMA_STUB + 'CMP_RC=0 install_rocwmma')
        self.assertEqual(self.calls.of('sudo', 'install', '-D'), [])
        self.assertEqual(len(self.calls.of('sudo', 'cp')), 1)

    def test_rocwmma_refuses_a_tree_without_internal_before_copying(self):
        self.run_shell(self.ROCWMMA_STUB + 'PARTIAL=1 CMP_RC=1 install_rocwmma', False)
        self.assertEqual(self.calls.commands(), ['git'])

    # A stub curl writes FAKE_JQ's bytes; the test sets the pinned sum to those bytes' own, so the
    # sum check is exercised without a download. sudo is recorded; install, rm and mv run, mv as
    # GNU `mv -fT` does on the boxes (rename(2): a link is replaced, a directory refused), which
    # BSD mv cannot do.
    JQ_STUB = ('scratch=$PWD; FAKE_JQ=$PWD/fake-jq; printf "#!/bin/sh\\necho jq-fake\\n" > "$FAKE_JQ"; chmod +x "$FAKE_JQ"; '
               + CallRecorder.fake('curl', 'cp "$FAKE_JQ" "${@: -1}"') + CallRecorder.fake('sudo', 'case $1 in '
               'install) if [ -n "${FAIL_INSTALL-}" ]; then printf partial > "${@: -1}"; return 1; fi; command "$@" ;; '
               'rm) command "$@" ;; '
               'mv) [ "$2" = -fT ] && [ "$3" = -- ] || return 64; '
               'python3 -c "import os, sys; os.replace(sys.argv[1], sys.argv[2])" "$4" "$5" 2>/dev/null ;; esac') +
               'uname() { echo x86_64; }; JQ_DEST=$PWD/bin/jq; mkdir -p bin; ')

    def test_jq_pin_matches_ci(self):
        action = SETUP_JQ.read_text()
        version = self.run_shell('echo "$JQ_VERSION"').stdout.strip()
        self.assertIn('\n        version=' + version + '\n', action)
        amd64 = self.run_shell('echo "$JQ_SHA256_amd64"').stdout.strip()
        arm64 = self.run_shell('echo "$JQ_SHA256_arm64"').stdout.strip()
        self.assertRegex(action, r'Linux/X64\) asset=jq-linux-amd64 sum=' + re.escape(amd64) + r' ')
        self.assertRegex(action, r'Linux/ARM64\) asset=jq-linux-arm64 sum=' + re.escape(arm64) + r' ')
        self.assertTrue(version.startswith('1.8.'), version)

    def test_jq_arch_maps_the_fleet_machines_and_refuses_others(self):
        self.assertEqual(self.run_shell('jq_arch x86_64; echo; jq_arch aarch64').stdout, 'amd64\narm64')
        self.run_shell('jq_arch riscv64', False)

    def test_jq_installs_a_verified_download(self):
        self.run_shell(self.JQ_STUB + 'JQ_SHA256_amd64=$(sha256_of "$FAKE_JQ"); install_jq')
        self.assert_jq_downloaded_and_replaced()
        self.assertEqual((self.root / 'bin/jq').read_text(), '#!/bin/sh\necho jq-fake\n')

    def test_jq_refuses_a_download_that_misses_its_sum_before_sudo(self):
        self.run_shell(self.JQ_STUB + 'install_jq', False)
        self.assertEqual(self.calls.commands(), ['curl'])
        self.assertFalse((self.root / 'bin/jq').exists())

    def test_jq_rerun_with_the_pinned_binary_in_place_downloads_nothing(self):
        self.run_shell(self.JQ_STUB + 'install -m 755 "$FAKE_JQ" bin/jq; JQ_SHA256_amd64=$(sha256_of "$FAKE_JQ"); install_jq')
        self.assertEqual(self.calls.argvs(), [])

    def assert_jq_downloaded_and_replaced(self):
        # Downloaded, installed beside it under a temporary name, renamed over it: nothing else.
        download, install, rename = self.calls.argvs()
        fetched, jq, staged = str(self.root / 'jq'), str(self.root / 'bin/jq'), install[-1]
        self.assertEqual(download, ['curl', '--fail', '--show-error', '--silent', '--location', '--proto', '=https', '--tlsv1.2',
                                    'https://github.com/jqlang/jq/releases/download/jq-1.8.2/jq-linux-amd64', '-o', fetched])
        self.assertRegex(staged, '^' + re.escape(str(self.root / 'bin/.jq.new.')) + '[0-9]+$')
        self.assertEqual(install, ['sudo', 'install', '-m', '0755', fetched, staged])
        self.assertEqual(rename, ['sudo', 'mv', '-fT', '--', staged, jq])

    def test_jq_replace_reinstalls_a_regular_0755_file_over_whatever_was_there(self):
        # The root stage's view: root could read and run each of these, its users not.
        for setup in ('install -m 744 "$FAKE_JQ" bin/jq', 'mkdir -p rootonly; '
                      'install -m 755 "$FAKE_JQ" rootonly/jq; ln -s ../rootonly/jq bin/jq'):
            self.run_shell(self.JQ_STUB + 'rm -f bin/jq; ' + setup + '; JQ_SHA256_amd64=$(sha256_of "$FAKE_JQ"); install_jq --replace')
            jq = self.root / 'bin/jq'
            self.assertFalse(jq.is_symlink())
            self.assertEqual(jq.stat().st_mode & 0o7777, 0o755)
            self.assert_jq_downloaded_and_replaced()
            self.assertEqual(list((self.root / 'bin').glob('.jq.new.*')), [])
            self.calls.clear()

    def test_jq_replace_that_fails_leaves_the_previous_jq_working(self):
        cases = [('install -m 755 "$FAKE_JQ" bin/jq', 'FAIL_INSTALL=1'),
                 ('mkdir -p old; install -m 755 "$FAKE_JQ" old/jq; ln -s ../old/jq bin/jq', 'FAIL_INSTALL=1'),
                 # A directory at JQ_DEST: mv -T refuses to move into it, and it stays as it was.
                 ('mkdir bin/jq; install -m 755 "$FAKE_JQ" bin/jq/keep', '')]
        for setup, fail in cases:
            result = self.run_shell(self.JQ_STUB + 'rm -rf bin/jq; ' + setup + '; JQ_SHA256_amd64=$(sha256_of "$FAKE_JQ"); '
                                    + fail + ' install_jq --replace', False)
            self.assertIn('whatever was there is left as it was', result.stderr)
            jq = self.root / 'bin/jq'
            if fail:
                self.assertEqual(subprocess.run([str(jq)], capture_output=True, text=True).stdout, 'jq-fake\n')
            else:
                self.assertEqual([p.name for p in jq.iterdir()], ['keep'])
            self.assertEqual(list((self.root / 'bin').glob('.jq.new.*')), [])
            self.calls.clear()

    def test_jq_only_refuses_before_sudo(self):
        stub = CallRecorder.fake('curl')
        self.run_shell(stub + 'uname() { echo Darwin; }; jq_only', False)
        self.run_shell(stub + 'uname() { echo Linux; }; jq_only extra', False)
        self.assertEqual(self.calls.argvs(), [])

    # The shared benchmark venv (ludics-lite#537), dry: a fake venv python records pip installs in
    # <venv>/installed (what its freeze prints) and passes the smoke unless FAKE_SMOKE_FAIL is set or
    # <venv>/smoke-fails exists. python3 makes those venvs and answers the version and include
    # questions; anything else reaches the real python3 (the stub fixture_digest.py, os.replace).
    # ssh and scp read a fake anchor directory, and calls of sudo, flock, ssh and scp are
    # recorded whole. Of the interpreters only events are: `venv <dir>`, `pip install <args>` and
    # `smoke <venv> <gpu>`; their other probes, lspci, rocminfo and timeout leave no record.
    FAKE_VENV_PYTHON = "#!/bin/sh\n" + CallRecorder.RECORD + r"""
d=$(cd "$(dirname "$0")/.." && pwd -P)
case "$1" in
  -m) shift 2; case "$1" in
        install) shift; record pip install "$@"
                 [ -z "${FAKE_PIP_FAIL-}" ] || exit 1
                 for a; do case $a in *==*) echo "$a" >> "$d/installed";; esac; done ;;
        freeze) cat "$d/installed" 2>/dev/null ;;
      esac ;;
  -c) echo "${FAKE_VENV_MINOR:-3.14}" ;;
  -X) record smoke "$d" "$5"; [ ! -e "$d/smoke-fails" ] && [ -z "${FAKE_SMOKE_FAIL-}" ] ;;
esac
"""
    FAKE_DIGEST_TOOL = r"""import argparse, hashlib, sys
from pathlib import Path
from types import SimpleNamespace

def read_digests(path):
    entries = {}
    for line in Path(path).read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            sha, _, name, origin, *_ = line.split()
            entries.setdefault(name, []).append(SimpleNamespace(sha256=sha, origin=origin))
    return entries

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', required=True, action='store_true')
    parser.add_argument('--digests', type=Path, required=True)
    parser.add_argument('--expect-origin')
    parser.add_argument('fixture', type=Path)
    args = parser.parse_args()
    sha = hashlib.sha256(args.fixture.read_bytes()).hexdigest()
    origins = {r.origin for r in read_digests(args.digests).get(args.fixture.name, []) if r.sha256 == sha}
    ok = bool(origins) and (args.expect_origin is None or args.expect_origin in origins)
    print(args.fixture.name, 'MATCH' if ok else 'MISMATCH', 'expected', args.expect_origin)
    sys.exit(0 if ok else 1)
"""
    BENCH_STUB = (
        'export FLEET_OSRELEASE=$PWD/no-osrelease FLEET_WSL_INTEROP_GLOB="$PWD/no-binfmt/WSLInterop*"; '
        'BENCH_VENV=$PWD/venvs/ocannl-bench; BENCH_CHECKOUT=$PWD/ocannl; scratch=$PWD/scratch; '
        'export FAKE_PY=$PWD/fake-python; FAKE_INCLUDE=$PWD/include; ANCHOR=$PWD/anchor; '
        'FAKE_LSPCI=${FAKE_LSPCI-"02:00.0 VGA compatible controller: NVIDIA Corporation GB205M"}; '
        'python3() { if [ "$1" = -m ] && [ "$2" = venv ]; then record venv "$3"; mkdir -p "$3/bin"; '
        'cp "$FAKE_PY" "$3/bin/python"; return; fi; '
        'if [ "$1" = -c ] && [[ $2 == *INCLUDEPY* ]]; then echo "$FAKE_INCLUDE"; return; fi; '
        'if [ "$1" = -c ] && [[ $2 == *version_info* ]]; then echo 3.14; return; fi; command python3 "$@"; }; '
        'lspci() { printf "%s\\n" "$FAKE_LSPCI"; }; '
        'rocminfo() { printf "  Name:                    AMD Ryzen AI\\n  Name:                    %s\\n" "${FAKE_GFX:-gfx1102}"; }; '
        'timeout() { shift; "$@"; }; ' + CallRecorder.fake('flock') +
        CallRecorder.fake('sudo', '[ "$1" != -n ] || return "${SUDO_N_RC:-1}"; '
                          '[ "$1" != apt-get ] || touch "$FAKE_INCLUDE/Python.h"') +
        CallRecorder.fake('ssh', '(cd "$ANCHOR" && bash -c "${@: -1}")') +
        CallRecorder.fake('scp', 'local a dest=${@: -1}; '
        'for a; do case $a in *:*) '
        'if [[ ${a##*/} == "${FAKE_SCP_FAIL:-}" ]]; then '
        '[[ -d $dest ]] || printf "partial" > "$dest"; return 1; fi; '
        'cp "$ANCHOR/${a#*:}" "$dest" || return;; esac; done') +
        'mkvenv() { local d=$1; shift; mkdir -p "$d/bin"; cp "$FAKE_PY" "$d/bin/python"; printf "%s\\n" "$@" > "$d/installed"; }; ')
    NVIDIA_PINS = 'numpy==2.5.3 safetensors==0.8.0 tinygrad==0.14.0 torch==2.14.0+cu130'

    def bench_setup(self, fixtures=('a', 'b'), recorded=('a', 'b')):
        (self.root / 'fake-python').write_text(self.FAKE_VENV_PYTHON)
        (self.root / 'fake-python').chmod(0o755)
        for d in ['scratch', 'include', 'anchor/ocannl-staging/benchmarks/fixtures', 'venvs', 'ocannl/benchmarks/fixtures']:
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / 'include/Python.h').write_text('')
        anchor = self.root / 'anchor/ocannl-staging/benchmarks'
        (anchor / 'fixture_digest.py').write_text(self.FAKE_DIGEST_TOOL)
        (anchor / 'check-box.sh').write_text(
            '#!/bin/sh\n[ "$1" = --canonical-box ] || exit 2\nprintf "%s\\n" "id-$2"\n')
        rows = ['# measurement-boxes: m4-max id-minix-amd-linux id-rog-nv-linux']
        for name in fixtures:
            body = ('fixture ' + name + '\n').encode()
            (anchor / 'fixtures' / (name + '.safetensors')).write_bytes(body)
            if name in recorded:
                rows.append(self.digest_row(name, body, 'm4-max'))
        (anchor / 'fixtures/DIGESTS.txt').write_text('\n'.join(rows) + '\n')
        # The box's own record is stale: the anchor's is the one a copy is checked against.
        (self.root / 'ocannl/benchmarks/fixtures/DIGESTS.txt').write_text('# measurement-boxes: m4-max\n')

    def digest_row(self, name, body, origin):
        return f'{hashlib.sha256(body).hexdigest()}  {len(body)}  {name}.safetensors  {origin}  content-v1'

    def origin_fixture(self, name, body=None, source='id-minix-amd-linux', origin='id-minix-amd-linux'):
        anchor = self.root / 'anchor/ocannl-staging/benchmarks/fixtures'
        body = ('origin fixture ' + name + '\n').encode() if body is None else body
        if source is not None:
            path = anchor / 'by-origin' / source / (name + '.safetensors')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        with (anchor / 'DIGESTS.txt').open('a') as digests:
            digests.write(self.digest_row(name, body, origin) + '\n')
        return body

    def venv_dirs(self):
        return sorted(p.name for p in (self.root / 'venvs').iterdir())

    def test_bench_torch_index_per_gpu(self):
        out = self.run_shell('bench_torch_spec nvidia; bench_torch_spec amd gfx1102; '
                             'bench_torch_spec amd gfx1151; bench_torch_spec amd; bench_torch_spec cpu').stdout
        self.assertEqual(out, 'cu130 2.14.0+cu130\nrocm7.1 2.13.0+rocm7.1\nrocm7.2 2.14.1+rocm7.2\n'
                              'rocm7.1 2.13.0+rocm7.1\ncpu 2.14.0+cpu\n')
        self.run_shell('bench_torch_spec none', False)

    def test_bench_gpu_detect_reads_the_display_devices(self):
        stub = 'export FLEET_OSRELEASE=$PWD/none FLEET_WSL_INTEROP_GLOB="$PWD/none/WSLInterop*"; lspci() { printf "%s\\n" "$@" "${DEV[@]}"; }; '
        rog = ('00:02.0 VGA compatible controller: Intel Corporation Arrow Lake-S',
               '02:00.0 VGA compatible controller: NVIDIA Corporation GB205M')
        cases = [(rog, 'nvidia'),
                 (('c5:00.0 Display controller: Advanced Micro Devices, Inc. [AMD/ATI] Strix Halo',), 'amd'),
                 (('00:02.0 VGA compatible controller: Intel Corporation',), 'cpu')]
        for devices, gpu in cases:
            body = stub + 'DEV=(' + ' '.join(repr(d) for d in devices) + '); bench_gpu_detect'
            self.assertEqual(self.run_shell(body).stdout, gpu + '\n')
        both = stub + 'DEV=("01:00.0 VGA: NVIDIA Corporation" "02:00.0 VGA: Advanced Micro Devices"); bench_gpu_detect'
        self.run_shell(both, False)
        # A WSL guest's lspci lists Microsoft's adapter; its GPU is the Windows driver's nvidia-smi.
        wsl = (self.WSL_KERNEL + self.INTEROP + 'lspci() { echo "3D controller: Microsoft Corporation Basic Render Driver"; }; ')
        self.assertEqual(self.run_shell(wsl + self.FAKE_SMI + 'bench_gpu_detect').stdout, 'nvidia\n')
        self.assertEqual(self.run_shell(wsl + 'WSL_LIB=$PWD/none; bench_gpu_detect').stdout, 'cpu\n')
        gfx = self.run_shell('rocminfo() { printf "  Name:   AMD Ryzen AI Max\\n  Name:   gfx1151\\n  Name:   amdgcn-amd-amdhsa--gfx1151\\n"; }; bench_amd_gfx')
        self.assertEqual(gfx.stdout, 'gfx1151\n')

    def test_bench_fresh_box_builds_swaps_records_links_and_copies(self):
        self.bench_setup()
        out = self.run_shell(self.BENCH_STUB + 'bench_provision').stdout
        self.assertIn(['pip', 'install', '-q', '--disable-pip-version-check',
                       'numpy==2.5.3', 'safetensors==0.8.0', 'tinygrad==0.14.0'], self.calls.argvs())
        self.assert_torch_installed('cu130', 'torch==2.14.0+cu130')
        venv = self.root / 'venvs/ocannl-bench'
        self.assertTrue(venv.is_symlink())
        fresh = os.readlink(venv)
        self.assertRegex(fresh, r'^ocannl-bench-\d{8}T\d{6}Z\.')
        self.assertIn(['smoke', str((self.root / 'venvs' / fresh).resolve()), 'nvidia'], self.calls.argvs())
        commands = self.calls.commands()
        self.assertLess(commands.index('smoke'), commands.index('ssh'))
        self.assertEqual((self.root / 'venvs/ocannl-bench.requirements.txt').read_text(),
                         self.NVIDIA_PINS.replace(' ', '\n') + '\n')
        self.assertEqual(os.readlink(self.root / 'ocannl/benchmarks/.venv'), str(venv))
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertEqual((fixtures / 'a.safetensors').read_text(), 'fixture a\n')
        self.assertEqual((fixtures / 'b.safetensors').read_text(), 'fixture b\n')
        self.assertEqual([p.name for p in fixtures.glob('.incoming*')], [])
        self.assertNotIn('WARNING', out)

    def assert_torch_installed(self, index, torch):
        self.assertIn(['--index-url', 'https://download.pytorch.org/whl/' + index, torch],
                      [argv[-3:] for argv in self.calls.of('pip', 'install')])

    def test_bench_amd_index_follows_the_gfx(self):
        self.bench_setup()
        amd = 'FAKE_LSPCI="c5:00.0 Display controller: Advanced Micro Devices, Inc. [AMD/ATI]"; '
        self.run_shell(amd + self.BENCH_STUB + 'bench_provision')
        self.assert_torch_installed('rocm7.1', 'torch==2.13.0+rocm7.1')
        self.assertEqual([argv[2] for argv in self.calls.of('smoke')], ['amd'])
        self.run_shell(amd + 'FAKE_GFX=gfx1151; ' + self.BENCH_STUB + 'bench_provision')
        self.assert_torch_installed('rocm7.2', 'torch==2.14.1+rocm7.2')
        self.run_shell(self.BENCH_STUB + 'bench_provision cpu')
        self.assert_torch_installed('cpu', 'torch==2.14.0+cpu')

    def test_bench_venv_on_the_pins_that_passes_the_smoke_is_left_alone(self):
        self.bench_setup()
        self.run_shell(self.BENCH_STUB + 'bench_provision')
        venv = self.root / 'venvs/ocannl-bench'
        target = os.readlink(venv)
        req = self.root / 'venvs/ocannl-bench.requirements.txt'
        stamp = req.stat().st_mtime_ns
        self.calls.clear()
        self.run_shell(self.BENCH_STUB + 'bench_provision')
        for command in ('pip', 'venv', 'scp'):
            self.assertNotIn(command, self.calls.commands())
        self.assertIn('smoke', self.calls.commands())
        self.assertEqual(os.readlink(venv), target)
        self.assertEqual(req.stat().st_mtime_ns, stamp)
        self.assertEqual(self.venv_dirs(), sorted(['ocannl-bench', target, 'ocannl-bench.lock',
                                                   'ocannl-bench.requirements.txt']))

    def test_bench_hand_built_venv_on_the_pins_is_left_a_real_directory(self):
        self.bench_setup()
        self.run_shell(self.BENCH_STUB + 'mkvenv "$BENCH_VENV" ' + self.NVIDIA_PINS + '; bench_provision')
        self.assertNotIn('pip', self.calls.commands())
        self.assertFalse((self.root / 'venvs/ocannl-bench').is_symlink())

    def test_bench_failed_smoke_leaves_the_old_venv(self):
        self.bench_setup()
        old = 'mkvenv "$BENCH_VENV" numpy==2.5.3 torch==2.13.0+rocm7.1; echo KEEP > "$BENCH_VENV.requirements.txt"; '
        result = self.run_shell(self.BENCH_STUB + old + 'uname() { echo Linux; }; FAKE_SMOKE_FAIL=1 bench_venv_only nvidia', False)
        self.assertIn('failed the nvidia smoke', result.stderr)
        self.assertIn('pip', self.calls.commands())
        venv = self.root / 'venvs/ocannl-bench'
        self.assertFalse(venv.is_symlink())
        self.assertEqual((venv / 'installed').read_text(), 'numpy==2.5.3\ntorch==2.13.0+rocm7.1\n')
        self.assertEqual(self.venv_dirs(), ['ocannl-bench', 'ocannl-bench.lock', 'ocannl-bench.requirements.txt'])
        self.assertEqual((self.root / 'venvs/ocannl-bench.requirements.txt').read_text(), 'KEEP\n')
        self.assertFalse((self.root / 'ocannl/benchmarks/.venv').exists())

    def test_bench_failed_install_leaves_the_old_venv(self):
        self.bench_setup()
        old = 'mkvenv "$BENCH_VENV" numpy==2.5.3; '
        result = self.run_shell(self.BENCH_STUB + old + 'uname() { echo Linux; }; FAKE_PIP_FAIL=1 bench_venv_only nvidia', False)
        self.assertIn('is unchanged', result.stderr)
        self.assertEqual(self.venv_dirs(), ['ocannl-bench', 'ocannl-bench.lock'])

    def test_bench_matching_venv_that_fails_the_smoke_is_rebuilt_and_kept_for_rollback(self):
        self.bench_setup()
        self.run_shell(self.BENCH_STUB + 'mkvenv "$BENCH_VENV" ' + self.NVIDIA_PINS +
                       '; touch "$BENCH_VENV/smoke-fails"; bench_provision')
        self.assertIn('pip', self.calls.commands())
        dirs = self.venv_dirs()
        retired = [d for d in dirs if d.startswith('ocannl-bench-retired-')]
        self.assertEqual(len(retired), 1)
        self.assertTrue((self.root / 'venvs' / retired[0] / 'smoke-fails').exists())
        self.assertTrue((self.root / 'venvs/ocannl-bench').is_symlink())

    def test_bench_rebuild_keeps_only_the_previous_venv(self):
        self.bench_setup()
        self.run_shell(self.BENCH_STUB + 'mkvenv "$BENCH_VENV" numpy==2.5.3; bench_provision')
        first = os.readlink(self.root / 'venvs/ocannl-bench')
        self.run_shell(self.BENCH_STUB + 'bench_provision cpu')
        second = os.readlink(self.root / 'venvs/ocannl-bench')
        self.assertNotEqual(first, second)
        self.assertEqual(self.venv_dirs(), sorted(['ocannl-bench', first, second, 'ocannl-bench.lock',
                                                   'ocannl-bench.requirements.txt']))
        self.assertIn('torch==2.14.0+cpu', (self.root / 'venvs/ocannl-bench.requirements.txt').read_text())

    def test_bench_fixtures_install_only_recorded_bytes_and_never_replace(self):
        self.bench_setup(fixtures=('a', 'b', 'c'), recorded=('a', 'b'))
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        (fixtures / 'a.safetensors').write_text('this box own bytes\n')
        result = self.run_shell(self.BENCH_STUB + 'bench_provision', False)
        self.assertIn('Not installed after a failed copy or digest check', result.stderr)
        self.assertIn('c.safetensors', result.stderr)
        self.assertEqual((fixtures / 'a.safetensors').read_text(), 'this box own bytes\n')
        self.assertEqual((fixtures / 'b.safetensors').read_text(), 'fixture b\n')
        self.assertFalse((fixtures / 'c.safetensors').exists())
        self.assertNotIn('a.safetensors', str(self.calls.of('scp')))
        self.assertEqual([p.name for p in fixtures.glob('.incoming*')], [])

    def test_bench_origin_fixtures_install_only_the_native_box_originals(self):
        stub = self.check_setup()
        own_a = self.origin_fixture('a')  # The shared a validates for another origin.
        own_c = self.origin_fixture('c')
        self.origin_fixture('foreign', source='id-rog-nv-linux', origin='id-rog-nv-linux')
        result = self.run_shell(stub + 'bench_venv_only')
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertTrue((fixtures / 'c.safetensors').is_file(), result.stdout + result.stderr)
        self.assertEqual((fixtures / 'c.safetensors').read_bytes(), own_c)
        self.assertIn('c.safetensors MATCH expected id-minix-amd-linux', result.stdout)
        self.assertEqual((fixtures / 'a.safetensors').read_bytes(), own_a)
        self.assertEqual((fixtures / 'b.safetensors').read_text(), 'fixture b\n')
        self.assertFalse((fixtures / 'foreign.safetensors').exists())
        self.assertNotIn('foreign.safetensors', str(self.calls.argvs()) + result.stderr)
        self.assertNotIn('WARNING', result.stderr)

    def test_bench_origin_fixtures_refuse_bytes_recorded_only_for_another_box(self):
        self.bench_setup()
        self.origin_fixture('a', origin='id-rog-nv-linux')
        self.origin_fixture('a', b'expected minix bytes', source=None)
        result = self.run_shell(self.BENCH_STUB + 'bench_fixtures minix-amd-linux', False)
        self.assertIn('a.safetensors MISMATCH expected id-minix-amd-linux', result.stdout)
        self.assertIn('WARNING: id-minix-amd-linux has no local file for a.safetensors', result.stderr)
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertFalse((fixtures / 'a.safetensors').exists())
        self.assertTrue((fixtures / 'b.safetensors').exists())
        self.assertEqual(list(fixtures.glob('.incoming*')), [])

    def test_bench_origin_fixtures_never_publish_a_failed_transfer(self):
        self.bench_setup()
        self.origin_fixture('broken')
        result = self.run_shell(self.BENCH_STUB + 'FAKE_SCP_FAIL=broken.safetensors bench_fixtures minix-amd-linux', False)
        self.assertIn('Cannot copy by-origin/id-minix-amd-linux/broken.safetensors', result.stderr)
        self.assertIn('WARNING: id-minix-amd-linux has no local file for broken.safetensors', result.stderr)
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertFalse((fixtures / 'broken.safetensors').exists())
        self.assertTrue((fixtures / 'a.safetensors').exists())
        self.assertEqual(list(fixtures.glob('.incoming*')), [])

    def test_bench_origin_fixtures_recover_with_a_shared_copy_of_the_same_origin(self):
        self.bench_setup(fixtures=('a', 'b'), recorded=('b',))
        self.origin_fixture('a', origin='id-rog-nv-linux')
        self.origin_fixture('a', b'fixture a\n', source=None)
        result = self.run_shell(self.BENCH_STUB + 'bench_fixtures minix-amd-linux')
        self.assertIn('Digest check failed for by-origin/id-minix-amd-linux/a.safetensors', result.stderr)
        self.assertIn('a.safetensors MATCH expected id-minix-amd-linux', result.stdout)
        self.assertNotIn('no local file', result.stderr)
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertEqual((fixtures / 'a.safetensors').read_bytes(), b'fixture a\n')

    def test_bench_origin_fixtures_stop_before_copying_when_the_resolver_transfer_fails(self):
        self.bench_setup()
        self.origin_fixture('a')
        result = self.run_shell(self.BENCH_STUB + 'FAKE_SCP_FAIL=check-box.sh bench_fixtures minix-amd-linux', False)
        self.assertIn('Cannot copy check-box.sh', result.stderr)
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        self.assertEqual(list(fixtures.glob('*.safetensors')), [])

    def test_bench_origin_fixtures_warn_about_missing_own_rows_on_a_rerun(self):
        self.bench_setup()
        self.origin_fixture('missing', source=None)
        self.origin_fixture('foreign', source=None, origin='id-rog-nv-linux')
        fixtures = self.root / 'ocannl/benchmarks/fixtures'
        for name in ('a', 'b'):
            (fixtures / (name + '.safetensors')).write_text('already here')
        # The source directory itself may be absent.
        result = self.run_shell(self.BENCH_STUB + 'bench_provision cpu minix-amd-linux')
        self.assertEqual(result.stderr, 'WARNING: id-minix-amd-linux has no local file for '
                                        'missing.safetensors (recorded in DIGESTS.txt).\n')
        self.assertEqual(list(fixtures.glob('.incoming*')), [])

    def test_bench_fixture_names_outside_the_allowlist_are_refused(self):
        self.bench_setup()
        (self.root / 'anchor/ocannl-staging/benchmarks/fixtures/bad name.safetensors').write_text('x\n')
        result = self.run_shell(self.BENCH_STUB + 'bench_provision', False)
        self.assertIn('Refusing anchor fixture name', result.stderr)
        self.assertEqual([p.name for p in (self.root / 'ocannl/benchmarks/fixtures').glob('.incoming*')], [])

    def test_bench_without_the_checkout_skips_link_and_fixtures(self):
        self.bench_setup()
        # Force the venv path to end in ssh: its smoke record must not count as SSH.
        mktemp = ('mktemp() { local d; d=$(command mktemp "$@") || return; '
                  'mv "$d" "${d}ssh"; printf "%s\\n" "${d}ssh"; }; ')
        out = self.run_shell(self.BENCH_STUB + mktemp +
                             'BENCH_CHECKOUT=$PWD/none; bench_provision').stdout
        self.assertTrue(self.calls.of('smoke')[0][1].endswith('ssh'))
        self.assertIn('skipping', out)
        self.assertNotIn('ssh', self.calls.commands())

    def test_bench_foreign_checkout_venv_is_left_with_a_warning(self):
        self.bench_setup()
        (self.root / 'ocannl/benchmarks/.venv').mkdir()
        out = self.run_shell(self.BENCH_STUB + 'bench_provision').stdout
        self.assertIn('WARNING: ' + str(self.root) + '/ocannl/benchmarks/.venv is not a symlink', out)
        self.assertTrue((self.root / 'ocannl/benchmarks/.venv').is_dir())

    def test_bench_dev_headers_installed_with_sudo_else_named(self):
        self.bench_setup()
        (self.root / 'include/Python.h').unlink()
        out = self.run_shell(self.BENCH_STUB + 'bench_provision').stdout
        self.assertEqual(self.calls.of('sudo', 'apt-get'), [])
        self.assertIn('WARNING: No ' + str(self.root) + '/include/Python.h', out)
        self.assertIn('sudo apt-get install -y python3-dev', out)
        out = self.run_shell(self.BENCH_STUB + 'SUDO_N_RC=0 bench_provision').stdout
        self.assertIn(['sudo', 'apt-get', 'install', '-y', 'python3-dev'], self.calls.argvs())
        self.assertNotIn('WARNING', out)

    def test_bench_dev_headers_in_wsl_name_the_interpreter_and_never_sudo(self):
        self.bench_setup()
        (self.root / 'include/Python.h').unlink()
        out = self.run_shell(self.BENCH_STUB + self.WSL_KERNEL + self.INTEROP + 'SUDO_N_RC=0 bench_provision').stdout
        self.assertEqual(self.calls.of('sudo'), [])
        self.assertIn('WARNING: No %s/include/Python.h for the python3 at python3' % self.root, out)
        self.assertIn('wsl.exe -d <distro> -u root -- apt-get install -y python3-dev', out)

    def test_bench_venv_only_refuses_before_any_work(self):
        stub = self.BENCH_STUB + 'uname() { echo Linux; }; '
        self.run_shell(stub + 'bench_venv_only rocm', False)
        self.run_shell(stub + 'bench_venv_only nvidia extra', False)
        self.run_shell(self.BENCH_STUB + 'uname() { echo Darwin; }; bench_venv_only', False)
        self.assertEqual(self.calls.argvs(), [])

    # The box check (ludics-lite#641): origin is a real git repository whose benchmarks/check-box.sh
    # records where it ran from and its arguments, then exits FAKE_CHECK_RC; the box's checkout holds
    # a stale one that must never run. Its --canonical-box answers `id-<name>`, a mapping no real
    # table has, so a --box carrying it was derived from check-box (ludics#768); FAKE_CANON_RC and
    # FAKE_CANON_OUT stand in for an older tip without the flag and for an answer of the wrong shape.
    FAKE_CHECK_BOX = r"""#!/bin/sh
if [ "$1" = --canonical-box ]; then
  printf '%s\n' "$0" "$@" > "$CANON_ARGS"
  [ "${FAKE_CANON_RC:-0}" = 0 ] || { echo "check-box: unknown argument '$1' (see --help)" >&2; exit "$FAKE_CANON_RC"; }
  printf '%s\n' "${FAKE_CANON_OUT-id-$2}"
  exit 0
fi
printf '%s\n' "$0" "$@" > "$CHECK_ARGS"
echo "check-box: stub: ${FAKE_CHECK_RC:-0}"
exit "${FAKE_CHECK_RC:-0}"
"""

    def check_setup(self):
        self.bench_setup()
        origin = self.root / 'origin'
        (origin / 'benchmarks').mkdir(parents=True)
        (origin / 'benchmarks/check-box.sh').write_text(self.FAKE_CHECK_BOX)
        (origin / 'README').write_text('not checked out\n')
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-C']
        subprocess.run(git + [str(origin), 'init', '-q'], check=True)
        subprocess.run(git + [str(origin), 'add', '.'], check=True)
        subprocess.run(git + [str(origin), 'commit', '-q', '-m', 'tip'], check=True)
        self.tip_sha = subprocess.run(['git', '-C', str(origin), 'rev-parse', 'HEAD'], check=True,
                                      capture_output=True, text=True).stdout.strip()
        checkout = self.root / 'ocannl'
        (checkout / 'benchmarks/check-box.sh').write_text('#!/bin/sh\necho stale > "$CHECK_ARGS"\n')
        subprocess.run(['git', '-C', str(checkout), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(checkout), 'remote', 'add', 'origin', 'file://' + str(origin)], check=True)
        return ('export CHECK_ARGS=$PWD/check-args CANON_ARGS=$PWD/canon-args FLEET_LOCAL_BOX=${ENDPOINT-minix-amd-linux}; '
                + self.BENCH_STUB + 'uname() { echo Linux; }; ')

    def check_args(self, name='check-args'):
        path = self.root / name
        return path.read_text().splitlines() if path.exists() else None

    def test_bench_venv_ends_with_check_box_from_origin_tip(self):
        stub = self.check_setup()
        result = self.run_shell(stub + 'bench_venv_only')
        args, canon = self.check_args(), self.check_args('canon-args')
        self.assertEqual(canon, [args[0], '--canonical-box', 'minix-amd-linux'])
        self.assertTrue(args[0].endswith('/ocannl-tip/benchmarks/check-box.sh'), args)
        self.assertEqual(args[1:], ['--box', 'id-minix-amd-linux', '--box-only', '--venv', str(self.root / 'venvs/ocannl-bench'),
                                    '--fixture-dir', str(self.root / 'ocannl/benchmarks/fixtures')])
        self.assertFalse(Path(args[0]).exists(), 'the tip clone outlived the run')
        self.assertIn(self.tip_sha, result.stdout)
        self.assertTrue(result.stdout.endswith('Box check: id-minix-amd-linux READY.\n'), result.stdout)
        commands = self.calls.commands()
        self.assertLess(commands.index('smoke'), commands.index('ssh'))

    def test_bench_check_gap_and_harness_error_set_the_exit_status(self):
        stub = self.check_setup()
        result = self.run_shell(stub + 'FAKE_CHECK_RC=1 bench_venv_only', False)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('Box check: id-minix-amd-linux GAP (exit 3)', result.stdout)
        self.assertTrue((self.root / 'venvs/ocannl-bench').is_symlink(), 'the GAP undid the provisioning')
        result = self.run_shell(stub + 'FAKE_CHECK_RC=2 bench_venv_only', False)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn('Box check NOT RUN (exit 4): check-box.sh exited 2', result.stdout)

    def test_bench_check_not_run_without_an_endpoint_a_store_or_a_tip(self):
        stub = self.check_setup()
        result = self.run_shell('ENDPOINT=; ' + stub + 'bench_venv_only', False)
        self.assertEqual(result.returncode, 4)
        self.assertIn('FLEET_LOCAL_BOX is unset. Copying shared fixtures only.', result.stdout)
        self.assertIn('Box check NOT RUN (exit 4): FLEET_LOCAL_BOX is unset', result.stdout)
        self.assertIsNone(self.check_args())
        self.assertTrue((self.root / 'venvs/ocannl-bench').is_symlink())
        for env, why in [('export FAKE_CANON_RC=2; ', 'check-box.sh --canonical-box minix-amd-linux exited 2 at '),
                         ('export FAKE_CANON_OUT=; ', "check-box.sh --canonical-box minix-amd-linux answered '', not one box name"),
                         ("export FAKE_CANON_OUT='-x'; ", 'check-box.sh --canonical-box minix-amd-linux answered -x, not one box name'),
                         ("export FAKE_CANON_OUT=$'a\\nb'; ", "check-box.sh --canonical-box minix-amd-linux answered $'a\\nb', not one box name"),
                         # Last: it repoints the checkout's origin for the cases after it.
                         ('git -C ocannl remote set-url origin "file://$PWD/nowhere"; ', 'cannot check out benchmarks/check-box.sh')]:
            result = self.run_shell(env + stub + 'bench_venv_only', False)
            self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
            self.assertIn('Box check NOT RUN (exit 4): ' + why, result.stdout)
            self.assertIsNone(self.check_args())
            self.assertTrue((self.root / 'venvs/ocannl-bench').is_symlink())
        result = self.run_shell(stub + 'BENCH_CHECKOUT=$PWD/none; bench_venv_only', False)
        self.assertEqual(result.returncode, 4)
        self.assertIn('no fixture store', result.stdout)

    def test_endpoint_names_exclude_the_local_sentinel(self):
        self.run_shell('admitted valid_endpoint rog-nv-linux; refused valid_endpoint local; '
                       'refused valid_endpoint macbook-air; refused valid_endpoint user@host')

    def test_unknown_option(self):
        result = subprocess.run(['bash', str(SCRIPT), '--bogus'], capture_output=True)
        self.assertEqual(result.returncode, 2)


if __name__ == '__main__':
    unittest.main()
