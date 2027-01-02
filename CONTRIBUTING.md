# Contributing to Ethernity

## Set up the project

Use Python 3.11 or newer and the uv version required by [pyproject.toml](pyproject.toml).
The checkout defaults to Python 3.14 so local branch coverage can use `sys.monitoring`,
as it does on Linux CI. To check the minimum supported version in a separate environment,
use `uv run --isolated --python 3.11 --locked --extra dev python -m tooling.check_tests`.
The browser kit uses npm and Node.js 24.19+ on the 24.x line, or Node.js 26.5 or newer.
Earlier Node versions accept extra gzip members that browsers reject. CI uses Node.js 24.
`npm ci` installs the pinned Zopfli build dependency; no separate compressor is required.

```sh
git clone https://github.com/MinorGlitch/ethernity.git
cd ethernity
uv sync --frozen --extra dev --extra build
```

Build the recovery kit before creating backup documents or running the full test suite:

```sh
cd kit
npm ci
node build_kit.mjs
cd ..
```

Start the terminal app with `uv run ethernity`. Use `uv run ethernity run --help` for scriptable
commands.

## Make a change

Branch from `master` in your fork. Keep a pull request focused on one change and explain the
resulting behavior, how you tested it, and any compatibility impact.

Use Ruff as the only Python formatter, with the configured 100-character line length. Keep imports
at module scope. Reserve `# fmt: off` for cases where restructuring cannot solve the readability
problem.

Write functions in the order the work happens. Give intermediate results useful names when nested
calls make a step hard to follow. Prefer early returns when they reduce nesting. Use names that
describe the operation without repeating context already supplied by the module.

Extract a helper for a distinct operation, shared behavior, or a necessary boundary. Keep related
logic together; avoid forwarding wrappers and new context objects whose only purpose is to satisfy
a size limit. Comments and docstrings should explain constraints and reasons that the code does not
already express. In tests, use shared fixtures for repeated setup and patching.

The [repository guidance](AGENTS.md) describes the structure and the rules for coding agents.
What a job accepts and does belongs in the job, so the app and the commands use the same rules.
The words and the layout belong to the app or the command that shows them.

## Choose what to test

Start with the failure someone would notice. Put the check where it can distinguish a
correct result from that failure. For example, restore the bytes from a printed backup
to prove a large compressible file fits. A test of the size estimate alone cannot do that.

| Area | Evidence to keep |
| --- | --- |
| Cryptography and released formats | Independent vectors, frozen fixtures from released versions, malformed input and compatibility refusals |
| Recovery | Restored files and trust decisions with real documents, wrong credentials, damaged pages and incomplete histories |
| Jobs | Public request checks and execution, including direct calls that bypass frontend validation |
| Publication | Files left on disk after success, races, injected failures and cancellation on either side of the final save |
| Desk and widgets | Representative keyboard and mouse journeys, focus, accessible input, stale work, retries and blocked actions |
| Drawings | Geometry, readable text, secrecy, reduced motion and approved terminal snapshots |
| Printing | Finished PDFs, scannable codes, capacity limits, layout bounds and critical recovery instructions |
| Commands | Recorded output, exit status, consent, argument handling and representative subprocess runs |
| Browser kit | Frozen backups, real generated bundles, scanned pages, worker failures and downloaded file contents |

Use the cheapest test that can catch the regression. Keep a second check when it proves
something different, such as a command prompting for consent and the job independently
refusing an unsafe request. Share expensive read-only inputs. Give writes their own destinations.
Exercise each distinct refusal, boundary and supported format. Add a matrix only when the
interaction between its dimensions can change the result.

Avoid rebuilding a renderer in the test, replaying private callback sequences, or repeating
snapshot text in widget assertions. Keep an independent expected result for safety messages,
published formats and recorded commands. When retiring a test, identify where its important
failure would still be caught.

## Check your change

Run the relevant tests while working. Before opening a pull request, run the Python checks:

```sh
uv run ruff check src tests tooling
uv run ruff format --check src tests tooling
uv run pylint src/ethernity tooling
for platform in linux darwin win32; do
  uv run pyrefly check --python-platform "$platform" || exit 1
done
uv run typos .
uv run --locked --extra dev python -m tooling.check_tests
```

The last command runs every Python test, including integration, E2E and terminal visuals, and
checks both branch coverage and combined line and branch coverage. The minimum for each
measure is 85% for the package, 85% for the terminal app and 45% for the document inspector.
The runner ignores `PYTEST_ADDOPTS` so local filters cannot silently narrow these checks.
The full check needs the generated kit bundles and npm dependencies from setup, Node.js, and
Poppler's `pdftoppm` and `pdfinfo` commands. Install Poppler with `brew install poppler` on
macOS or your system package manager. Missing prerequisites fail the full check instead of silently skipping those tests.

[tooling/check_tests.py](tooling/check_tests.py) owns the test selections, worker limits and
coverage gates used by both the local command and CI. The default runs all Python suites;
passing a suite name runs only that group and prints a reminder that the check is partial:

```sh
uv run --locked --extra dev python -m tooling.check_tests core
uv run --locked --extra dev python -m tooling.check_tests ui
```

The `ui` command runs two disjoint groups, `ui-opened` for opened-backup journeys and
`ui-other` for the rest of `tests/ui`. CI runs the groups in parallel. The full check requires
fresh branch data from both groups, Core and Rendering before combining coverage.

On macOS and Linux only one run of this command is at work at a time, across all checkouts and
worktrees of a user: a second one says which run it waits for and starts when that one ends. Direct
`pytest` commands do not wait, so keep them small while a check is running.

Use targeted `pytest` commands during development, then the full command before pushing. UI
copy also appears in task results and integration tests, so a passing UI suite alone does not
verify a wording change. Report which suites ran; do not describe a selection as "all tests".
Keep exact-copy checks for recovery instructions whose meaning matters. When editing those
instructions, update the expected text and retain the checks for output, state and error handling.
Do not import production messages into test expectations, which would make both change together.

The [CI workflow](.github/workflows/ci.yml) selects short documentation checks when a pull request
changes only root Markdown files, Markdown under `docs/`, the README media under
`images/readme/`, or the named README logos and media guides in
[`ci_plan.py`](tooling/release/ci_plan.py). It checks spelling and that the repository and package
README files are present and nonempty, without installing the app or building packages.
Demo scripts, application icons, source code, tests, dependencies, CI files
and any unrecognized paths run the full checks. Mixed changes also run the full checks.
`docs/format_rationale.md` also keeps full CI because a test validates its recovery phrase example.
Release notes under `docs/releases/` run the checks that validate published release text.
Every push to `master` requires full CI because a release depends on its successful push run.
Scheduled and manually dispatched runs and unknown or empty comparisons also use full CI.
The required `ci-gate` rejects failed, cancelled, missing or unexpectedly skipped jobs.

Full CI retains separate platform runs, the PDF review matrix, JavaScript/browser tests,
packaging checks and dependency audits. The local Python command does not replace those gates
or reproduce another operating system.
Dependency audits cover the locked runtime, development, and build packages and fail on any known
vulnerability. The Python audit reads a fully resolved, hashed uv export without installing it
again. Dependabot updates `uv.lock` and groups security fixes separately from routine updates.
Code pull requests run every unit, integration, UI and rendering test on Linux with Python 3.14.
Pushes to master, scheduled runs and manual runs also exercise these suites on macOS and Windows
with Python 3.11. The Linux run collects application and document-inspector coverage
together, then checks the application, the terminal app and the document inspector separately
against their thresholds (85%, 85% and 45%). Python 3.14 lets coverage
use `sys.monitoring` for both lines and branches. Reporting does not rerun tests.
Python lint, formatting, type checking, and spelling share one CI job with separate result steps.
Each platform, E2E, and terminal snapshot run reports its 30 slowest tests and uploads JUnit
timings for seven days. Failed terminal snapshots also upload their received SVGs.
Job summaries group test time by subsystem and list the slowest cases. These totals include setup
and teardown and are summed across workers, so they can exceed elapsed time. To read a downloaded
JUnit report locally, run `uv run python scripts/summarize_test_timings.py <report-directory>`.

For a quick unit pass, run `uv run --locked --extra dev python -m tooling.check_tests fast`.
It skips cases marked `slow`, including expensive desk, document, scanning and encryption tests.
Use a targeted selection when editing those paths. The `core` group runs every unit and integration
test, including all slow cases.

Choose the smallest suite that exercises the change:

| Directory | What it tests |
| --- | --- |
| `tests/unit` | Core rules, parsers, crypto, services and desk components |
| `tests/ui/desk` | The terminal app: screens, controls and dialogs |
| `tests/rendering` | PDF generation, layout, printed content and scan validation |
| `tests/integration` | Backup/recovery workflows and Python/browser integration |
| `tests/e2e` | Command-line round trips and frozen released-backup compatibility |
| `tests/visual` | Terminal screenshots and responsive layout checks |

Shared render cases must retain their
content, geometry, decoding and appearance checks; tests that damage a PDF need private copies.

Tests should fail when the behavior they protect breaks. Check output content, state changes,
or failure handling; avoid tests that only construct a dataclass, repeat source code, or check
that an old module was deleted. Keep rendering cases in the shared template matrix where possible.
Released-backup fixtures must remain unchanged.

For a quick check of native paths, file publication, worker limits, and UI event handling, run:

```sh
uv run --locked --extra dev python -m tooling.check_tests portability
```

Code pull requests run this selection on Linux, macOS and Windows with Python 3.11. Other full
runs use the selection on Linux to check the minimum supported Python version. On macOS and
Windows the full groups already exercise these tests on 3.11. Mark a test `portability` when it
covers a platform boundary or an asynchronous UI regression and is fast enough for this check.
For repeated desk flows keep one representative journey here. Run every variation in the
regular groups.

Place unit tests under the package they exercise, for example `tests/unit/jobs/add_files/`.
Desk unit tests live in `tests/unit/app/`. Use `tests/ui/desk/` for interactions with mounted
screens and widgets. A focused pass can combine directories from both groups.

Use ordinary `async def test_...` functions for async tests. pytest-asyncio manages each test's
event loop. Keep actions and assertions together in the test. Use a fixture or an async context
manager for setup and cleanup that multiple tests share. Keep helpers independent of the suites
that use them. Avoid circular imports.

Run all desk tests with the `ui` group. Use the driver in `tests/support/desk.py` and wait for
observable events instead of sleeping for a fixed time.
For background workers, use the bounded wait `Desk.until` in `tests/support/desk.py`.
Wait for the state change the test needs, such as a completed worker. Use the `set_home` fixture
for home-directory overrides; unittest-based tests use `tests.support.commands.home_environment`.

Layout suites can opt into `reuse_qr_images` to reuse identical payload/configuration images.
`rendered_sample` supplies a private copy of a shared sample PDF for output-validation tests.
Keep the image cache out of codec tests. Tests that alter the renderer must render a fresh PDF
instead of using `rendered_sample`. Check geometry on the layout plan and use `printed_pages`
for painted text and placement. Keep whole-page decoding and pixel checks for supported
documents, capacity limits and physical output failures. PDF appearance validation stays
in a fresh, resource-limited process. Its imports must not load the renderer or configuration editor.

Run the golden and visual suites in parallel workers with these commands.

```sh
uv run --locked --extra dev python -m tooling.check_tests e2e
uv run --locked --extra dev python -m tooling.check_tests visual
```

Rendering and E2E use `--dist loadgroup` to share sample PDFs by design and replacement
sheets by issued set. Use the public jobs for format matrices and real subprocesses for
command behavior and representative complete journeys.
The worker count is bounded because recovery uses substantial memory. Use `-n 0` for a serial run.

Repository hooks are available with `uv run pre-commit run --all-files`. Commit hooks include
static Python and kit checks plus a small format test selection. They do not run the full suite.
To run the full Python check automatically before each push, install the optional push hook:

```sh
uv run pre-commit install --hook-type pre-push
```

The full check writes separate JUnit reports, coverage inputs and a JSON report for each coverage
gate under `test-results/`. A failed suite or coverage gate makes the command fail. Other suites
still run so one failure does not hide the remaining results.

### Python readability

Ruff checks common mistakes, outdated syntax, unnecessary `else` branches, unused suppression
comments, and function complexity. Pylint checks duplication and deeply nested blocks. Both are
required checks in CI and pre-commit; their settings live in [pyproject.toml](pyproject.toml).
Pyrefly remains the type checker, and Ruff remains the only formatter.

Review each finding before changing code. Complexity thresholds identify functions worth reading;
splitting a function into trivial helpers just to pass a limit makes it harder to follow. Fix one
coherent area at a time, verify its behavior, and keep the resulting changes reviewable.

### Browser kit

Edit the source under `kit/`. From that directory, run:

```sh
npm run lint
npm run format:check
npm test
```

When checking the generated browser app or packaging, rebuild with `node build_kit.mjs`. Install
the test browsers with `npx playwright install --with-deps chromium webkit`, then run
`npm run test:browser`. The shared smoke tests open local HTML files in both engines and restore
frozen older backups and a compressed update chain. To check another engine, install it with
`npx playwright install firefox` and run `npm run test:browser -- firefox`.

The build creates the default and scanner bundles under `src/ethernity/resources/kit/`.
Do not edit or commit these generated HTML files. CI generates them for packages and releases.

Both variants compile the page and recovery worker together. The page starts a worker from the
same inline script, so shared crypto code is stored only once in the HTML. Keep decryption and
update reconstruction in that worker; the page handles input, scanning, and results.

### Rendering and terminal UI

The [PDF template guide](docs/render_templates.md) covers adding a design and the shared
rendering engine.

For PDF layout changes, run:

```sh
uv run python scripts/render_visual_baselines.py --output-dir ./tmp/render-review --rasterize never
uv run pytest tests/rendering/test_original_render_designs.py tests/rendering/test_render_visual_baselines.py -n 2 -v
```

Inspect the generated PDFs. For terminal layout changes, run `uv run pytest tests/visual -n 2 -v` and
follow the [visual review workflow](tests/visual/README.md#review-workflow). Update visual baselines
only after reviewing the intended change. The `render-visual` CI job checks terminal snapshots.
The rendering suite checks the PDF matrix and compares approved artwork on the same prints.
The Linux job installs Poppler and requires scans of the composited pages.
Python/browser interoperability tests also run in the platform suites. The `kit-verify` job runs
the JavaScript tests and generated-bundle browser checks.

### Formats, cryptography, and recovery

Test both successful recovery and rejection of invalid inputs. Explain changes to authentication,
resource limits, or access to secrets in the pull request. Run the relevant integration, E2E, and
Python/browser compatibility tests as well as unit tests.

Released v1.0 and v1.1 golden fixtures must remain unchanged and continue to recover. Do not
regenerate them to make a new implementation pass. Use the fixture builders for new format
fixtures and explain intentional changes to unreleased fixtures. The
[release checks](docs/release_files.md#extension-compatibility-checks) list the extension gates.

Report vulnerabilities through [Security](SECURITY.md#report-a-vulnerability).

## Update the documentation

Keep examples aligned with the app and commands. Each document has a different purpose:

| Change | Document |
| --- | --- |
| Installation or first use | [README](README.md) |
| Command procedures | [Advanced operations](docs/advanced_operations.md) |
| Encoded data or decoder rules | [Format specification](docs/format.md) |
| Update output, recovery, replacement shards, or Rebuild requirements | [Update and recovery rules](docs/extension_publication_rules.md) |
| Reasons for a design choice | [Design decisions](docs/format_rationale.md) |
| Reader or writer compatibility | [Compatibility history](docs/format_history.md) |
| Distributed files or release verification | [Release files](docs/release_files.md) |

For a compatibility change, update the applicable specification and describe old-reader and
new-reader behavior under the unreleased version in the history. Until a version is assigned, use
`Next release`. At release freeze, use the product version with an explicit `unreleased` label;
replace that label with the tag date after release. Update an existing unreleased entry when the
same feature changes during development. Preserve released entries and dates.

Keep development chronology, source-file inventories, and purely editorial changes out of the
compatibility history.
