===========================
Contributing to ``schwaby``
===========================

Fixing a bug? Adding a feature? Cleaning something up for the sake of cleaning
it up? All welcome, and no improvement is too small.

Branch from ``main``, one concern per branch. `RELEASING.md
<https://github.com/tom-hirt/schwaby/blob/main/RELEASING.md>`__ collects the
project's working rules and the reason for each, and is worth ten minutes
before a first patch.

------------------------------
Setting up the dev environment
------------------------------

Everything, including the development tooling, is declared in ``setup.py``.
``requirements.lock`` pins the exact versions the suite is tested against, on
every supported Python, and CI installs with it; install with it too, so a
failure you see is one CI would see:

.. code-block:: shell

  python -m venv venv
  source venv/bin/activate       # Windows: venv\Scripts\activate

  pip install -c requirements.lock -e ".[dev]"

CI runs each Python as the exact build ``.python-versions`` pins, which
`uv <https://github.com/astral-sh/uv>`__ downloads and checks the hash of. To
test on the same build, create the virtualenv from it instead:

.. code-block:: shell

  export UV_PYTHON_INSTALL_DIR="$PWD/.uv-python"  # this checkout's own
  uv python install --no-bin 3.14.8               # from .python-versions
  "$(uv python find --no-python-downloads 3.14.8)" -m venv venv

Both settings keep the build to this checkout. ``.uv-python/`` is gitignored,
and uv's shared directory re-points its ``cpython-3.14`` link to the newest
patch release it holds, which moves every other virtualenv built through that
link when a newer one arrives. ``--no-bin`` keeps uv from putting
``python3.14`` on your ``PATH``, where it would quietly replace the system's
for everything else you run.

uv reads ``.python-versions`` as well: in this checkout a bare ``uv venv`` or
``uv run`` picks its first line, 3.10.22, and downloads it if it is missing.
Name the version, as above.

The ``-e`` matters: without it you edit the source tree and test the copy in
``site-packages``, and the two drift the moment you change anything.

Then install the security scanners and turn on the commit hooks:

.. code-block:: shell

  python tools/scanners.py --install
  git config core.hooksPath tools/hooks

The first builds ``.scanners/``, a virtualenv of its own holding bandit and
detect-secrets at the exact versions ``tools/scanners.lock`` pins, each file
checked against its hash; it is kept apart so their dependencies never move
the suite's. The hooks refuse every commit until it exists. On each commit
they scan what is staged: a bandit finding of HIGH severity, or any secret
detect-secrets finds, on a line the commit adds or changes refuses it, and
anything else they find is reported. A known false positive is marked on
its line, ``# nosec B602`` (naming the bandit test) or
``# pragma: allowlist secret``. CI runs the same scanners on every pull
request.

They run ``tools/light_check.py`` on what you are about to commit (measured at
under a tenth of a second for an eight-file commit): every staged Python file
must parse and gain no pyflakes warning it did not already have, the diff
must have no whitespace errors, and no staged file may carry, in its name or
its content, a word on your clone's own forbidden list
(``git config --add lightcheck.forbidden WORD``), which is kept in the clone's
configuration so the repository never carries it. Nor may a staged line
signal a process it did not start and record: its parent, found by any
lookup (an orphan's parent is whoever adopted it, often the session manager,
so a kill aimed there can end the desktop), pid -1, its own process group
(which can hold whatever started it) unless a comment on the line says
``own-group:`` because it leads that group, a user's or a group's
processes, or processes found by name. A pid kept in a name and signalled
later, and a call or command over several lines, are judged too. Reading the
parent's pid without signalling it, and signal 0, are let through. Nor may a
staged line delete in shared ``/tmp`` or the temp root itself; delete only
your own run's temp directory. ``tests/testdata/blind_kill_shapes.txt``
lists every shape the check is tested on, refused and let through. A staged
``CHANGELOG.md`` must leave each released section, one whose version has a
tag, as it shipped: equal to its own tag's text or the newest release tag's.
The ``## Unreleased`` section and an untagged version are free. A correction
goes under ``## Unreleased`` as "Corrected: vX.Y.Z's ...", and lines may be
deleted from a released section, for privacy, only when ``## Unreleased``
says "Removed from vX.Y.Z's notes:" and why. Signal
only a pid or a process group you started and recorded, and put a test that
signals at all in ``tests/signals/``: its conftest skips those tests, saying
why, unless ``REDPROOF_JOBS_ALL`` is set, as it is in a queued job, and a
gate run (``SUITE_GATE`` set) without it fails rather than skip them. A
commit that
changes a file under ``tests/`` is also told which red-proof entries test or
mutate it; the release red-proof runs them (``RELEASING.md`` says more).
Every commit is told its touched
sentinels, the test modules that read a file it changes, from
``tools/reads.json``, and ``python -I -B tools/reads.py --touching main``
names the whole branch's: run those before the branch merges. When a test's
imports or the files it names change, ``python -I -B tools/reads.py``
rewrites the map, and a test that every change reaches fails until it does.
The gate, every test once, is not part of it; that runs below, and on every
pull request.

Then check the environment before you change anything, so a later failure is
yours:

.. code-block:: shell

  pytest tests/ -q -n auto

Around 1,350 tests, a few seconds on every core. ``-n auto`` is
`pytest-xdist <https://pypi.org/project/pytest-xdist/>`__, which ``[dev]``
installs; drop it to run in one process. If your virtualenv is not active in
a new terminal, run the ``activate`` line again; ``deactivate`` turns it off.

-------------------------
Running what CI will run
-------------------------

Four commands. Between them they are everything the ``tests`` workflow checks,
so a green run here is a green run there:

.. code-block:: shell

  pytest tests/ -q -n auto                  # the gate: every test, once
  python -m sphinx -W docs/ /tmp/docs-build # docs, warnings are errors
  python -m build                           # the artifacts
  python -m twine check --strict dist/*     # what PyPI will accept

When its output is not a terminal, the gate prints ``progress: DONE/TOTAL
tests`` on a line of its own as it goes, for a scheduler to show how far
it is. ``SUITE_PROGRESS=1`` prints it at a terminal too, and
``SUITE_PROGRESS=0`` never.

Two of those are easy to get wrong locally:

- ``-W`` **is not optional.** CI builds the documentation with warnings as
  errors. Without it a broken cross-reference builds cleanly on your machine and
  fails on the pull request.
- ``python -m build``, **not** ``setup.py``. ``setup.py`` is not imported by the
  suite, so an edit that leaves it unparseable is invisible to ``pytest``. The
  build is what proves the package still assembles.

CI runs the gate on CPython 3.10 through 3.14 on Linux. Pull requests, tags,
pushes to a release branch (``release/...``) and manual runs add Windows and
macOS, on 3.10 and 3.14. A push or pull request that touches only ``docs/``
or Markdown runs no tests, only the documentation build; a tag always runs
them. Nothing runs on a schedule.

--------------------------
A note about the testing
--------------------------

The suite mocks the network. It proves this library builds the request it
intended to build. It says nothing about whether Schwab accepts that request, or
whether the answer is right.

That distinction has mattered every time. **Every defect found in this library so
far has been in code with 100% line coverage** — prices silently a cent low, a
token file a crash could destroy, an enum advertising values the venue rejects,
redaction that never ran, an order routed to a venue nobody asked for. Coverage
measures which lines executed, not whether what they produced was correct.

So when you add a test: **revert your fix and watch it fail.** A test that passes
either way is worse than no test, because it looks like protection. Two things
can make that check lie, both worth knowing:

- Clear ``__pycache__`` first. CPython invalidates bytecode on modification time
  and size, so a same-second edit can leave a stale ``.pyc`` in place and you
  measure the old code.
- Confirm the edit actually applied. A mutation that silently did not change the
  file looks exactly like a test that did not notice.

If a behaviour can only be established against the live API, say so in the pull
request — say what you observed and when. That is a good answer, and a more
honest one than a mocked test implying more than it proves.

-------------------
Documenting changes
-------------------

No feature is complete without a description of how to use it. If your change
alters an external-facing interface or its semantics, the docstrings must say so;
a substantial new module may justify a section of its own.

.. code-block:: shell

  python -m sphinx -W docs/ /tmp/docs-build

Documentation is checked by the suite as well as by Sphinx, which surprises
people, so it is worth knowing what is enforced:

- every ``:func:``/``:meth:``/``:class:`` target and every ``autodoc`` directive
  must resolve to something that exists — ``sphinx -W`` does *not* check this
- every keyword argument in a documentation code block, and in ``examples/``,
  must be one the callee actually accepts
- every URL host must be on an allowlist, and links into this repository must
  point at a file that exists — including the ``#anchor``, which must match a
  real section heading
- no link target may wrap across a line. Sphinx joins the halves and renders
  it correctly, so the page looks right while everything reading the source,
  the link checker included, sees a truncated URL

If one of those fails, the test says which file and which line.

--------
Examples
--------

``examples/`` is deliberately small. An example earns its place when it teaches
an *assembly* the reference documentation cannot — a bounded queue in front of a
stream, a token-expiry loop, an order followed to a terminal state. A sample that
just repeats a call is already covered by the docs, and an uncovered file is one
that rots: an example nobody runs goes on subscribing to tickers long after they
are delisted.
