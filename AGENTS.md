# AGENTS.md

## Purpose

This file contains stable operating rules for coding agents in this repository. Keep it short,
durable, and source-linked. Do not turn it into a copied inventory of the codebase; copied
inventories go stale faster than code.

Ethernity is a Python Textual app with a small scriptable command and a browser-based recovery kit.
Treat cryptography, format compatibility, recovery behavior, rendering output, and packaging as
high-risk areas.

## First moves

- Start from the current working tree, including uncommitted and untracked files.
- Check `git status --short` before editing. Assume existing changes belong to the user.
- Use `rg`/`rg --files` for search. Read the nearby code before changing behavior.
- Prefer the narrowest change that satisfies the task and fits the structure below.
- Do not preserve a rule here just because it is written here. Verify against the source of truth
  below when a rule, command, or path looks stale.

## Source of truth

- Python package metadata, dependency groups, Ruff, Pyrefly, pytest, and coverage settings:
  `pyproject.toml`.
- Which part may import which, and the list of legacy modules:
  `tests/unit/test_layer_dependencies.py` and `tests/unit/legacy_modules.txt`.
- Scriptable task commands: `src/ethernity/run/command_registry.py` and
  `src/ethernity/run/cli.py`.
- What `ethernity run` prints: `tests/unit/run_output_is_unchanged.txt` and
  `tests/integration/run_output_real.txt`. What the desk shows: `tests/visual/snapshots/`.
- CI gates and release checks: `.github/workflows/ci.yml`,
  `.github/workflows/pyinstaller.yml`, `.github/workflows/homebrew-rehearsal.yml`, and
  `.github/workflows/homebrew-tap.yml`.
- Shared local/CI Python test selections and coverage gates: `tooling/check_tests.py`.
- Normative format specification: `docs/format.md`.
- Normative v1.2 extension publication rules: `docs/extension_publication_rules.md`.
- Format rationale and recovery guidance: `docs/format_rationale.md`.
- Format compatibility history: `docs/format_history.md`.
- Render design definitions, style settings, and capabilities:
  `src/ethernity/resources/designs/*/style.json`,
  `src/ethernity/resources/designs/*/design.json`,
  `src/ethernity/render/template.py`, and `src/ethernity/render/design_style.py`.
- Browser kit commands and dependencies: `kit/package.json` and `kit/package-lock.json`.
- Packaging contents: `pyproject.toml`, `ethernity.spec`, `tooling/release_resources.py`,
  and the release workflows.

## Working tree safety

- Never revert, reset, delete, or overwrite user changes unless the user explicitly asks.
- If user changes touch files you must edit, read them carefully and work with them.
- If unrelated files are dirty, leave them alone.
- Do not use destructive Git commands such as `git reset --hard` or `git checkout --` without
  explicit user approval.
- Keep generated or incidental metadata churn out of your patch.

## Structure

Two frontends stand on one layer of jobs, and the jobs stand on the core. Imports go down only.
This is the structure the code is being moved to, one job at a time. `jobs/<job>/` exists only for
a job that has been moved; "Legacy packages" below says where the others live until then.

```
app/desk/ (the Textual app)        run/ (ethernity run)
               \                    /
                jobs/<job>/   jobs/shared/
                        |
formats/ crypto/ encoding/ qr/ extensions/ security/ render/ config/ core/
```

- The core (`src/ethernity/formats/`, `crypto/`, `encoding/`, `qr/`, `extensions/`, `security/`,
  `render/`, `config/`, `core/`): format, recovery, crypto, extension, QR, rendering and settings
  files, with `publication.py`, `page_sizes.py` and `version.py`. It imports nothing above it. Do
  not add text or layout of a frontend to it; the layout of printed documents belongs to
  `render/`.
- `src/ethernity/jobs/<job>/`: what the program does: make a backup, restore, add files, replace
  shards, rebuild, print the kit. A job has one description of what is asked, with its checks; one
  function that does it, which begins with those checks; and one result type, which holds facts and
  no words for a screen. It raises errors and reports progress through one callback. Cancelling
  goes through `core/execution_control.py`; do not build a second way. `jobs/shared/` holds only
  what two jobs use or both frontends need, such as saved defaults. Jobs do not import `app`,
  `run`, click, rich or textual.
- `src/ethernity/app/desk/`: the Textual app: screens, widgets, pictures, styles, and every word,
  row, choice and ending that the desk shows. Between key presses it keeps the job's own
  description, not a second one. It calls a job's checks and its function directly. What only the
  desk has, such as first setup, lives here. The rest of `src/ethernity/app/` starts the desk or
  supports it.
- `src/ethernity/run/`: the Click commands: flags, reading a passphrase, and the review and
  result that only the command prints. It calls the same checks and the same function.
- The desk and the command do not import each other. What both must do alike is a check or the
  function of the job. What only one of them shows lives with that one.
- `src/ethernity/render/`: render interfaces, layout policy, design/style parsing, and backend
  dispatch. Rendering behavior should be driven by typed inputs, geometry, and style capabilities,
  not by ad-hoc style-name checks. `render/direct_pdf/` holds the direct PDF implementation; keep
  backend-specific drawing behind the local surface/component abstractions.
- `kit/`: browser recovery kit source and tests. Generated bundles are not source.
- The removed `src/ethernity/cli/` tree must not be recreated.

If a frontend needs something a job can do, call the job. If the job cannot do it yet, extend the
job. Do not reach across with string parsing, a copied rule, a new type that adapts one part to
another, or a "just this once" import.

### Legacy packages

`src/ethernity/tasks/` and `src/ethernity/workflows/` are from earlier frontends and are being
taken apart into the structure above. A job that has no `jobs/<job>/` yet lives there, and the
desk and the command reach it through them. Until they are gone:

- Change such a job where it lives today. If a new input has to go into both of its existing
  types, put it into both; do not build a third way around them.
- Do not create `jobs/<job>/`, and do not move code out of the legacy packages, unless moving
  that job is the task you were given. Jobs move one at a time, on the owner's word.
- Add no module to them and do not let them grow. The layer test holds the list of their modules
  and a ceiling for their lines; both only go down. Adding a name to the list or raising a
  ceiling is not a fix. If a repair there truly needs more lines, raise the ceiling in the same
  commit and say why in its message.
- Deleting legacy code that nothing uses is welcome at any time.
- A moved job imports from the legacy packages only the modules the layer test lists for it.

## Keeping it small

These rules exist because the code above the core grew to twice the size of the core. Each names
a cause that was found in this repository. They are for code you add or change above the core.
They are not a licence to clean up on your own, and in the core, in publication and in recovery a
check is never removed because it looks unreachable or untested: add the test, or ask.

- Code lives with its only user. It moves to a shared place when a second user exists, not
  before. Users are code in `src`, `tooling` and `scripts`. Tests are not users.
- One description of a job. Do not add a type that repeats the fields of another to cross from
  one part to the next, and no function that copies one into the other.
- One result type for a job, with only the fields that some user reads.
- A check is written once, in the job, and runs once on the way down. A frontend asks the job;
  it does not repeat the rule.
- No protocol, base class, registry, hook or option that has one case. Two cases that really
  differ earn one. A protocol that lets the core stay free of an import from above is a case of
  its own, and Textual messages are how the desk talks. A parameter that every caller leaves
  alone, or that only tests set, is not an option; tests use fixtures.
- A function that only forwards to another is not needed. Call the other.
- State is copied or frozen once, at the point where it can really change underneath, such as a
  hand-over to a worker thread, not at every call.
- Do not build a value that nothing reads or that is thrown away.
- A guard, a fallback or a branch needs an input that can reach it, and a test that names that
  input. A finding of a review is fixed at its cause, not with one more layer of defence.
- When a consumer goes (a command, a screen, a flag, an output format), everything that only it
  used goes in the same change: types, fields, events, options and their tests.
- Before adding a shared module, a package or an abstraction, name its two users. If there is
  one, write the code where that one is.

## Stable coding conventions

- Keep imports at module top level. Avoid nested runtime imports.
- Prefer explicit public exports. Do not re-export underscore-prefixed implementation functions.
- Use `ruff format` as the only Python formatter. Do not add Black.
- Keep Python line length at 100 unless a deliberate repo-wide style change is approved.
- Prefer small named functions over dense coordinators or manual spacing tricks.
- Prefer module imports over long symbol lists when importing many names from one module.
- Use blank lines for real phase boundaries such as normalize, validate, execute, and report.
- Use `# fmt: off` / `# fmt: on` only for rare cases where structure cannot be improved.
- Keep ASCII-only edits unless a file already uses Unicode or the change clearly requires it.
- In tests, replace repeated `mock.patch(...)` stacks with fixtures, focused context managers, or
  shared test setup.

## Generated files

- Do not edit generated files directly.
- Do not edit or stage generated recovery kit bundles under
  `src/ethernity/resources/kit/recovery_kit*.bundle.html`; rebuild from `kit/` when packaging
  work requires them.
- Treat `build/`, `dist/`, `kit/dist/`, `kit/node_modules/`, cache directories, and egg-info
  directories as transient unless the user explicitly asks about them.
- Golden fixtures, visual baselines and the recorded output of `ethernity run` have compatibility
  value. Released format fixtures and the original designs are never regenerated. The recorded
  output of `ethernity run` is edited by hand, as its test says. The rest is regenerated through
  the relevant scripts/tests, only when the visible change is the purpose of the work, with the
  reason given. Never refresh one to make an unrelated change pass.

## Change guidance

### Format or recovery behavior

- Update `docs/format.md` for normative behavior.
- Update `docs/extension_publication_rules.md` for published extension layout, recovery documents,
  recovery-kit, selected-version recovery, replacement-sheet, or Rebuild behavior.
- Update `docs/format_rationale.md` for rationale or operational guidance.
- Update `docs/format_history.md` only when the behavior is a compatibility-relevant delta. Before
  adding a new entry, check whether the behavior was introduced earlier on the same unreleased
  branch; if so, update that entry instead.
- Update implementation and tests in the same change. Include negative/error-path tests for parser,
  shard, recovery, or compatibility behavior.
- A rule that these documents call mandatory is checked in the job or in the core, so that it
  holds without either frontend.

### Rendering and layout

- Templates are JSON data. Keep document composition in the shared engine and add reusable
  layout features through its components and validated template settings. Do not add per-design
  Python builders or registration tables. See `docs/render_templates.md`.
- `RenderInputs` must carry explicit `doc_type`. Do not infer document type from design names and
  do not smuggle behavior through `context["doc_type"]`.
- Recovery documents must use typed `RenderInputs.recovery_meta`; do not pass recovery
  facts to the renderer as free-form display text.
- Put style behavior toggles in style `capabilities`, parsed by
  `src/ethernity/render/design_style.py`.
- Use `RenderInputs.layout_debug_json_path` for layout diagnostics. Diagnostics must not change
  render behavior.
- Layout code should fail fast on impossible pagination or zero-capacity fallback pages rather than
  loop or silently degrade.

### The desk and the command

- `ethernity` is the human Textual app. Do not reintroduce prompt-loop UI libraries such as
  Questionary or prompt-toolkit.
- Scriptable usage lives under `ethernity run ...`; use the command registry as the current command
  list.
- Use what Textual gives (widgets, bindings, screens, messages, workers, CSS) before writing a
  mechanism of your own for the same thing.
- What a job accepts and refuses is decided in the job. The words for it are chosen by the
  frontend that shows them.
- Do not write the same behavior once for the desk and once for the command. If both need it, it
  belongs to the job.

### Browser kit

- Edit source under `kit/app/`, `kit/lib/`, `kit/scripts/`, and `kit/tests/`.
- Run kit lint, format check, and tests when touching kit behavior.
- Rebuild bundles with `node build_kit.mjs` only when package/release validation requires generated
  kit resources.

### Packaging and release

- Keep package data in `pyproject.toml` aligned with actual runtime resources.
- Keep PyInstaller and release scripts aligned with generated kit and design assets.
- When release files change, update `docs/release_files.md` if user-facing expectations
  change.

## Verification matrix

Choose the smallest verification set that proves the change. Prefer targeted tests during
iteration. Before pushing Python changes, run the full local Python check below. A targeted
selection or passing commit hook is not evidence that the full suite passed. Report the suites
actually run, including any omissions. UI text changes can affect task and integration tests.

- Python lint: `uv run ruff check src tests tooling`
- Python format check: `uv run ruff format --check src tests tooling`
- Python duplication and nesting: `uv run pylint src/ethernity tooling`
- Type check: `uv run pyrefly check`
- Typos: `uv run typos .`
- Unit tests: `uv run pytest tests/unit -v`
- UI component and workflow tests: `uv run pytest tests/ui -v`
- PDF rendering tests: `uv run pytest tests/rendering -v`
- Integration tests: `uv run pytest tests/integration -v`
- E2E tests: `uv run pytest tests/e2e -v`
- Full local Python check, including integration, E2E, terminal visuals and the coverage gates:
  `uv run --locked --extra dev python -m tooling.check_tests`
- Individual CI group: `uv run --locked --extra dev python -m tooling.check_tests core`
  (also `rendering`, `ui-1`, `ui-2`, `e2e`, `visual`, `portability`).
- CLI help: `uv run ethernity --help` and `uv run ethernity run --help`
- Kit lint: run `npm run lint` from `kit/`
- Kit format check: run `npm run format:check` from `kit/`
- Kit tests: run `npm test` from `kit/`
- Kit bundle rebuild: run `npm ci` if dependencies are missing, then `node build_kit.mjs`
  from `kit/`

## When to update this file

Update `AGENTS.md` when a repo-wide, stable agent rule changes. Do not update it for local machine
preferences, temporary plans, exhaustive file inventories, stale command lists, or facts already
owned by source code, config, CI, or docs.

Before adding a rule, ask:

- Is it repo-wide rather than personal or task-local?
- Is it expected to remain true across branches?
- Is this the best source of truth, or should the rule live next to code/config/docs instead?
- Will it help agents avoid real mistakes without encouraging broad rewrites?

Remove the "Legacy packages" part, and `tests/unit/legacy_modules.txt` with its test, when
`tasks/` and `workflows/` are gone.
