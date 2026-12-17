'''tools/light_check.py, against a throwaway repository: a commit that adds a
warning is refused, and one that only moves code or keeps an old warning is
not.'''

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest import mock
from venv import EnvBuilder

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK = os.path.join(ROOT, 'tools', 'light_check.py')
SCANNERS = os.path.join(ROOT, 'tools', 'scanners.py')
HOOKS = os.path.join(ROOT, 'tools', 'hooks')

#: Stand-ins for bandit and detect-secrets, run as `python -m bandit` and
#: `python -m detect_secrets` the way tools/scanners.py runs the real ones.
#: Each reports a finding on every line of the files it is given that
#: carries one of its marker words, in the real one's JSON shape and naming
#: files as it does (bandit as given; detect-secrets relative to the -C
#: directory), so a test chooses where a finding falls. They take their
#: settings from fake.json beside them, not from the environment, which the
#: scanners are run without: the detect-secrets one also finds the canary's
#: key unless "no_canary" is set; each logs its arguments and the names in
#: its environment to "log", and exits 2 when "fail" names it.
FAKE_SCANNER = '''\
import json, os, sys
NAME = %r
MARKS = %r
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(here, 'fake.json')) as f:
    config = json.load(f)
if NAME == 'detect_secrets' and not config.get('no_canary'):
    MARKS = MARKS + [('AKIA', 'AWS Access Key')]
args = sys.argv[1:]
if config.get('log'):
    with open(config['log'], 'a') as f:
        f.write(json.dumps({'name': NAME, 'args': args,
                            'env': sorted(os.environ)}) + '\\n')
if config.get('fail') == NAME:
    sys.stderr.write(NAME + ' broke\\n')
    sys.exit(2)
files, root, take = [], os.getcwd(), None
for arg in args:
    if take == '-C':
        root = arg
    if take:
        take = None
    elif arg in ('-f', '-x', '-C', '--exclude-secrets'):
        take = arg
    elif not arg.startswith('-') and os.path.isfile(arg):
        files.append(arg)
found = []
for name in files:
    with open(name, encoding='utf-8') as f:
        for number, line in enumerate(f, 1):
            for mark, severity in MARKS:
                if mark in line:
                    found.append((name, number, mark, severity))
if NAME == 'bandit':
    print(json.dumps({'errors': [], 'results': [
        {'filename': name, 'line_number': number,
         'issue_severity': severity, 'issue_confidence': 'HIGH',
         'test_id': 'B999', 'issue_text': mark + ' here'}
        for name, number, mark, severity in found]}))
else:
    results = {}
    for name, number, mark, severity in found:
        results.setdefault(os.path.relpath(name, root), []).append(
            {'type': severity, 'line_number': number})
    print(json.dumps({'results': results}))
'''

#: The marker words: spelled in pieces, so this file's own lines carry none.
HIGH_MARK = 'HIGH' + 'MARK'
LOW_MARK = 'LOW' + 'MARK'
SECRET_MARK = 'SECRET' + 'MARK'  # pragma: allowlist secret


def fake_scanners(root, **config):
    '''A directory holding the stand-in scanners, to put on PYTHONPATH, set
    as `config` says (see FAKE_SCANNER).'''
    for name, marks in (('bandit', [(HIGH_MARK, 'HIGH'), (LOW_MARK, 'LOW')]),
                        ('detect_secrets', [(SECRET_MARK, 'Fake Key')])):
        os.makedirs(os.path.join(root, name))
        with open(os.path.join(root, name, '__main__.py'), 'w') as f:
            f.write(FAKE_SCANNER % (name, marks))
    set_fakes(root, **config)
    return root


def set_fakes(root, **config):
    '''Rewrite the stand-in scanners' settings.'''
    with open(os.path.join(root, 'fake.json'), 'w') as f:
        json.dump(config, f)


def scanners():
    spec = importlib.util.spec_from_file_location('scanners', SCANNERS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The check refuses every commit without pyflakes, so each test that runs it
# would fail on that alone; they skip where it is not installed, except in
# CI.
NEEDS_PYFLAKES = unittest.skipIf(
    importlib.util.find_spec('pyflakes') is None
    and os.environ.get('CI') != 'true',
    'pyflakes not installed in this venv; [dev] installs it')


#: The shapes the blind-kill check is held to, refused and let through,
#: one line of code each: data, which the check does not judge.
SHAPES = 'tests/testdata/blind_kill_shapes.txt'


def read_shapes():
    '''Each section of SHAPES: a list of lines for "refuse" and "pass", a
    list of blocks of lines for "refuse together" and "pass together".'''
    sections, current, name = {}, None, None
    with open(os.path.join(ROOT, SHAPES), encoding='utf-8') as f:
        for line in f.read().split('\n'):
            if re.fullmatch(r'\[[a-z ]+\]', line):
                name = line[1:-1]
                current = sections[name] = [[]] if 'together' in name else []
            elif name is None or line.startswith('#'):
                continue
            elif 'together' in name:
                if line == '---':
                    current.append([])
                elif line.strip():
                    current[-1].append(line)
            elif line.strip():
                current.append(line)
    return sections


def blind_kill_shapes():
    '''(the lines to refuse, the lines to let through), from SHAPES.'''
    sections = read_shapes()
    return sections['refuse'], sections['pass']

#: A word for the tests to forbid, made up and spelled in pieces so that no
#: tracked file carries it whole; the tree scan below would find it if one
#: did.
PROBE = 'qz' + 'xprobe'


def light_check():
    spec = importlib.util.spec_from_file_location('light_check', CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def forbidden():
    # This clone's own list, read by the check's own function, so the two
    # cannot disagree about the words.
    return light_check().forbidden_words()


# What a walk of a copy skips: what is not the repository's own.
NOT_THE_TREE = {'.git', '.venv', 'venv', '.uv-python', '.scanners', 'build',
                'dist', '__pycache__', '.pytest_cache', 'htmlcov', '.tox'}


def the_tree(root):
    '''Every path the repository at root holds, relative to it: what git
    tracks in a checkout, so nothing a developer keeps beside it is read. A
    red-proof copy is not a checkout: it holds what is tracked and what git
    does not ignore, and is walked, without what is not the repository's
    own.'''
    # Nothing from a surrounding git process, which would point ls-files at
    # another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    try:
        out = subprocess.run(['git', 'ls-files', '-z'], cwd=root, env=env,
                             capture_output=True)
    except FileNotFoundError:
        out = None
    if out is not None and out.returncode == 0 and out.stdout:
        return [os.fsdecode(p) for p in out.stdout.split(b'\0') if p]
    paths = []
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in NOT_THE_TREE
                   and not d.endswith('.egg-info')]
        paths += [os.path.relpath(os.path.join(top, f), root) for f in files]
    return paths


def carrying(root, words):
    '''(path, word) for each word a file under root carries, in its name or
    its content, in any case; and how many files were read.'''
    found, seen = [], 0
    for rel in the_tree(root):
        path = os.path.join(root, rel)
        if os.path.islink(path):
            # A link carries its target, not what the target holds.
            content = os.fsencode(os.readlink(path)).lower()
        elif os.path.isfile(path):
            with open(path, 'rb') as f:
                content = f.read().lower()
        else:
            continue
        seen += 1
        rel = rel.replace(os.sep, '/')
        found += [(rel, w) for w in words
                  if w in rel.lower() or w.encode('utf-8') in content]
    return found, seen


class ForbiddenWordsTest(unittest.TestCase):

    def test_no_file_in_the_tree_carries_a_forbidden_word(self):
        # This clone's words, if it configures any, and the probe, which a
        # clone with none still scans for.
        words = sorted(set(forbidden()) | {PROBE})
        found, seen = carrying(ROOT, words)
        # Positive control: the walk reached the files it is for.
        self.assertGreater(seen, 50, 'the walk read almost nothing')
        self.assertEqual([], found)

    def test_a_checkout_is_read_as_git_tracks_it(self):
        word = PROBE
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            subprocess.run(['git', *args], cwd=root, env=env,
                           capture_output=True, check=True)

        def write(rel, text):
            os.makedirs(os.path.dirname(os.path.join(root, rel)),
                        exist_ok=True)
            with open(os.path.join(root, rel), 'w', newline='\n') as f:
                f.write(text)

        git('init', '-q')
        write('clean.md', 'nothing\n')
        write('docs/deep.md', 'a %s job\n' % word.upper())
        expected = [('docs/deep.md', word)]
        if os.name != 'nt':
            os.symlink('%s-target' % word, os.path.join(root, 'link'))
            expected.append(('link', word))
        git('add', '-A')
        # Beside the checkout, untracked, as a developer's own files are.
        write('env/kept.dat', 'a %s job\n' % word)
        found, seen = carrying(root, [word])
        self.assertEqual(sorted(expected), sorted(found),
                         'an untracked file was read, or a tracked one or a '
                         "link's target was missed")
        # Positive control: outside a checkout the same files are walked,
        # untracked ones too. Moved, not deleted: git leaves its objects
        # read-only, which a plain rmtree cannot delete on Windows, and a
        # TemporaryDirectory's cleanup can.
        aside = tempfile.TemporaryDirectory()
        self.addCleanup(aside.cleanup)
        os.rename(os.path.join(root, '.git'), os.path.join(aside.name, 'git'))
        found, seen = carrying(root, [word])
        self.assertIn(('env/kept.dat', word), found,
                      'the walk outside a checkout missed a file')


class BlindKillTest(unittest.TestCase):

    def test_each_shape_is_judged_as_listed(self):
        judge = light_check().blind_kill
        refuse, allow = blind_kill_shapes()
        # Positive control: the list was read, both halves of it.
        self.assertGreater(len(refuse), 50, 'the shapes to refuse were '
                           'not read')
        self.assertGreater(len(allow), 20, 'the shapes to let through were '
                           'not read')
        for line in refuse:
            with self.subTest(refuse=line):
                self.assertTrue(judge(line), 'a blind kill was let through')
        for line in allow:
            with self.subTest(allow=line):
                self.assertIsNone(judge(line), 'a kill of what the code '
                                  'started was refused')

    def test_each_block_is_judged_as_listed(self):
        lines = light_check().blind_kill_lines
        sections = read_shapes()
        refuse, allow = sections['refuse together'], sections['pass together']
        # Positive control: the blocks were read.
        self.assertGreater(len(refuse), 5, 'the blocks to refuse were not '
                           'read')
        self.assertGreater(len(allow), 3, 'the blocks to let through were '
                           'not read')
        for block in refuse:
            with self.subTest(refuse=block):
                self.assertTrue(lines('\n'.join(block).encode()),
                                'a blind kill was let through')
        for block in allow:
            with self.subTest(allow=block):
                self.assertEqual([], lines('\n'.join(block).encode()),
                                 'a kill of what the code started was '
                                 'refused')

    def test_no_file_in_the_tree_signals_what_it_did_not_start(self):
        # By the check's own function, so the two cannot disagree.
        lines = light_check().blind_kill_lines
        found, seen = [], 0
        for rel in the_tree(ROOT):
            path = os.path.join(ROOT, rel)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            seen += 1
            with open(path, 'rb') as f:
                content = f.read()
            found += [(rel, line) for line in lines(content, rel)]
        # Positive control: the walk reached the files it is for.
        self.assertGreater(seen, 50, 'the walk read almost nothing')
        self.assertEqual([], found)


# It runs a test of the check, which needs pyflakes to mean anything.
@NEEDS_PYFLAKES
class ScratchGitTest(unittest.TestCase):
    '''A scratch repository's git never reaches the one around it.'''

    def decoy(self, root):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            return subprocess.run(['git', *args], cwd=root, env=env,
                                  capture_output=True, check=True)
        git('init', '-q')
        git('config', 'user.name', 'test')
        git('config', 'user.email', 'test@example.invalid')
        with open(os.path.join(root, 'kept.txt'), 'w') as f:
            f.write('kept\n')
        git('add', 'kept.txt')
        git('commit', '-q', '-m', 'decoy')
        return {'GIT_DIR': os.path.join(root, '.git'),
                'GIT_WORK_TREE': root,
                'GIT_INDEX_FILE': os.path.join(root, '.git', 'index')}

    def state(self, root):
        with open(os.path.join(root, '.git', 'index'), 'rb') as f:
            index = f.read()
        with open(os.path.join(root, '.git', 'config'), 'rb') as f:
            index += f.read()
        head = subprocess.run(['git', '-C', root, 'rev-parse', 'HEAD'],
                              env={k: v for k, v in os.environ.items()
                                   if not k.startswith('GIT_')},
                              capture_output=True, text=True).stdout
        return head, index

    def test_a_decoy_repository_named_around_it_is_left_alone(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        decoy = self.decoy(tmp.name)
        before = self.state(tmp.name)
        # A test of the check, run as a hook would run it: with git's
        # variables naming the repository around it.
        case = LightCheckTest('test_a_new_warning_is_refused_and_named')
        with mock.patch.dict(os.environ, decoy):
            result = unittest.TestResult()
            case.run(result)
        self.assertEqual([], result.errors + result.failures,
                         'the test itself failed with the decoy around it')
        self.assertEqual([], result.skipped, 'the test did not run')
        self.assertEqual(1, result.testsRun)
        self.assertEqual(before, self.state(tmp.name),
                         'a scratch repository\'s git reached the decoy')
        # Positive control: the same variables, not removed, do reach it.
        env = dict(os.environ, **decoy)
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                   GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                   GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@example.invalid')
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        subprocess.run(['git', 'commit', '-q', '--allow-empty', '-m', 'x'],
                       cwd=scratch.name, env=env, capture_output=True,
                       check=True)
        self.assertNotEqual(before, self.state(tmp.name),
                            'the decoy could not be reached at all')


class ScannersTest(unittest.TestCase):
    '''tools/scanners.py's judging, on reports given to it: which lines a
    change makes, and which findings on them block.'''

    def setUp(self):
        self.scanners = scanners()

    def test_changed_lines_are_each_hunks_new_side(self):
        # One file's patch. Its content can hold anything: a line that adds
        # "++ x" reads "+++ x", and a form feed is not a line break.
        patch = (b'diff --git i/a.py w/a.py\n'
                 b'--- i/a.py\t\n+++ w/a.py\t\n'
                 b'@@ -1 +1 @@\n-x\n+y\n'
                 b'@@ -5,0 +6,3 @@\n+p\n++++ not a header\n+q\x0cr\n'
                 b'@@ -9,2 +11,0 @@\n-gone\n-gone\n'
                 b'@@ -20 +22 @@ def f():\n-s\n+t\n')
        self.assertEqual({1, 6, 7, 8, 22}, self.scanners.hunk_lines(patch))

    def test_a_high_bandit_finding_blocks_only_on_a_changed_line(self):
        report = {'results': [
            {'filename': './a.py', 'line_number': 2, 'issue_severity': 'HIGH',
             'issue_confidence': 'HIGH', 'test_id': 'B602',
             'issue_text': 'shell'},
            {'filename': './a.py', 'line_number': 3, 'issue_severity': 'HIGH',
             'issue_confidence': 'HIGH', 'test_id': 'B602',
             'issue_text': 'shell'},
            {'filename': 'a.py', 'line_number': 2,
             'issue_severity': 'MEDIUM', 'issue_confidence': 'LOW',
             'test_id': 'B108', 'issue_text': 'tmp'}]}
        found = self.scanners.bandit_findings(
            report, {'a.py': {2}}, os.path.normpath)
        self.assertEqual([('a.py', 2, True), ('a.py', 3, False),
                          ('a.py', 2, False)],
                         [(f.path, f.line, f.blocking) for f in found])
        self.assertIn('B602 (high severity, high confidence)', found[0].text)

    def test_any_secret_on_a_changed_line_blocks(self):
        report = {'results': {'docs/x.rst': [
            {'type': 'Secret Keyword', 'line_number': 4},
            {'type': 'Secret Keyword', 'line_number': 9}]}}
        found = self.scanners.secret_findings(
            report, {'docs/x.rst': {4}}, lambda name: name)
        self.assertEqual([('docs/x.rst', 4, True), ('docs/x.rst', 9, False)],
                         [(f.path, f.line, f.blocking) for f in found])

    def test_a_placeholder_is_not_a_secret_and_a_key_is(self):
        placeholder = re.compile(self.scanners.PLACEHOLDER)
        for value in ('APP_SECRET', 'YOUR_API_KEY', 'APIKEY', 'XXXXXX'):
            self.assertTrue(placeholder.match(value), value)
        # The access key id AWS's documentation uses as its example, and
        # the same with no digit in it: keys, so never placeholders.
        keys = ('AKIAIOSFODNN7EXAMPLE',  # pragma: allowlist secret
                'AKIAIOSFODNNXEXAMPLE')  # pragma: allowlist secret
        for value in keys + ('hunter2', '0x5EC07', 'Some_Real_Value'):
            self.assertFalse(placeholder.match(value), value)

    def test_the_scanners_environment_is_built_from_nothing(self):
        hook = {'PATH': '/bin', 'HOME': '/home/x', 'PYTHONPATH': '/evil',
                'HTTPS_PROXY': 'http://proxy.invalid:1', 'GITHUB_TOKEN': 'x',
                'PYTHONUTF8': '0'}
        with mock.patch.dict(os.environ, hook, clear=True):
            env = self.scanners.scanner_environment()
        self.assertEqual({'PATH': '/bin', 'HOME': '/home/x',
                          'PYTHONUTF8': '1'}, env)
        # The stand-ins' directory is the one module path ever given.
        hook[self.scanners.PATH_VARIABLE] = '/fakes'
        with mock.patch.dict(os.environ, hook, clear=True):
            env = self.scanners.scanner_environment()
        self.assertEqual('/fakes', env['PYTHONPATH'])
        self.assertNotIn('HTTPS_PROXY', env)

    def test_a_lock_file_is_not_scanned_for_secrets(self):
        not_secrets = self.scanners.NOT_SECRETS
        self.assertTrue(not_secrets.search('tools/scanners.lock'))
        self.assertTrue(not_secrets.search('requirements.lock'))
        self.assertFalse(not_secrets.search('tools/scanners.py'))
        self.assertFalse(not_secrets.search('docs/lock.rst'))

    def test_a_missing_scanner_fails_and_says_how_to_install(self):
        with mock.patch.dict(os.environ, {
                self.scanners.PYTHON_VARIABLE: os.path.join(
                    tempfile.gettempdir(), 'no-such-dir', 'python')}):
            messages = self.scanners.messages(
                ({'a.py': {1}}, lambda path: b'x = 1\n'))
        self.assertEqual(1, len(messages))
        message, blocks = messages[0]
        self.assertTrue(blocks, 'a missing scanner passed')
        self.assertIn('python tools/scanners.py --install', message)

    def test_a_scanner_that_breaks_fails(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fakes = fake_scanners(os.path.join(tmp.name, 'fakes'),
                              fail='detect_secrets')
        with mock.patch.dict(os.environ, {
                self.scanners.PYTHON_VARIABLE: sys.executable,
                self.scanners.PATH_VARIABLE: fakes}):
            messages = self.scanners.messages(
                ({'a.py': {1}}, lambda path: b'x = 1\n'))
        self.assertEqual(1, len(messages))
        message, blocks = messages[0]
        self.assertTrue(blocks, 'a broken scanner passed')
        self.assertIn('detect_secrets exited 2', message)

    def test_findings_off_the_change_are_counted_not_judged(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fakes = fake_scanners(os.path.join(tmp.name, 'fakes'))
        text = ('x = 1  # %s\ny = 2  # %s\nz = 3  # %s\n'
                % (HIGH_MARK, LOW_MARK, SECRET_MARK)).encode()
        with mock.patch.dict(os.environ, {
                self.scanners.PYTHON_VARIABLE: sys.executable,
                self.scanners.PATH_VARIABLE: fakes}):
            messages = self.scanners.messages(
                ({'pkg/a.py': {2}}, lambda path: text))
        self.assertEqual(
            [('pkg/a.py:2: bandit B999 (low severity, high confidence): '
              '%s here (reported, not blocking)' % LOW_MARK, False),
             ('the security scanners found 2 more on lines this change '
              'leaves alone; not judged', False)], messages)


class HooksTest(unittest.TestCase):
    '''The hooks as files, which needs no pyflakes to read.'''

    def test_both_hooks_run_the_check(self):
        for hook in ('pre-commit', 'pre-merge-commit'):
            with open(os.path.join(HOOKS, hook)) as f:
                self.assertIn('tools/light_check.py', f.read(), hook)
            self.assertTrue(os.access(os.path.join(HOOKS, hook), os.X_OK),
                            '%s is not executable' % hook)


# The check refuses every commit without pyflakes, so each of these would
# fail on that alone. [dev] installs it, and a check that it does keeps
# this skip from hiding anything where the suite is meant to run. In CI,
# which sets CI=true, nothing skips: there a missing pyflakes fails.
@NEEDS_PYFLAKES
class LightCheckTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Nothing from a surrounding git process: run inside a hook, git
        # exports GIT_INDEX_FILE and friends, and they would point these
        # commands at the outer repository.
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM='1')
        # The check fails without its security scanners, so every test here
        # runs it with the stand-ins, which find nothing a test's file does
        # not ask them to; the real scanners are never installed for a test.
        self.scanners_log = os.path.join(self.tmp.name, 'scanners.log')
        self.fakes = fake_scanners(os.path.join(self.tmp.name, 'fakes'),
                                   log=self.scanners_log)
        self.env.update(LIGHTCHECK_SCANNER_PYTHON=sys.executable,
                        LIGHTCHECK_SCANNER_PATH=self.fakes)
        self.repo = os.path.join(self.tmp.name, 'repo')
        os.makedirs(self.repo)
        self.git('init', '-q')
        self.git('config', 'user.name', 'test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', '--add', 'lightcheck.forbidden', PROBE)
        self.write('mod.py', 'import os\n\n\ndef f():\n    return 1\n')
        self.git('add', 'mod.py')
        self.git('commit', '-q', '-m', 'start')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repo, env=self.env,
                              capture_output=True, check=True)

    def write(self, name, text):
        # LF on every platform: written in text mode on Windows, each line
        # ends in CRLF, which `git diff --check` reports as trailing
        # whitespace.
        with open(os.path.join(self.repo, name), 'w', newline='\n') as f:
            f.write(text)

    def check(self):
        out = subprocess.run([sys.executable, CHECK], cwd=self.repo,
                             env=self.env, capture_output=True, text=True)
        return out.returncode, out.stdout

    def stage(self, name, text):
        self.write(name, text)
        self.git('add', name)

    #: A changelog as two releases left it: 1.0.0 tagged first, then 1.1.0.
    LOG_1_0 = '# Changelog\n\n---\n\n## 1.0.0\n\nOne.\nTwo.\nThree.\n'
    LOG_1_1 = ('# Changelog\n\n---\n\n## 1.1.0\n\nNew.\n\n'
               '## 1.0.0\n\nOne.\nTwo.\nThree.\n')

    def released(self):
        '''Two tagged releases, v1.0.0 and v1.1.0, of LOG_1_0 and LOG_1_1.'''
        self.stage('CHANGELOG.md', self.LOG_1_0)
        self.git('commit', '-q', '-m', '1.0.0')
        self.git('tag', 'v1.0.0')
        self.stage('CHANGELOG.md', self.LOG_1_1)
        self.git('commit', '-q', '-m', '1.1.0')
        self.git('tag', 'v1.1.0')

    def test_a_released_changelog_section_stays_as_it_shipped(self):
        self.released()
        self.stage('CHANGELOG.md', self.LOG_1_1.replace('Two.', 'Two, mended.'))
        code, out = self.check()
        self.assertEqual(1, code, 'an edit of a released section was let '
                         'through: ' + out)
        self.assertIn("CHANGELOG.md:12: the released 1.0.0 section differs "
                      "from its text at v1.0.0: 'Two, mended.'", out)
        # Positive control: a new Unreleased section, a correction under it,
        # and an untagged version's section are all free.
        self.stage('CHANGELOG.md', self.LOG_1_1.replace(
                '---\n\n', "---\n\n## Unreleased\n\nCorrected: v1.0.0's "
                'second line.\n\n## 1.2.0\n\nNot tagged yet.\n\n'))
        code, out = self.check()
        self.assertEqual(0, code, 'an Unreleased or untagged section was '
                         'refused: ' + out)

    def test_a_released_section_may_match_the_newest_tag(self):
        # A deletion an earlier release made, and its notes recorded, is in
        # the newest tag: the section is held to that text, not re-refused.
        self.stage('CHANGELOG.md', self.LOG_1_0)
        self.git('commit', '-q', '-m', '1.0.0')
        self.git('tag', 'v1.0.0')
        self.stage('CHANGELOG.md', self.LOG_1_1.replace('Two.\n', ''))
        self.git('commit', '-q', '-m', '1.1.0')
        self.git('tag', 'v1.1.0')
        self.stage('CHANGELOG.md', self.LOG_1_1.replace('Two.\n', '').replace(
                'New.', 'New, and more.'))
        code, out = self.check()
        self.assertEqual(1, code, 'an edit of the newest release was let '
                         'through: ' + out)
        self.assertIn('the released 1.1.0 section differs', out)
        self.assertNotIn('1.0.0', out, 'a section matching the newest tag '
                         'was refused')

    def test_a_deletion_passes_only_with_its_reason(self):
        self.released()
        removed = self.LOG_1_1.replace('Two.\n', '')
        noted = removed.replace('---\n\n', "---\n\n## Unreleased\n\nRemoved "
                                "from v1.0.0's notes: a private detail.\n\n")
        for log, passes, why in (
                (removed, False, 'a deletion with no reason passed'),
                (noted, True, 'a deletion with its reason was refused'),
                (noted.replace('Three.', 'Three, changed.'), False,
                 'a changed line passed as a deletion'),
                (noted.replace('Three.', 'Three.\nFour.'), False,
                 'an added line passed as a deletion')):
            with self.subTest(why=why):
                self.stage('CHANGELOG.md', log)
                code, out = self.check()
                self.assertEqual(0 if passes else 1, code, why + ': ' + out)

    def test_a_new_warning_is_refused_and_named(self):
        self.stage('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a new warning was let through: ' + out)
        self.assertIn("mod.py: 'sys' imported but unused", out)
        self.assertNotIn("'os'", out, 'a warning HEAD already had was blamed')

    def test_a_warning_moved_or_kept_is_not_new(self):
        self.stage('mod.py', '\n\nimport os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, 'an old warning was blamed on this commit: '
                         + out)

    def test_a_new_file_is_checked_whole(self):
        self.stage('new.py', 'def g():\n    return undefined_name\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a new file was not checked: ' + out)
        self.assertIn("new.py: undefined name 'undefined_name'", out)

    def test_a_file_that_does_not_parse_is_refused(self):
        self.stage('mod.py', 'def f(:\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a file that does not parse was let '
                         'through: ' + out)
        self.assertIn('mod.py: syntax error', out)

    def test_a_forbidden_word_is_refused_and_named(self):
        word = PROBE
        cases = [('notes.md', 'a %s job\n' % word),
                 ('mod.py', 'import os\n\n\ndef f():\n    return %r\n'
                  % (word.upper() + '_CORES')),
                 ('notes-%s.txt' % word, 'nothing\n'),
                 (word.upper() + '.TXT', 'nothing\n')]
        if os.name != 'nt':
            # A name git could read as a stage number: ':0:x' is not ':x'.
            cases.append(('0:notes.md', 'a %s job\n' % word))
        for name, text in cases:
            with self.subTest(name=name):
                self.stage(name, text)
                code, out = self.check()
                self.assertEqual(1, code, 'a file carrying a forbidden word '
                                 'was let through: ' + out)
                self.assertIn('%s: carries %r' % (name, word), out)
                self.git('reset', '-q', '--hard')
        # Positive control: the same files without the word are let through.
        self.stage('notes.md', 'a job\n')
        code, out = self.check()
        self.assertEqual(0, code, out)

    def test_a_blind_kill_is_refused_and_named(self):
        # Every shape to refuse, one per line, in a file of their own: each
        # line is named. The list's own path is not judged, so they are
        # staged under another.
        refuse, allow = blind_kill_shapes()
        self.stage('shapes.txt', ''.join(line + '\n' for line in refuse))
        code, out = self.check()
        self.assertEqual(1, code, 'a blind kill was let through: ' + out)
        named = sorted(int(n) for n in re.findall(
            r'^light check: shapes\.txt:(\d+): signals a process', out,
            re.M))
        self.assertEqual(list(range(1, len(refuse) + 1)), named,
                         'a blind kill was let through, or another line '
                         'was blamed: ' + out)
        self.git('reset', '-q', '--hard')
        # Positive control: every shape to let through, together, is.
        self.stage('shapes.txt', ''.join(line + '\n' for line in allow))
        code, out = self.check()
        self.assertEqual(0, code, out)

    def test_the_list_of_shapes_is_not_judged_at_its_own_path(self):
        refuse, _ = blind_kill_shapes()
        content = ''.join(line + '\n' for line in refuse).encode()
        lines = light_check().blind_kill_lines
        self.assertEqual([], lines(content, SHAPES))
        # Positive control: the same lines anywhere else are judged.
        self.assertEqual(len(refuse), len(lines(content, 'other.txt')))

    @unittest.skipIf(os.name == 'nt',
                     "a file name cannot hold ':' on Windows")
    def test_a_python_file_named_like_a_stage_is_checked(self):
        # ':0:x' is not ':x': read as the latter, '0:bad.py' would be stage 0
        # of 'bad.py', which does not exist, and pass unread.
        self.stage('0:bad.py', 'def f(:\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a file named like a stage went unchecked: '
                         + out)
        self.assertIn('0:bad.py: syntax error', out)

    def test_a_word_configured_in_any_case_is_forbidden(self):
        # The list is read in lower case, as names and contents are.
        self.git('config', '--unset-all', 'lightcheck.forbidden')
        self.git('config', '--add', 'lightcheck.forbidden', PROBE.upper())
        self.stage('notes.md', 'a %s job\n' % PROBE)
        code, out = self.check()
        self.assertEqual(1, code, 'a word configured in upper case forbade '
                         'nothing: ' + out)
        self.assertIn('notes.md: carries %r' % PROBE, out)

    def test_a_forbidden_word_already_at_head_still_fails(self):
        # The whole file is read, not the lines a change adds: a commit
        # touching a file that carries the word carries it again.
        word = PROBE
        self.stage('notes.md', 'a %s job\nfirst\n' % word)
        self.git('commit', '-q', '-m', 'carries it')
        self.stage('notes.md', 'a %s job\nsecond\n' % word)
        code, out = self.check()
        self.assertEqual(1, code, 'a word already at HEAD was let through '
                         'again: ' + out)
        self.assertIn('notes.md: carries', out)

    def changed_set_checkout(self):
        # Two entries, one per test file, in the checkout's own index.
        os.makedirs(os.path.join(self.repo, 'tools'))
        self.stage('tools/redproof_cases.py', self.entries('a/one', 'b/two'))
        os.makedirs(os.path.join(self.repo, 'tests'))
        self.stage('tests/a_test.py', 'def test_a():\n    pass\n')
        self.stage('tests/b_test.py', 'def test_b():\n    pass\n')
        self.git('commit', '-q', '-m', 'entries')

    @staticmethod
    def entries(a, b):
        return ('class Case:\n'
                '    def __init__(self, name, test):\n'
                '        self.name, self.path, self.test = name, "x.py", test\n'
                'CASES = [Case(%r, "tests/a_test.py::T::t"),\n'
                '         Case(%r, "tests/b_test.py::T::t")]\n' % (a, b))

    def test_a_changed_test_file_names_its_entries(self):
        self.changed_set_checkout()
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertNotIn('red-proof', out, 'a commit with no test change '
                         'named entries')

        self.stage('tests/a_test.py', 'def test_a():\n    return\n')
        code, out = self.check()
        self.assertEqual(0, code, 'naming the changed set failed the '
                         'commit: ' + out)
        self.assertIn('1 red-proof entry reaches a file this commit '
                      'changes', out, out)
        self.assertIn('light check:   a/one\n', out)
        self.assertNotIn('b/two', out, 'an entry whose test is unchanged '
                         'was named')

    def test_a_moved_test_file_names_the_entries_of_its_old_name(self):
        self.changed_set_checkout()
        self.git('mv', 'tests/b_test.py', 'tests/c_test.py')
        code, out = self.check()
        self.assertIn('light check:   b/two\n', out,
                      'a moved test file did not name its entries')

    def test_the_entries_named_are_the_index_s(self):
        self.changed_set_checkout()
        self.stage('tests/a_test.py', 'def test_a():\n    return\n')
        self.write('tools/redproof_cases.py',
                   self.entries('a/not-staged', 'b/two'))
        code, out = self.check()
        self.assertIn('light check:   a/one\n', out,
                      'the entries named were not the index\'s')
        self.assertNotIn('not-staged', out)

    def test_entries_that_cannot_be_read_do_not_refuse_the_commit(self):
        self.changed_set_checkout()
        self.stage('tools/redproof_cases.py', 'raise ValueError("bad")\n')
        self.stage('tests/a_test.py', 'def test_a():\n    return\n')
        code, out = self.check()
        self.assertEqual(0, code, 'entries that could not be read refused '
                         'the commit: ' + out)
        self.assertIn('could not name the red-proof entries', out, out)
        self.assertIn('ValueError: bad', out)

    def test_entries_that_exit_do_not_decide_the_check(self):
        self.changed_set_checkout()
        self.stage('tools/redproof_cases.py', 'import sys\nsys.exit(0)\n')
        self.stage('tests/a_test.py', 'def test_a():\n    return\n')
        self.stage('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        code, out = self.check()
        self.assertEqual(1, code, 'entries that exited let a new warning '
                         'through: ' + out)
        self.assertIn("mod.py: 'sys' imported but unused", out)
        self.assertIn('could not name the red-proof entries', out, out)

    def test_a_checkout_without_entries_names_none(self):
        # A checkout with the tool but no entries in its index: nothing to
        # name, and nothing to say about it.
        os.makedirs(os.path.join(self.repo, 'tests'))
        self.stage('tests/a_test.py', 'def test_a():\n    pass\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertNotIn('red-proof', out, 'a checkout with no entries said '
                         'something about them')
        # And with entries, the same change names them.
        os.makedirs(os.path.join(self.repo, 'tools'))
        self.stage('tools/redproof_cases.py', self.entries('a/one', 'b/two'))
        code, out = self.check()
        self.assertIn('light check:   a/one\n', out)

    def test_a_staged_helper_named_like_a_test_is_a_helper(self):
        # Judged by what the index holds, which defines no test, not the
        # working tree, which does.
        self.changed_set_checkout()
        self.stage('tests/test_helpers.py', 'def helper():\n    pass\n')
        self.write('tests/test_helpers.py', 'def test_x():\n    pass\n')
        code, out = self.check()
        self.assertIn('this commit changes a shared test helper '
                      '(tests/test_helpers.py)', out,
                      'a staged helper named like a test was taken for a '
                      'test: ' + out)

    def test_the_tests_a_commit_reaches_are_named_from_the_map(self):
        os.makedirs(os.path.join(self.repo, 'tools'))
        os.makedirs(os.path.join(self.repo, 'tests'))
        for name in ('a', 'b'):
            self.stage('tests/%s_test.py' % name,
                       'def test_%s():\n    pass\n' % name)
        self.stage('tools/reads.json', json.dumps({
            'tests/a_test.py': ['tests/a_test.py', 'mod.py'],
            'tests/b_test.py': ['tests/b_test.py']}))
        self.git('commit', '-q', '-m', 'map')
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertIn('1 touched sentinel (a test module that reads a file '
                      'this commit changes); run it before the change '
                      'merges: python -m pytest tests/a_test.py\n', out,
                      'the tests a commit reaches were not named: ' + out)
        self.assertNotIn('tests/b_test.py', out)

    def test_a_map_that_is_not_a_map_says_so(self):
        os.makedirs(os.path.join(self.repo, 'tools'))
        for shape, text in (('cut short', '{"tests/a_test.py": ['),
                            ('a list', '[]')):
            with self.subTest(shape=shape):
                self.stage('tools/reads.json', text)
                self.stage('mod.py', 'import os\n\n\ndef f():\n'
                           '    return %d\n' % len(text))
                code, out = self.check()
                self.assertEqual(0, code, out)
                self.assertIn('tools/reads.json is missing from the index '
                              'or is not a map, so no tests were named', out,
                              'a broken map named nothing, silently: ' + out)

    def test_a_deleted_test_module_is_not_named(self):
        os.makedirs(os.path.join(self.repo, 'tools'))
        os.makedirs(os.path.join(self.repo, 'tests'))
        self.stage('tests/a_test.py', 'def test_a():\n    pass\n')
        self.stage('tools/reads.json', json.dumps({
            'tests/a_test.py': ['tests/a_test.py', 'mod.py']}))
        self.git('commit', '-q', '-m', 'map')
        self.git('rm', '-q', 'tests/a_test.py')
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertNotIn('python -m pytest tests/a_test.py', out,
                         'a test module the commit deletes was named to run')

    def test_a_changed_test_helper_says_the_set_is_release_sized(self):
        self.changed_set_checkout()
        self.stage('tests/utils.py', '# shared\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertIn('this commit changes a shared test helper '
                      '(tests/utils.py)', out, out)
        self.assertIn('release-sized', out)

    def test_whitespace_errors_are_refused(self):
        self.stage('notes.txt', 'trailing   \n')
        code, out = self.check()
        self.assertEqual(1, code, 'a whitespace error was let through: ' + out)
        self.assertIn('trailing whitespace', out)

    def test_the_index_is_checked_not_the_working_tree(self):
        self.stage('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        # Fixed on disk but not staged: the commit would still carry it.
        self.write('mod.py', 'import os\n\n\ndef f():\n    return 1\n')
        code, out = self.check()
        self.assertEqual(1, code, 'the working tree was checked instead of '
                         'the index: ' + out)
        self.assertIn("'sys' imported but unused", out)

    def test_a_renamed_file_keeps_its_old_warnings(self):
        self.git('mv', 'mod.py', 'renamed.py')
        code, out = self.check()
        self.assertEqual(0, code, 'a rename was blamed for the warnings the '
                         'file already had: ' + out)
        # The positive control: a rename that adds one is still caught.
        self.write('renamed.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        self.git('add', 'renamed.py')
        code, out = self.check()
        self.assertEqual(1, code, out)
        self.assertIn("'sys' imported but unused", out)

    def test_bytes_that_are_not_utf8_do_not_parse(self):
        with open(os.path.join(self.repo, 'mod.py'), 'wb') as f:
            f.write(b'x = "caf\xe9"\n')
        self.git('add', 'mod.py')
        code, out = self.check()
        self.assertEqual(1, code, 'a file Python cannot decode was let '
                         'through: ' + out)
        self.assertIn('syntax error', out)

    def test_code_that_parses_but_does_not_compile_is_refused(self):
        # pyflakes parses; the compiler refuses this, and so would import.
        self.stage('mod.py', 'import os\n\n\ndef f():\n    await os.g()\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a file Python cannot compile was let '
                         'through: ' + out)
        self.assertIn("'await' outside async function", out)

    def test_a_syntax_error_already_at_head_still_fails(self):
        self.write('broken.py', 'def f(:\n')
        self.git('add', 'broken.py')
        self.git('commit', '-q', '--no-verify', '-m', 'broken')
        self.stage('broken.py', 'def f(:\n\n# edited\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a file that still does not parse was let '
                         'through: ' + out)
        self.assertIn('broken.py: syntax error', out)

    def test_a_warning_that_names_a_line_is_the_same_when_moved(self):
        self.stage('dup.py', 'import os\nimport os\n')
        self.git('commit', '-q', '--no-verify', '-m', 'dup')
        self.stage('dup.py', '# a line above it\nimport os\nimport os\n')
        code, out = self.check()
        self.assertEqual(0, code, 'a warning naming a line was blamed on the '
                         'edit that moved it: ' + out)

    @unittest.skipIf(os.name == 'nt', 'a symlink on Windows needs a '
                     'privilege and core.symlinks, which these repos turn off')
    def test_a_symlink_replaced_by_a_file_is_checked(self):
        os.symlink('mod.py', os.path.join(self.repo, 'link.py'))
        self.git('add', 'link.py')
        self.git('commit', '-q', '--no-verify', '-m', 'link')
        os.remove(os.path.join(self.repo, 'link.py'))
        self.stage('link.py', 'import sys\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a file that was a symlink went unchecked: '
                         + out)
        self.assertIn("'sys' imported but unused", out)

    @unittest.skipIf(os.name == 'nt', 'a symlink on Windows needs a '
                     'privilege and core.symlinks, which these repos turn off')
    def test_a_symlink_is_not_checked_as_code(self):
        os.symlink('mod.py', os.path.join(self.repo, 'link.py'))
        self.git('add', 'link.py')
        code, out = self.check()
        self.assertEqual(0, code, 'a symlink was checked as code: ' + out)

    def test_a_warning_only_in_the_working_tree_is_not_the_commits(self):
        # The other direction from the test above: staged clean, dirty on
        # disk. The commit carries the clean one.
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        self.write('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, 'the working tree was checked instead of '
                         'the index: ' + out)

    def hook_checkout(self):
        # The hooks as git runs them, from a checkout's tools/.
        os.makedirs(os.path.join(self.repo, 'tools', 'hooks'))
        for name in ['light_check.py', 'scanners.py'] + [
                'hooks/' + h for h in os.listdir(HOOKS)]:
            shutil.copy2(os.path.join(ROOT, 'tools', name),
                         os.path.join(self.repo, 'tools', name))
        # Empty, so a hook that misses every stand-in fails by name.
        self.ran = os.path.join(self.repo, '.git', 'interpreters')
        open(self.ran, 'w').close()

    def stand_in(self, where, label):
        # A virtualenv, laid out as this platform lays one out (bin/python;
        # Scripts\python.exe on Windows), under the name a hook looks for.
        # Its interpreter notes each time it is the one that ran, and finds
        # this test's pyflakes: a hook that missed it would find another
        # python3, which may have pyflakes too and pass the same way.
        # Imported here, not at the top, so an environment without pyflakes
        # still collects the rest of the suite.
        import pyflakes
        EnvBuilder(symlinks=os.name != 'nt').create(where)
        site = sysconfig.get_path(
            'purelib', 'nt' if os.name == 'nt' else 'posix_prefix',
            vars={'base': where, 'platbase': where})
        with open(os.path.join(site, 'stand_in.pth'), 'w') as f:
            f.write('import sys; f = open(%r, "a"); f.write(%r); f.close()'
                    '\n%s\n' % (
                self.ran, label + '\n',
                os.path.dirname(os.path.dirname(pyflakes.__file__))))

    def last_ran(self):
        with open(self.ran) as f:
            ran = f.read().split()
        return ran[-1] if ran else None

    def test_each_hook_takes_the_interpreter_it_names(self):
        # The last one present wins: venv, then .venv at the checkout's root,
        # then the active virtualenv.
        self.hook_checkout()
        active = tempfile.TemporaryDirectory()
        self.addCleanup(active.cleanup)
        env = dict(self.env)
        env.pop('VIRTUAL_ENV', None)
        for hook in sorted(os.listdir(HOOKS)):
            for name in ('venv', '.venv'):
                shutil.rmtree(os.path.join(self.repo, name),
                              ignore_errors=True)
            steps = (('venv', os.path.join(self.repo, 'venv'), None),
                     ('.venv', os.path.join(self.repo, '.venv'), None),
                     ('active', active.name, active.name))
            for label, where, venv in steps:
                with self.subTest(hook=hook, interpreter=label):
                    self.stand_in(where, label)
                    if venv:
                        env['VIRTUAL_ENV'] = venv
                    # The hook itself; on Windows, through git, since only
                    # git starts its own sh there (`git hook run`, git 2.36
                    # or later).
                    run = ([os.path.join(self.repo, 'tools', 'hooks', hook)]
                           if os.name != 'nt' else
                           ['git', '-c', 'core.hooksPath=tools/hooks',
                            'hook', 'run', hook])
                    out = subprocess.run(run, cwd=self.repo, env=env,
                                         capture_output=True, text=True)
                    self.assertEqual(0, out.returncode,
                                     out.stdout + out.stderr)
                    self.assertEqual(label, self.last_ran(),
                                     '%s ran another interpreter' % hook)
            env.pop('VIRTUAL_ENV', None)

    def test_a_commit_of_named_paths_is_judged_on_its_own_index(self):
        # `git commit -- PATH` commits PATH as the working tree has it,
        # through an index of its own that git names to the hook: the
        # check must read that one, not the clone's.
        self.hook_checkout()
        venv = tempfile.TemporaryDirectory()
        self.addCleanup(venv.cleanup)
        self.stand_in(venv.name, 'active')
        self.env['VIRTUAL_ENV'] = venv.name
        self.git('config', 'core.hooksPath', 'tools/hooks')
        head = self.git('rev-parse', 'HEAD').stdout

        def commit(*paths):
            out = subprocess.run(['git', 'commit', '-q', '-m', 'x', '--',
                                  *paths], cwd=self.repo, env=self.env,
                                 capture_output=True, text=True)
            return out.returncode, out.stdout + out.stderr

        # Clean in the clone's index, a warning in the working tree.
        self.write('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        code, out = commit('mod.py')
        self.assertNotEqual(0, code, 'a commit of a named path was judged '
                            "on the clone's index: " + out)
        self.assertIn("mod.py: 'sys' imported but unused", out)
        self.assertEqual(head, self.git('rev-parse', 'HEAD').stdout)
        # Positive control: a warning staged only in the clone's index is
        # not in a commit that names another path, which goes through.
        self.write('mod.py', 'import os\n\n\ndef f():\n    return 1\n')
        self.stage('other.py', 'import sys\n')
        self.write('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = commit('mod.py')
        self.assertEqual(0, code, 'a warning outside the commit was blamed '
                         'on it: ' + out)

    def test_a_commit_or_merge_through_the_hooks_is_refused_and_named(self):
        # Through git itself: the check's answer is the commit's or the
        # merge's, refusing one that adds a warning and letting a clean one
        # through.
        self.hook_checkout()
        venv = tempfile.TemporaryDirectory()
        self.addCleanup(venv.cleanup)
        self.stand_in(venv.name, 'active')
        self.env['VIRTUAL_ENV'] = venv.name

        # Two side branches, one adding a warning, committed before the
        # hooks are on.
        for branch, text in (('side', 'import sys\n'),
                             ('clean', 'def g():\n    return 4\n')):
            self.git('checkout', '-q', '-b', branch)
            self.stage(branch + '.py', text)
            self.git('commit', '-q', '-m', branch)
            self.git('checkout', '-q', '-')
        self.stage('other.py', 'def h():\n    return 3\n')
        self.git('commit', '-q', '-m', 'other')
        self.git('config', 'core.hooksPath', 'tools/hooks')
        head = self.git('rev-parse', 'HEAD').stdout

        def run(*args):
            out = subprocess.run(['git', *args], cwd=self.repo, env=self.env,
                                 capture_output=True, text=True)
            return out.returncode, out.stdout + out.stderr

        self.stage('mod.py', 'import os\nimport sys\n\n\ndef f():\n'
                   '    return 1\n')
        code, out = run('commit', '-q', '-m', 'warning')
        self.assertNotEqual(0, code, 'pre-commit let a warning through: '
                            + out)
        self.assertIn("mod.py: 'sys' imported but unused", out)
        self.assertEqual(head, self.git('rev-parse', 'HEAD').stdout)
        self.assertEqual('active', self.last_ran())

        # A clean commit goes through: the refusal above was the check's,
        # not a hook that refuses everything.
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = run('commit', '-q', '-m', 'clean')
        self.assertEqual(0, code, 'pre-commit refused a clean commit: ' + out)
        head = self.git('rev-parse', 'HEAD').stdout

        code, out = run('merge', '-q', '--no-ff', '-m', 'merge', 'side')
        self.assertNotEqual(0, code, 'pre-merge-commit let a warning '
                            'through: ' + out)
        self.assertIn("side.py: 'sys' imported but unused", out)
        self.assertEqual(head, self.git('rev-parse', 'HEAD').stdout)
        open(self.ran, 'w').close()
        self.git('merge', '--abort')

        # And a clean merge goes through, by way of the same hook.
        code, out = run('merge', '-q', '--no-ff', '-m', 'merge', 'clean')
        self.assertEqual(0, code, 'pre-merge-commit refused a clean merge: '
                         + out)
        self.assertEqual('active', self.last_ran())

    def runs(self):
        '''Each scanner run: {"name", "args", "env": the names in its
        environment}.'''
        if not os.path.exists(self.scanners_log):
            return []
        with open(self.scanners_log) as f:
            return [json.loads(line) for line in f]

    def scanned(self):
        '''Each scanner run, as [name, its arguments].'''
        return [[run['name']] + run['args'] for run in self.runs()]

    def test_the_scanners_run_without_the_hooks_environment(self):
        # Neither a proxy, a token nor a module path a contributor exports
        # reaches a scanner: only what an interpreter needs to start.
        # (Not PYTHONHOME: the hook's own interpreter would not start.)
        self.env.update(HTTPS_PROXY='http://proxy.invalid:1',
                        HTTP_PROXY='http://proxy.invalid:1',
                        GITHUB_TOKEN='x', PYTHONSTARTUP='/x.py',
                        REQUESTS_CA_BUNDLE='/x.pem')
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(0, code, out)
        runs = self.runs()
        self.assertEqual(['bandit', 'detect_secrets'],
                         sorted(run['name'] for run in runs))
        allowed = set(scanners().SCANNER_ENVIRONMENT) | {
            'PYTHONUTF8', 'PYTHONPATH'}
        for run in runs:
            # An interpreter may set a few of its own on starting: macOS's
            # text encoding, locale coercion's LC_CTYPE, and a Windows venv
            # launcher's note of where it was started from.
            extra = set(run['env']) - allowed - {'__CF_USER_TEXT_ENCODING',
                                                 'LC_CTYPE',
                                                 '__PYVENV_LAUNCHER__'}
            self.assertEqual(set(), extra, run['name'])
            self.assertIn('PYTHONUTF8', run['env'])

    def test_a_high_finding_on_a_staged_line_is_refused(self):
        self.stage('mod.py', 'import os\n\n\ndef f():\n'
                   '    return 1  # %s\n' % HIGH_MARK)
        code, out = self.check()
        self.assertEqual(1, code, 'a HIGH finding on a staged line was let '
                         'through: ' + out)
        self.assertIn('light check: mod.py:5: bandit B999 (high severity, '
                      'high confidence): %s here\n' % HIGH_MARK, out)
        # Positive control: the same finding on a line the next change
        # leaves alone is counted, not judged.
        self.git('commit', '-q', '-m', 'as it was')
        self.stage('mod.py', 'import os\n\n\ndef f():\n'
                   '    return 1  # %s\n\n\ndef g():\n    return 2\n'
                   % HIGH_MARK)
        code, out = self.check()
        self.assertEqual(0, code, 'a finding off the change blocked it: '
                         + out)
        self.assertIn('found 1 more on lines this change leaves alone', out)

    def test_a_secret_on_a_staged_line_is_refused_in_any_text_file(self):
        self.stage('notes.md', 'A note.\n\nkey: %s\n' % SECRET_MARK)
        code, out = self.check()
        self.assertEqual(1, code, 'a secret on a staged line was let '
                         'through: ' + out)
        self.assertIn('light check: notes.md:3: detect-secrets: Fake Key\n',
                      out)
        runs = [run for run in self.scanned() if run[0] == 'detect_secrets']
        self.assertEqual(1, len(runs), runs)
        self.assertIn('--no-verify', runs[0], 'detect-secrets may verify a '
                      'secret over the network')
        # Positive control: a lower bandit finding is reported, and passes.
        self.stage('notes.md', 'A note.\n')
        self.stage('mod.py', 'import os\n\n\ndef f():\n'
                   '    return 1  # %s\n' % LOW_MARK)
        code, out = self.check()
        self.assertEqual(0, code, 'a LOW finding blocked: ' + out)
        self.assertIn('(reported, not blocking)', out)

    def test_a_lock_file_is_never_given_to_detect_secrets(self):
        self.stage('deps.lock', 'x==1 --hash=sha256:%s\n' % SECRET_MARK)
        self.stage('other.txt', 'plain\n')
        code, out = self.check()
        self.assertEqual(0, code, 'a lock file was scanned for secrets: '
                         + out)
        runs = [run for run in self.scanned() if run[0] == 'detect_secrets']
        self.assertEqual(1, len(runs), runs)
        given = [os.path.basename(arg) for arg in runs[0]]
        self.assertNotIn('deps.lock', given)
        self.assertIn('other.txt', given)

    def test_a_path_with_a_space_is_scanned_whatever_the_diff_config(self):
        # git ends a patch's +++ line with a tab for a name holding a space,
        # and diff.mnemonicPrefix changes its prefixes: neither may hide a
        # file from the scanners.
        self.git('config', 'diff.mnemonicPrefix', 'true')
        self.git('config', 'diff.noprefix', 'true')
        self.stage('my notes.md', 'A note.\n\nkey: %s\n' % SECRET_MARK)
        code, out = self.check()
        self.assertEqual(1, code, 'a secret in a path with a space was let '
                         'through: ' + out)
        self.assertIn('light check: my notes.md:3: detect-secrets: Fake Key\n',
                      out)

    def test_a_staged_module_cannot_stand_in_for_a_scanner(self):
        # A change's own detect_secrets package, which reports nothing, is
        # never the one that runs.
        os.makedirs(os.path.join(self.repo, 'detect_secrets'))
        self.stage('detect_secrets/__main__.py',
                   'print(\'{"results": {}}\')\n')
        self.stage('notes.md', 'key: %s\n' % SECRET_MARK)
        code, out = self.check()
        self.assertEqual(1, code, "a staged module stood in for the "
                         "scanner: " + out)
        self.assertIn('light check: notes.md:1: detect-secrets: Fake Key\n',
                      out)

    def test_a_detect_secrets_run_that_misses_its_canary_fails(self):
        set_fakes(self.fakes, log=self.scanners_log, no_canary=True)
        self.stage('notes.md', 'plain\n')
        code, out = self.check()
        self.assertEqual(1, code, 'a run that found no canary passed: ' + out)
        self.assertIn('did not report the key in its canary', out)

    def test_a_secret_in_a_latin_1_file_is_refused(self):
        # detect-secrets skips a file that does not decode, without a word:
        # it is given a UTF-8 copy, its lines where they were.
        with open(os.path.join(self.repo, 'notes.txt'), 'wb') as f:
            f.write(b'caf\xe9\nkey: ' + SECRET_MARK.encode() + b'\n')
        self.git('add', 'notes.txt')
        code, out = self.check()
        self.assertEqual(1, code, 'a secret in a Latin-1 file was let '
                         'through: ' + out)
        self.assertIn('light check: notes.txt:2: detect-secrets: Fake Key\n',
                      out)

    def test_a_secret_in_a_file_marked_not_to_diff_is_refused(self):
        # A file its attributes mark -diff has no hunks in a plain patch,
        # and every line in it would read as one the change leaves alone.
        self.stage('.gitattributes', '*.md -diff\n')
        self.stage('notes.md', 'A note.\nkey: %s\n' % SECRET_MARK)
        code, out = self.check()
        self.assertEqual(1, code, 'a secret in a -diff file was let '
                         'through: ' + out)
        self.assertIn('light check: notes.md:2: detect-secrets: Fake Key\n',
                      out)

    def test_a_binary_file_is_counted_not_scanned(self):
        with open(os.path.join(self.repo, 'blob.bin'), 'wb') as f:
            f.write(b'\0\1' + SECRET_MARK.encode())
        self.git('add', 'blob.bin')
        code, out = self.check()
        self.assertEqual(0, code, out)
        self.assertIn('light check: 1 binary file was not scanned\n', out)

    def test_the_check_fails_without_its_scanners(self):
        self.env['LIGHTCHECK_SCANNER_PYTHON'] = os.path.join(
            self.tmp.name, 'missing', 'python')
        self.stage('mod.py', 'import os\n\n\ndef f():\n    return 2\n')
        code, out = self.check()
        self.assertEqual(1, code, 'the check passed with no scanners: '
                         + out)
        self.assertIn('the security scanners are not installed', out)
        self.assertIn('python tools/scanners.py --install', out)

    def test_scanners_judge_a_branch_since_its_base_as_a_script(self):
        # As CI runs it: a branch's change since its merge base, read from
        # HEAD, refused for a HIGH finding on a line the branch adds.
        base = self.git('rev-parse', 'HEAD').stdout.decode().strip()
        self.git('checkout', '-q', '-b', 'topic')
        self.stage('mod.py', 'import os\n\n\ndef f():\n'
                   '    return 1  # %s\n' % HIGH_MARK)
        self.git('commit', '-q', '-m', 'topic')
        out = subprocess.run(
            [sys.executable, '-I', '-B', SCANNERS, '--base', base],
            cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(1, out.returncode, out.stdout + out.stderr)
        self.assertIn('scanners: mod.py:5: bandit B999', out.stdout)
        # Positive control: the base against itself changes nothing.
        out = subprocess.run(
            [sys.executable, '-I', '-B', SCANNERS, '--base', 'HEAD'],
            cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stdout + out.stderr)
