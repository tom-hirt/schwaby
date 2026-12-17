# Releasing and maintaining `schwaby`

Notes for whoever works on this next, including future me. `schwaby` is a
standalone project: there is no upstream to track, no pull request queue, and no
compatibility to preserve with anything but its own published releases.

## Rules that have earned their place

**Write a test that fails before the fix.** Every defect found so far sat in code
with 100% line coverage. Coverage measures which lines ran, not whether the
result was right. Before accepting a test, prove it fails without the fix — a
test that passes both ways is worse than none, because it looks like protection.
The proof is a red-proof entry whose mutation undoes the fix, named (`--name`)
in the change's one queued red-proof job at its pushed head: never a fix
reverted by hand, on any branch. `CONTRIBUTING.rst` gives a contributor, who
has no queue, the by-hand form of the same check.

**A negative result about an installed package is not a result until you know
which directory produced it.** `sys.path[0]` is the current directory, so
`import schwaby` run from the repository reads the working tree and ignores what
pip installed. A reproduction of an install problem run from inside the
repository inspects the source tree, and can report "does not reproduce"
while the installed copy is broken. `cd` somewhere else first, and check `schwaby.__file__` before believing the answer.

**And an editable install goes stale on its own.** An editable install made
before a package directory was renamed goes on mapping only the old name, to a
directory that no longer exists, and maps the new one not at all, so
`import schwaby` raises
`ModuleNotFoundError` from outside the repo while the suite passes --- pytest
runs from the root, where the working tree is on the path regardless. The rule
above sends you out of the repo to get a trustworthy answer and this is what
you find when you get there. `pip install -e .` after anything that moves a
package, and before believing an import failure you did not expect.

**A red-proof that greps for `FAILED` cannot see a `subTest`.** pytest reports
a failing subtest as `SUBFAILED(...)`, so a harness matching `FAILED .*::` calls
it green. So a mutation a subtest caught is reported as unnoticed, which is the
worst direction for that error: it invites deleting a guard that works.

**Use `tools/redproof.py` rather than a shell loop.** It checks pytest's
return code; a grep for `FAILED` misses `SUBFAILED`, and it requires the failure
to carry the message you named. The
entries live in `tools/redproof_cases.py`; add one when you fix something, and
run it with `python -I -B tools/redproof.py --name <part of its name>`. It
works on copies, so the working tree is never touched. It runs only as a
queued job, where `REDPROOF_JOBS_ALL=1`, and refuses to start anywhere else,
however few entries are named: a mutant can signal processes or widen a
kill, and the worker tests' mutants change the code that decides what is
killed. To debug entries, queue one job naming them.

**A reworded assertion or a moved test breaks the entries that quote it.**
The release red-proof, which runs every entry, is where that is found. To see
it sooner, `python -I -B tools/redproof.py --touching main` runs only the
entries whose test file, or the file it mutates, is one the branch changes
under `tests/` (a test that imports another test module is not followed to
it), and the commit hook names them as each commit is made. A change to a
shared helper, any file under `tests/` that is not a test module (one named
as `setup.cfg`'s `python_files` says, other than `conftest.py`, that is gone
or defines a test pytest would run), such as `utils.py` or a data file, can
reach every test, so then it runs every entry.

**Check the mutation actually applied.** A `sed` expression spanning two lines
matches nothing, so the mutant never runs and the test stays green. A restore
within the same second can reuse the mutant's bytecode (CPython invalidates on
mtime and size), so a passing test looks failed.
Clear `__pycache__`, and confirm the file changed before believing the result.
The red-proof does both for its entries: it refuses one whose text is not in
its file exactly once, and runs each mutant with `-B` on a fresh copy.

**The suite mocks the network.** It proves the library builds the request it
intended and says nothing about whether Schwab accepts it. Anything asserting
real API behaviour has to be established against a live account, and the
assertion should say so and give the date.

**Never send a price as a binary float.** `set_price` and `set_stop_price` take a
string or a `decimal.Decimal` and refuse a float, because scaling one and
truncating can send a price a tick low.

**When fixing a defect class, grep for the shape rather than the instance.**
The same mistake is usually written in more than one place, and fixing the one
that was reported feels complete while the others go on shipping. A float
scaled and truncated in one helper, such as `int(float(value) * 1000)`, is
likely scaled and truncated somewhere else too --- and in an option symbol, a
mis-encoded strike names a different contract. A packaging mechanism that
ships one directory it should not may be shipping others: ask what else
`find_packages()` matches.
Search for the expression or the mechanism, not for the function in the report.

**Ask what the bug was covering for.** A correctness fix can expose something
worse that the defect had been masking. Truncating a price hides that a
`Decimal` built from a float renders its 57-character binary expansion. Moving
to `httpx2` for correct types changes the exception hierarchy under any retry
code catching `httpx` exceptions. The question belongs in the fix, not the postmortem.

**An assertion about an empty result needs a positive control.**
`assertEqual([], offenders)` holds when the guard works *and* when the input
never reached it. Prove the collection found something, in the same test.

**A statement is made where it lands, not where you stand.** A claim true where
it was written can be false where it is read: a diff range measured as
`vPREV..HEAD` says nothing about `vPREV..vNEXT`, and a patch written against an
unreleased version can behave differently applied to the released one. Before
sending or committing a claim, ask which version, which range, and which
machine it will be read on.

**A claim nothing checks will drift, silently.** A README, a changelog preamble
or a docstring asserting something no test covers goes stale without a symptom.
Prefer the weaker sentence you can verify.

**Do not bundle.** A commit that fixes one thing and tidies another cannot be
reverted, bisected to, or described in a changelog entry without dragging the
tidying along.

**Run the suite after merging into `main`, not just on the branch.** Two branches
that each pass can still fail together. It costs four seconds.

**Then read `main`'s CI for that commit, every leg, before the next merge.**
A local run covers the Pythons installed here, not the matrix. A lock that
pinned a package needing a newer Python than the oldest supported one failed
every 3.10 leg at installing dependencies, on every commit to `main` for a
day, while each branch's own tests passed. When a lock moves, check each
pinned package's `Requires-Python` against the oldest supported Python, and
give that Python its own pin where it needs one.

**A pull request merges through GitHub, with a merge commit.**
`gh pr merge <number> -R tom-hirt/schwaby --merge` keeps the reviewed commits
in `main`'s history, never squashed or rebased, and GitHub deletes the head
branch as it merges, so nothing pushes a branch deletion or rewrites a ref by
hand. A release pull request merges the same way (step 9).

## Dependencies

Nothing opens update pull requests on a timer: CI runs when code it tests
changes, never on a schedule. The GitHub Actions the workflows use are
updated by hand, at a release. Dependabot's security alerts stay on, and
act on a published advisory, not on a date.

**Two of the actions only work in pairs, and an update may name only
one.** `upload-artifact` and `download-artifact` are versioned separately
and their majors are offset by one from v5 onward, because download took a
breaking change upload did not. The versions that go together are the ones
released on the same day --- upload v7 with download v8. An update, by hand
or from a security advisory, can bump one and not the other, which leaves `publish.yml`
handing an artifact between mismatched majors on the one path that only runs
during a release. Merge both or neither, and prove the pair
round-trips a file before believing it.

**An action pinned to a commit names its release beside the pin, and a
moved pin is checked against that release's tag.** Every use of one action
must carry the same commit and the same `# vX.Y.Z` (the suite checks that),
and the commit must be the one the tag names:
`gh api repos/OWNER/NAME/git/ref/tags/vX.Y.Z --jq .object.sha`, dereferenced
once more if that is an annotated tag. A bump that moves the commit but not
its comment, or reaches some uses and not others, is the shape this catches.

It deliberately does not watch the Python dependencies. Those are floors rather
than pins, this library places trades, and upgrading one is a decision that wants
the verification below — not a bot's pull request merged on a quiet afternoon.

**There are no optional dependencies and there should not be any.** `dev` is the
only extra. An extra that everybody has to install is a hard dependency with a
way to get it wrong. `pip freeze` writes `schwaby==X.Y.Z` without its extras,
so a requirements line taken from it installs the library without the extra's
packages, and the environment looks complete until code needing them first
runs.

## Cutting a release

A release is cut on `main`. Its branch, `release-X.Y.Z`, is cut from
`main`'s tip, and its pull request into `main` opens the cut. The cut, the
release gate and the release red-proof happen on that branch, and only fixes
the release needs are added to it, each as a pull request into the release
branch. While the release pull request is open, no other pull request merges
into `main`; work on other branches goes on, building and proving. The tag goes
on the release pull request's merge commit, and only after that is the release
created and published.

**Every release has a tier, named when it is asked for, and the tier sets
its proof.** It is FULL when anything it ships changes sign-in, tokens or
credentials (`schwaby/auth.py`), the order path (`schwaby/orders/`,
`schwaby/client/`, and the order ids `schwaby/utils.py` reads), the data
callers trade on (`schwaby/streaming.py`, the Decimal decoding in
`schwaby/contrib/util.py`), secret redaction (`schwaby/_redact.py`), or how
the package installs. Everything else, words, docs, tooling and tests, is
LIGHT. No proof runs until the maintainer has called the release. A release
goes when it is ready, with no limit on how often: the tiers, and a
red-proof of only the entries whose code changed, keep each one cheap.

1. **The release branch**, from `main`'s tip:

   ```shell
   git fetch origin
   git rev-parse origin/main          # the base: name it in the sign-off
   git switch -c release-X.Y.Z origin/main
   ```

   Everything from here to the release pull request's merge happens on this
   branch.

2. `CHANGELOG.md` — a new section, written for someone deciding whether to
   upgrade.

3. `schwaby/version.py` — bump. **Major if anything public is removed or
   renamed**, minor for added surface or changed behaviour, patch for fixes
   alone.

   This is on PyPI, so `schwaby` or `schwaby>=2.6` in a requirements
   file resolves to whatever is newest and upgrades into a breaking release by
   accident. A changelog banner does not reach someone who never opens one, so
   the version number has to carry it.

4. **Anything naming a version**, which goes stale silently:

   ```shell
   grep -rn 'schwaby@v\|schwaby==' README.md docs/ schwaby/ tests/
   grep -rnE '\b[0-9]+\.[0-9]+\.[0-9]+' README.md docs/*.rst schwaby/ tests/ \
       | grep -vE '127\.0\.0\.1|https?://'
   ```

   The first should be empty. Prose naming a version is worse than a pin,
   because it will not match a pin grep and the release may land under a
   different number than the one written.

   `tests/` is in the walk because a test docstring can name a release before
   its tag exists, while the number is still a proposal. It is prose about a
   version like any other.

   Hence the second grep, and note what it is *not*: an allowlist of lead-ins
   like `Since|As of|New in` catches some phrasings and misses
   `3.0.1 added a warning`, `starting with 3.0.1`, `from v3.0.1 onward`. A
   check justified by a class of problem has to match the shape --- any
   version-looking number --- not the phrasings already seen. It will have
   hits: read each one and keep only those describing something that already
   shipped and stays true. Say what changed, not which release changed it.

5. **No dates in shipped documentation.**

   ```shell
   grep -rnE '\b20[0-9]{2}-[0-9]{2}-[0-9]{2}\b' README.md docs/*.rst schwaby/
   ```

   Should be empty. A finding measured against a live account is worth
   recording as a finding; the date it was measured is not. Documentation
   describes how the API behaves in this version, and a reader hitting a
   measurement date has to decide whether it still holds --- which is a
   question they cannot answer and which the sentence invites. Say what the
   behaviour is, and say it was measured rather than inferred if that matters.

   Dates belong in `CHANGELOG.md`, which is a dated record by construction.

6. **For a documentation-only release, prove it rather than asserting it.**

   ```shell
   python - <<'EOF'
   import ast, subprocess, pathlib
   PREV = 'vPREV'
   PKG = 'schwaby/'
   # A pathspec that matches nothing returns an empty list, which reads as
   # "no library file changed" -- so a wrong path passes this check for any
   # release at all. Assert the path before trusting its silence.
   assert pathlib.Path(PKG).is_dir(), PKG + ' is not the package directory'
   changed = subprocess.run(['git', 'diff', '--name-only', PREV + '..HEAD',
                             '--', PKG],
                            capture_output=True, text=True).stdout.split()
   def strip(src):
       t = ast.parse(src)
       for n in ast.walk(t):
           if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
               b = n.body
               if (b and isinstance(b[0], ast.Expr)
                       and isinstance(b[0].value, ast.Constant)
                       and isinstance(b[0].value.value, str)):
                   b.pop(0)
       return ast.dump(t)
   for f in changed:
       old = subprocess.run(['git', 'show', PREV + ':' + f],
                            capture_output=True, text=True).stdout
       new = pathlib.Path(f).read_text()
       print(f, strip(old) == strip(new))
   EOF
   ```

   A text diff cannot answer this. A docstring change can touch a hundred
   lines across several files of the package, and a careful reader looking at
   that diff would reasonably go hunting for a behaviour change that is not
   there. Comparing the parsed trees with docstrings
   stripped separates prose from behaviour, and leaves `version.py` as the
   only executable difference --- which is the safest shape a bump can have.

   Say which method established it in the release notes, not just the verdict.
   Anyone pinning a release should be able to re-run the check rather than
   trust the claim.

7. **The cut:** every edit of steps 2 to 6 (the changelog section, the
   version bump, and any stale version prose step 4 found) in one commit,
   `release: vX.Y.Z — headline`, pushed to the release branch, and the
   release pull request into `main` opened at once:

   ```shell
   git add -A && git status --short   # read it: only the release's edits
   git commit -m 'release: vX.Y.Z — headline'
   git push -u origin release-X.Y.Z
   gh pr create -R tom-hirt/schwaby --base main --head release-X.Y.Z \
       --title 'release: vX.Y.Z — headline' --body-file ...
   ```

   The body names the release's tier line, the base, and each proof job as
   it is queued. From here until that pull request merges, no other pull
   request merges into `main`: before merging any, check that no
   `release-*` pull request is open, and if one is, name it and its proof
   job and wait.

8. **The proof, by tier.** A LIGHT release runs no release gate and no
   release red-proof: one pass of the suite on 3.14 and the build, `twine`
   and docs checks below, on the release branch's head, with CI's run for
   that commit. That run may be on a commit that differs from the one to be
   tagged only in the changelog, the README's status or the version string,
   such as the head before the cut, with no second run. A FULL release runs the release gate, on the release
   branch's head, on **3.11, 3.12 and 3.14**, one pass on each — 3.14 is the
   newest Python supported, and `asyncio` semantics differ below 3.12 as
   well as above it:

   ```shell
   pytest tests/ -q -n auto
   python -m build
   python -m twine check --strict dist/*
   python -m sphinx -W docs/ /tmp/docs-build
   ```

   **`twine check`'s output must be read, not glanced at.** A failure is easy
   to miss in truncated output, and a missed one publishes a release with no
   description. Note it is a much weaker gate for a markdown
   README than for reStructuredText: measured, it rejects only an empty or
   whitespace-only document. `tests/packaging_test.py::LongDescriptionTest`
   asserts the real property, and `readme_renderer[md]` must be installed or the
   check silently passes having rendered nothing.

   `python -m build` earns its place: `setup.py` is not imported by the suite, so
   an edit leaving it unparseable is invisible to `pytest`.

   CI runs the whole matrix on each push to a release branch: every Python
   on Linux, and 3.10 and 3.14 on Windows and macOS. Read that run for the same commit, and wait for
   it to pass: it is the only run on Windows and macOS before the release,
   since the publish workflow tests on Linux alone.

   Then, for a FULL release, the release red-proof at the commit you will
   tag, of only the entries whose code changed since the last proven
   release:

   ```shell
   python -I -B tools/redproof.py --touching vPREV
   ```

   Every entry it runs must be RED, GREEN (declared), RED (declared GREEN)
   or REMOVED, and no run may write to a tracked file or go unchecked for
   one. A change to how the red-proof runs (`tools/redproof*.py`) is proven
   on a sample of about twenty entries (`--shard 1/44`) and its own entries,
   never by running them all again. A change to how it judges a verdict
   that could turn a RED into a GREEN re-proves the entries it affects
   (`--name`), named with their cost before they run.

   **Nothing is tagged until the release is signed off.** The maintainer, or
   whoever they have delegated release approval to, approves it having seen the results above for the exact commit that will be tagged. A result from
   an earlier commit does not count: the release commit itself is the one that
   changes `version.py`. The same approval covers the PyPI upload, which
   waits at the publish workflow's `pypi` environment until someone approves
   it there.

   **A fix the release needs goes as a pull request into the release
   branch, and nothing else does.** Its base is `release-X.Y.Z`, never
   `main`, and it merges there on its own touched tests, so the release pull
   request's head moves and CI's full matrix runs on the new head. Re-prove
   only the fix's own scope there: the sentinels it touches and, for a FULL
   release, the red-proof entries whose reads it changes, as queued jobs at
   the new head. The release gate and the release red-proof are never run
   again from scratch, whatever the fix touches. A proof that fails
   re-proves only what failed, never the whole run. The release branch's
   head, with its CI run passed, is the proved head that is signed off.

9. **Merge the release pull request,** at the proved head, with a merge
   commit, never a squash or a rebase:

   ```shell
   gh pr view <number> -R tom-hirt/schwaby --json headRefOid  # the proved head
   gh pr merge <number> -R tom-hirt/schwaby --merge
   ```

   GitHub makes the merge commit, and deletes the release branch as it
   merges (the repository deletes head branches on merge), so no branch is
   deleted by hand. Since nothing else merged into `main` while the pull
   request was open, the merge commit's tree is the proved head's.

10. **The tag, on the release pull request's merge commit,** once its tree is
    checked to equal the proved head's:

    ```shell
    git fetch origin
    merge=$(gh pr view <number> -R tom-hirt/schwaby --json mergeCommit \
        --jq .mergeCommit.oid)
    test "$(git rev-parse "$merge^{tree}")" = \
         "$(git rev-parse "<proved head>^{tree}")" \
        && git tag -a vX.Y.Z "$merge" -F <message file> \
        && git push origin vX.Y.Z
    ```

    If the trees differ, `main` moved under the release: stop, tag nothing,
    and say so. Write the message from a file — backticks in `git tag -m`
    are executed as command substitution, which silently swallows words from
    the message. Then read `main`'s CI for the merge commit, every leg.

11. Create the release, only once `main` on GitHub holds the commit GitHub's
    tag names, which it does when the tag is on the release pull request's
    merge commit:

    ```shell
    git fetch origin
    tagged=$(git ls-remote origin 'refs/tags/vX.Y.Z^{}' | cut -f1)
    test -n "$tagged" && git merge-base --is-ancestor "$tagged" origin/main \
        && gh release create vX.Y.Z -R tom-hirt/schwaby --notes-file ...
    ```

    GitHub's tag, not the local one: the release is made from GitHub's. A
    tag made without `-a` has no `^{}` line and is refused here; since a
    pushed tag is never moved (step 12), the release goes out as the next
    patch version, tagged as step 10 says.

    A tag can name a commit `main` does not hold: one on a release branch
    whose pull request has not merged, or a tag pushed apart from either. The
    publish workflow
    refuses such a commit too, but only once the release exists; this check
    stops it first.

    **Creating the release is what publishes to PyPI.**
    `.github/workflows/publish.yml` runs on a published release, re-runs the suite
    on all five Pythons, checks `main` holds the commit, runs `twine check
    --strict`, verifies the built version matches the tag, and uploads via
    trusted publishing. Pushing a tag alone
    publishes nothing; still, a pushed tag is never moved (step 12). Once the
    release is created, the version is permanent: PyPI refuses a re-upload
    even after a delete.

    If the publish fails, retry it without cutting another release, on the
    release's tag itself:

    ```shell
    gh workflow run publish -R tom-hirt/schwaby --ref vX.Y.Z
    ```

    The run then builds that tag's commit, with the tag's own copy of the
    workflow, and runs every check a release does. Run from a branch, or on a
    tag with no published release, it stops before building: the branch's tip
    would be newer code under the same version. The `pypi` environment also
    deploys only from a `v*` tag. That holds for tags from v5.3.0 on. Older
    tags carry a workflow without these checks, and every version they name
    is already on PyPI, which refuses a re-upload.

12. **A pushed tag is never moved.** A late change, a documentation fix
    included, goes into the next patch release, cut from `main` like any
    other. A hotfix to a released version, when `main` holds changes that
    must not ship with it, is cut on a branch `hotfix-X.Y.Z` from that
    version's tag. Its fixes go in as pull requests into that branch, its
    proofs run at its head, and its tag goes on that proved head. Each fix
    also reaches `main` by its own pull request, and once both are done the
    branch is archived: kept as `refs/archive/hotfix-X.Y.Z` at its tip, and
    deleted. That tag names a commit `main` never holds, and the publish
    workflow refuses such a commit, so as it stands a hotfix cannot be
    published: how it will be is planned with the maintainer before one is
    cut. git will not move a tag ref a client already holds, and says
    nothing while declining to, so anyone who fetched the old one keeps it
    silently, and the check most likely to care, whether this artifact
    matches the tag I audited, is exactly the one that gets a confident wrong
    answer. A new version number costs nothing and misleads no one.

13. **Re-check any claim about the release against the tag, after tagging.**

    The range available while preparing a release is `vPREV..HEAD`, which excludes
    the commit that bumps `version.py` — so the convenient measurement is
    systematically the one that flatters the claim. "This release touches nothing
    under the package", measured over `vPREV..HEAD`, is false over
    `vPREV..vNEXT`, which includes `version.py`.

## The distribution name and the import name

Both are `schwaby`. `pip install schwaby` then `import schwaby`, and there is
nothing further to explain to a reader.

Keep them that way. An import name another distribution also ships is a
directory both write to: whichever pip installs second silently overwrites the
other's files --- no warning, no failure at install time, and a version banner
naming whichever project won. An import-time check cannot guard against that,
because the collision can overwrite the check along with everything else.

`schwaby` and `schwab-py` install side by side, so **the install documentation
must not tell anyone to uninstall `schwab-py` first.** `schwab-py` owns
`schwab/`, and an instruction to uninstall it will strand anyone who still
imports it.

`tests/packaging_test.py::…test_the_distribution_and_the_package_have_the_same_name`
holds the names together. If a release wants them to diverge, that test is the
thing to argue with first.

A git install works for testing an unreleased commit:

```shell
pip install "schwaby @ git+https://github.com/tom-hirt/schwaby@<sha>"
```

Pin a commit, never a branch. Tags before the 2.6.0 rename carry `schwab-py` in
their metadata, so `pip` refuses `schwaby @ git+...@v2.5.1`.

**Never write `pip install schwab-py` as an instruction for this project.** That
installs a different, much older codebase, and it will appear to work because the
importable package has the same name either way.
