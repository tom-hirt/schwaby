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
nothing it finds is sent anywhere, and both run in an environment built
from nothing (SCANNER_ENVIRONMENT), not the hook's. Everything else they
report on the changed lines is printed and does not block, and findings on
lines the change leaves alone are counted, not judged. A known false
positive is marked on its own line: `# nosec B602` for bandit, naming the
test it answers, or `# pragma: allowlist secret` for detect-secrets. Lock files are not scanned
for secrets: their hashes are long hex strings by design. Nor are the
placeholders the docs' examples put where a key goes, such as APP_SECRET
(PLACEHOLDER below).

A scanner that is missing, exits with an error, prints no report, cannot
parse a file or names one it was not given is a failure, never a pass, and
so is a changed file that cannot be read. A binary file is not scanned, and
says so. LIGHTCHECK_SCANNER_PYTHON and LIGHTCHECK_SCANNER_PATH
name another interpreter, and a directory first on its module path, to run
them from instead: they choose where the scanners are, never whether they
run.
'''

import argparse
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

#: The key every detect-secrets run is given alongside the change's files,
#: and must find: the access key id AWS's documentation uses as its example,
#: spelled in two pieces so that this file does not hold it.
CANARY = 'AKIA' + 'IOSFODNN7EXAMPLE'
CANARY_PATH = '(the canary)'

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


#: The only variables a scanner is given from the hook's environment: what
#: an interpreter needs to start, find programs and make temp files. A
#: proxy, a token, a module path or a CA bundle a contributor exports never
#: reaches a third-party tool, and neither scanner has a network feature
#: left to use one (bandit has none; detect-secrets runs with --no-verify).
#: LD_LIBRARY_PATH is kept for an interpreter built with a shared libpython
#: it finds only that way, which would otherwise not start at all.
SCANNER_ENVIRONMENT = ('PATH', 'HOME', 'TMPDIR', 'TEMP', 'TMP', 'SYSTEMROOT',
                       'SYSTEMDRIVE', 'WINDIR', 'USERPROFILE', 'COMSPEC',
                       'PATHEXT', 'LD_LIBRARY_PATH')


def scanner_environment():
    '''The environment the scanners run in, built from nothing.'''
    env = {name: os.environ[name] for name in SCANNER_ENVIRONMENT
           if name in os.environ}
    # UTF-8 mode: detect-secrets opens files in the locale's encoding and
    # skips, without a word, one that does not decode (on Windows, a UTF-8
    # file holding a curly quote). judge() gives it UTF-8 copies only.
    env['PYTHONUTF8'] = '1'
    if os.environ.get(PATH_VARIABLE):
        env['PYTHONPATH'] = os.environ[PATH_VARIABLE]
    return env


def _scanner_command(module):
    '''How to run a scanner's module, and the environment to run it in.'''
    python = os.environ.get(PYTHON_VARIABLE) or venv_python()
    if not os.path.isfile(python):
        raise ScannerError(
            'the security scanners are not installed (%s is missing); %s '
            'builds them from tools/scanners.lock' % (python, INSTALL))
    return [python, '-m', module], scanner_environment()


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
    '''git's output. Every path given to it is read literally: a staged path
    holding `*`, or starting `:(`, is a name, not a pattern.'''
    return subprocess.run(['git', '--literal-pathspecs', *args],
                          capture_output=True, check=True).stdout


#: How every diff here is written, whatever the user's configuration says:
#: no colour, no external diff or text conversion, and paths from the
#: repository's root.
_PLAIN = ('--no-color', '--no-ext-diff', '--no-textconv', '--no-relative')

_HUNK = re.compile(rb'@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')


def hunk_lines(patch):
    '''The new-side line numbers of every hunk in one file's `git diff -U0`
    patch, as bytes. Only a hunk's header starts with "@@": each line of a
    hunk's content starts with "+", "-", " " or a backslash, so nothing a
    file holds, and nothing in how the patch's own header is written, can
    read as one.'''
    lines = set()
    for line in patch.split(b'\n'):
        match = _HUNK.match(line)
        if match:
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            lines.update(range(start, start + count))
    return lines


def _entries(range_args):
    '''(path, its path before the change) for each file the change adds or
    changes, as `git diff --raw -z` names them: exactly. A patch's header
    does not: it quotes some names, ends a name holding a space with a tab,
    and takes its prefixes from the user's configuration. A submodule is
    not a file to scan.'''
    out = git('diff', *range_args, *_PLAIN, '--raw', '-z', '-M',
              '--diff-filter=ACMRT')
    fields = out.split(b'\0')
    entries = []
    i = 0
    while i < len(fields) and fields[i].startswith(b':'):
        # :old-mode new-mode old-sha new-sha status, then one path, or two
        # for a rename or a copy
        meta = fields[i].decode('ascii').split()
        if meta[4][0] in 'RC':
            before, path = fields[i + 1], fields[i + 2]
            i += 3
        else:
            before = path = fields[i + 1]
            i += 2
        if meta[1] != '160000':
            entries.append((os.fsdecode(path), os.fsdecode(before)))
    return entries


def changed_lines(range_args):
    '''{path: the line numbers the change adds or modifies}, from each
    file's own `-U0` patch. A renamed file's patch names both of its paths,
    so only what the rename changed counts. -a writes the patch as text
    whatever the file's attributes say: one marked `-diff` or `binary`
    would otherwise have no hunks, and every line in it would read as left
    alone.'''
    changed = {}
    for path, before in _entries(range_args):
        names = [path] if before == path else [before, path]
        changed[path] = hunk_lines(
            git('diff', *range_args, *_PLAIN, '-a', '-U0', '-M', '--',
                *names))
    return changed


def bandit_findings(report, changed, locate):
    '''Findings from bandit's JSON report, judged against the changed
    lines. `locate(name)` is the repository path of a file the scanner
    names.'''
    findings = []
    for result in report.get('results', []):
        path = locate(result['filename'])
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


def secret_findings(report, changed, locate):
    '''Findings from detect-secrets' JSON report, judged against the changed
    lines: any secret on one blocks.'''
    findings = []
    for name, results in report.get('results', {}).items():
        path = locate(name)
        for result in results:
            line = result['line_number']
            findings.append(Finding(
                path, line, line in changed.get(path, ()),
                'detect-secrets: %s' % result.get('type', 'a secret')))
    return findings


def _key(cwd, name):
    '''One spelling for a file, however a scanner names it: relative to its
    working directory or not, through a symlinked temp directory or not,
    in whichever case the file system folds to.'''
    return os.path.normcase(os.path.realpath(os.path.join(cwd, name)))


def judge(changed, content):
    '''Run both scanners over the changed files and judge what they find.

    `changed` is {path: changed line numbers}; `content(path)` is the bytes
    the change gives that path. Returns (findings on changed lines, how many
    were on lines the change leaves alone, how many files were binary and
    not scanned).'''
    with tempfile.TemporaryDirectory(prefix='scanners-') as tmp:
        # The scanners run from an empty directory and are given each file
        # by its absolute path: `python -m` puts its working directory first
        # on the module path, where a change's own files could stand in for
        # a scanner or a module it imports. Each file has a directory of its
        # own, so two paths a case-insensitive file system would fold
        # together stay two files.
        cwd = os.path.join(tmp, 'cwd')
        os.mkdir(cwd)
        files = os.path.join(tmp, 'files')
        os.mkdir(files)
        where = {}
        python, text, binary = [], [], 0
        for n, path in enumerate(sorted(changed)):
            data = content(path)
            if data is None:
                raise ScannerError('could not read %s as the change has it'
                                   % path)
            if b'\0' in data:
                binary += 1
                continue
            # Valid UTF-8, whatever the file's own encoding: a byte that is
            # not becomes U+FFFD, which keeps every line where it was, and
            # a key written in ASCII is found in a Latin-1 file too.
            data = data.decode('utf-8', 'replace').encode('utf-8')
            target = os.path.join(files, str(n), path.rsplit('/', 1)[-1])
            os.makedirs(os.path.dirname(target))
            with open(target, 'wb') as f:
                f.write(data)
            where[_key(cwd, target)] = path
            if path.endswith('.py'):
                python.append(target)
            if not NOT_SECRETS.search(path):
                text.append(target)

        def locate_in(root):
            def locate(name):
                try:
                    return where[_key(root, name)]
                except KeyError:
                    raise ScannerError('a scanner reported %r, a file it was '
                                       'not given' % name)
            return locate

        findings = []
        if python:
            # -x: bandit's own default exclusions match any path holding
            # .git, .tox and the like, .github/ included, and would drop a
            # file given to it by name without a word.
            report = _run('bandit', [
                '-f', 'json', '-q', '--exit-zero',
                '-x', os.path.join(tmp, 'excludes-nothing'), *python], cwd)
            locate = locate_in(cwd)
            if report.get('errors'):
                raise ScannerError('bandit could not read %s' % ', '.join(
                    '%s (%s)' % (locate(e['filename']), e.get('reason', '?'))
                    for e in report['errors']))
            findings += bandit_findings(report, changed, locate)
        if text:
            # detect-secrets drops, without a word, a file outside the
            # directory it runs as if started in: -C names the files'
            # directory, while the process itself starts in the empty one.
            # A canary holding a key it must find is scanned with them, so a
            # run that dropped files fails instead of passing.
            canary = os.path.join(files, 'canary.txt')
            with open(canary, 'w') as f:
                f.write("key = '%s'\n" % CANARY)
            where[_key(cwd, canary)] = CANARY_PATH
            # --no-verify: detect-secrets otherwise checks some kinds of
            # secret by calling their provider's API, which would send what
            # it found over the network.
            report = _run('detect_secrets',
                          ['-C', files, 'scan', '--no-verify',
                           '--exclude-secrets', PLACEHOLDER, canary, *text],
                          cwd)
            found = secret_findings(report, changed, locate_in(files))
            if not any(f.path == CANARY_PATH for f in found):
                raise ScannerError('detect-secrets did not report the key '
                                   'in its canary, so it may have scanned '
                                   'none of the files it was given')
            findings += [f for f in found if f.path != CANARY_PATH]
    on_change = [f for f in findings if f.line in changed.get(f.path, ())]
    return on_change, len(findings) - len(on_change), binary


def _blob(spec):
    '''The bytes of a blob, or None if git has none by that name.'''
    out = subprocess.run(['git', 'cat-file', 'blob', spec],
                         capture_output=True)
    return out.stdout if out.returncode == 0 else None


def staged():
    '''The staged change against HEAD: (changed lines, content).'''
    # :0:, the index's stage 0, in full: a path that itself starts with a
    # digit and a colon would read as a stage number after a bare ':'.
    return changed_lines(['--cached']), lambda path: _blob(':0:' + path)


def since(base):
    '''HEAD's change since its merge base with `base`: (changed lines,
    content).'''
    return (changed_lines([base + '...HEAD']),
            lambda path: _blob('HEAD:' + path))


def messages(change):
    '''(message, blocks) for each finding on a changed line, one each for
    the count left alone and the binary files not scanned, or one for a
    scanner that could not report.'''
    changed, content = change
    try:
        findings, untouched, binary = judge(changed, content)
    except ScannerError as e:
        return [(str(e), True)]
    out = [('%s:%d: %s%s' % (f.path, f.line, f.text,
                             '' if f.blocking else ' (reported, not blocking)'),
            f.blocking) for f in findings]
    if untouched:
        out.append(('the security scanners found %d more on lines this '
                    'change leaves alone; not judged' % untouched, False))
    if binary:
        out.append(('%d binary %s not scanned' % (
            binary, 'file was' if binary == 1 else 'files were'), False))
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
