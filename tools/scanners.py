'''The security scanners the light check runs on what a change adds: bandit
over Python, and detect-secrets over every text file.

    python tools/scanners.py --install      # build .scanners/ from the lock
    python tools/scanners.py                # judge the staged change
    python tools/scanners.py --base REV     # judge HEAD's change since REV

They run from their own virtualenv, .scanners/venv, built from
tools/scanners.lock, which pins every package with its hashes. They are kept
out of setup.py's dev extra and requirements.lock so that their dependencies
can never move the versions the suite tests. They make no network call.

What blocks: a bandit finding of HIGH severity on a line the change adds or
modifies, and any detect-secrets finding on such a line, since a committed
secret is published for good. detect-secrets runs with --no-verify, so
nothing it finds is sent anywhere. Everything else they report on the changed
lines is printed and does not block, and findings on lines the change leaves
alone are counted, not judged. A known false positive is marked on its own
line: `# nosec B602` for bandit, naming the test it answers, or
`# pragma: allowlist secret` for detect-secrets. Lock files are not scanned
for secrets: their hashes are long hex strings by design. Nor are the
placeholders the docs' examples put where a key goes, such as APP_SECRET
(PLACEHOLDER below).

A scanner that is missing, exits with an error or prints no report is a
failure, never a pass. LIGHTCHECK_SCANNER_PYTHON and LIGHTCHECK_SCANNER_PATH
name another interpreter, and a directory first on its module path, to run
them from instead: they choose where the scanners are, never whether they
run.
'''

import argparse
import codecs
import collections
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK = os.path.join(ROOT, 'tools', 'scanners.lock')
VENV = os.path.join(ROOT, '.scanners', 'venv')
PYTHON_VARIABLE = 'LIGHTCHECK_SCANNER_PYTHON'
PATH_VARIABLE = 'LIGHTCHECK_SCANNER_PATH'
INSTALL = 'python tools/scanners.py --install'

#: Files whose content is never scanned for secrets: a lock's hashes are
#: long hex strings by design, and would be reported as one each.
NOT_SECRETS = re.compile(r'(^|/)[^/]*\.lock$')

#: Values detect-secrets ignores: the placeholders the docs' examples show
#: in place of a key (APP_SECRET, YOUR_API_KEY, APIKEY, XXXXXX), which a
#: reader copies and replaces. Uppercase words joined by underscores, or one
#: of those two: a real key, an AWS access key id among them, has no
#: underscore, so it is still found.
PLACEHOLDER = r'^(?:[A-Z]+(?:_[A-Z]+)+|APIKEY|X+)$'

Finding = collections.namedtuple('Finding', 'path line blocking text')


class ScannerError(Exception):
    '''A scanner that could not give a report: missing, crashed, or printing
    something that is not one.'''


def venv_python(venv=VENV):
    '''The interpreter of the scanners' virtualenv, where the venv module
    puts it on this platform.'''
    if os.name == 'nt':
        return os.path.join(venv, 'Scripts', 'python.exe')
    return os.path.join(venv, 'bin', 'python')


def install():
    '''Build .scanners/venv from tools/scanners.lock: a fresh virtualenv from
    this interpreter, then the lock's exact files, each checked against its
    hash, with no dependency resolved beyond what the lock names and no
    source distribution built.'''
    subprocess.run([sys.executable, '-m', 'venv', '--clear', VENV],
                   check=True)
    subprocess.run([venv_python(), '-m', 'pip', 'install', '--quiet',
                    '--disable-pip-version-check', '--require-hashes',
                    '--no-deps', '--only-binary=:all:', '-r', LOCK],
                   check=True)


def _scanner_command(module):
    '''How to run a scanner's module, and the environment to run it in.'''
    python = os.environ.get(PYTHON_VARIABLE) or venv_python()
    if not os.path.isfile(python):
        raise ScannerError(
            'the security scanners are not installed (%s is missing); %s '
            'builds them from tools/scanners.lock' % (python, INSTALL))
    env = dict(os.environ)
    extra = os.environ.get(PATH_VARIABLE)
    if extra:
        env['PYTHONPATH'] = extra
    else:
        env.pop('PYTHONPATH', None)
    return [python, '-m', module], env


def _run(module, args, cwd):
    command, env = _scanner_command(module)
    out = subprocess.run(command + args, cwd=cwd, env=env,
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise ScannerError('%s exited %d: %s' % (
            module, out.returncode,
            (out.stderr or out.stdout).strip()[-500:] or 'no output'))
    try:
        return json.loads(out.stdout)
    except ValueError:
        raise ScannerError('%s printed no report: %s' % (
            module, (out.stdout or out.stderr).strip()[-500:] or 'nothing'))


def git(*args):
    return subprocess.run(['git', *args], capture_output=True,
                          check=True).stdout


_HUNK = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')


def _diff_path(target):
    '''The path a diff's `+++` line names, or None for a deleted file.'''
    if target == '/dev/null':
        return None
    if target.startswith('"'):
        target = codecs.escape_decode(
            target[1:-1].encode('utf-8'))[0].decode('utf-8', 'replace')
    return target[2:] if target.startswith('b/') else target


def changed_lines(diff):
    '''{path: the line numbers the change adds or modifies}, from `git diff
    -U0` output: each hunk's new side, line by line.'''
    lines = {}
    path = None
    for line in diff.splitlines():
        if line.startswith('+++ '):
            path = _diff_path(line[4:])
            if path is not None:
                lines.setdefault(path, set())
            continue
        match = _HUNK.match(line)
        if match and path is not None:
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            lines[path].update(range(start, start + count))
    return lines


def _repo_path(name):
    '''A scanner's name for a file, as the repository path it stands for:
    bandit says ./a/b.py for a/b.py.'''
    return os.path.normpath(name).replace(os.sep, '/')


def bandit_findings(report, changed):
    '''Findings from bandit's JSON report, judged against the changed
    lines.'''
    findings = []
    for result in report.get('results', []):
        path = _repo_path(result['filename'])
        line = result['line_number']
        on_change = line in changed.get(path, ())
        severity = result.get('issue_severity', '')
        findings.append(Finding(
            path, line, on_change and severity == 'HIGH',
            'bandit %s (%s severity, %s confidence): %s' % (
                result.get('test_id', '?'), severity.lower(),
                result.get('issue_confidence', '?').lower(),
                result.get('issue_text', '').strip())))
    return findings


def secret_findings(report, changed):
    '''Findings from detect-secrets' JSON report, judged against the changed
    lines: any secret on one blocks.'''
    findings = []
    for name, results in report.get('results', {}).items():
        path = _repo_path(name)
        for result in results:
            line = result['line_number']
            findings.append(Finding(
                path, line, line in changed.get(path, ()),
                'detect-secrets: %s' % result.get('type', 'a secret')))
    return findings


def judge(changed, content):
    '''Run both scanners over the changed files and judge what they find.

    `changed` is {path: changed line numbers}; `content(path)` is the bytes
    the change gives that path, or None for none. Returns (findings on
    changed lines, how many were on lines the change leaves alone).'''
    with tempfile.TemporaryDirectory(prefix='scanners-') as tmp:
        python, text = [], []
        for path in sorted(changed):
            data = content(path)
            if data is None or b'\0' in data:
                continue
            target = os.path.join(tmp, *path.split('/'))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, 'wb') as f:
                f.write(data)
            if path.endswith('.py'):
                python.append(path)
            if not NOT_SECRETS.search(path):
                text.append(path)
        findings = []
        if python:
            report = _run('bandit', ['-f', 'json', '-q', '--exit-zero',
                                     *python], tmp)
            findings += bandit_findings(report, changed)
        if text:
            # --no-verify: detect-secrets otherwise checks some kinds of
            # secret by calling their provider's API, which would send what
            # it found over the network.
            report = _run('detect_secrets',
                          ['scan', '--no-verify', '--exclude-secrets',
                           PLACEHOLDER, *text], tmp)
            findings += secret_findings(report, changed)
    on_change = [f for f in findings if f.line in changed.get(f.path, ())]
    return on_change, len(findings) - len(on_change)


def _blob(spec):
    out = subprocess.run(['git', 'show', spec], capture_output=True)
    return out.stdout if out.returncode == 0 else None


_DIFF = ('-U0', '--no-color', '--no-ext-diff', '-M', '--diff-filter=ACMRT')


def staged():
    '''The staged change against HEAD: (changed lines, content).'''
    changed = changed_lines(
        git('diff', '--cached', *_DIFF).decode('utf-8', 'replace'))
    return changed, lambda path: _blob(':' + path)


def since(base):
    '''HEAD's change since its merge base with `base`: (changed lines,
    content).'''
    changed = changed_lines(
        git('diff', base + '...HEAD', *_DIFF).decode('utf-8', 'replace'))
    return changed, lambda path: _blob('HEAD:' + path)


def messages(change):
    '''(message, blocks) for each finding on a changed line, one for the
    count left alone, or one for a scanner that could not report.'''
    changed, content = change
    try:
        findings, untouched = judge(changed, content)
    except ScannerError as e:
        return [(str(e), True)]
    out = [('%s:%d: %s%s' % (f.path, f.line, f.text,
                             '' if f.blocking else ' (reported, not blocking)'),
            f.blocking) for f in findings]
    if untouched:
        out.append(('the security scanners found %d more on lines this '
                    'change leaves alone; not judged' % untouched, False))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='The security scanners the light check runs.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--install', action='store_true',
                       help='build .scanners/venv from tools/scanners.lock')
    group.add_argument('--base', metavar='REV',
                       help="judge HEAD's change since its merge base with REV")
    args = parser.parse_args(argv)
    if args.install:
        install()
        print('scanners: installed in %s' % VENV)
        return 0
    failed = False
    for message, blocks in messages(since(args.base) if args.base
                                    else staged()):
        print('scanners: ' + message)
        failed = failed or blocks
    if failed:
        print('scanners: failed: a HIGH finding or a secret on a changed '
              'line, or a scanner that could not report')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
