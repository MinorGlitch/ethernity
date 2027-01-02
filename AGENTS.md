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
- Import boundaries are enforced by `tests/unit/test_layer_dependencies.py`.
- Scriptable task commands: `src/ethernity/run/command_registry.py` and
  `src/ethernity/run/cli.py`.
- What `ethernity run` prints: `tests/unit/run_output_is_unchanged.txt` and
  `tests/integration/run_output_*.txt`. What the desk shows: `tests/visual/snapshots/`.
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

## Architecture

Keep three layers under `src/ethernity/`. Dependencies point down. The two frontends never
import each other. See `tests/unit/test_layer_dependencies.py` for the enforced boundaries.

```
app/desk/ (Textual)         run/ (Click)
             \             /
              jobs/<job>/
              jobs/shared/
                   |
        existing core, including render/
```

### Frontends

- `app/desk/` owns screens, navigation, first setup, choices, confirmations, progress displays,
  and every ending shown to a person. Keep the job request between key presses. Keep temporary
  interaction state with the screen that needs it. The rest of `app/` starts or supports the desk.
- Use Textual screens, widgets, reactive values, bindings, messages, workers and CSS. Avoid a
  second state store, event bus, navigation or form framework. Do not add prompt-loop libraries.
  Share widgets only after a second screen needs them.
- In the desk, task screens live in `screens/` and the tabs of an opened backup in `panels/`.
  Keep shared controls in `widgets/`, styles in `styles/` and the work from approval through
  completion in `execution/`. Widgets and execution code do not import task screens or panels.
  Derive the action bar and permission to proceed from the same facts. Never use a button or
  its text as the source of readiness.
- `app/desk/pictures/` draws facts supplied by the screen. Keep half-cell geometry in
  `pictures/layout.py` independent of painting and animation. Pictures never decide readiness,
  recovery or success.
- `run/` owns flags, passphrase input, review tables, output and exit codes for `ethernity run`.
  Use the command registry. Do not recreate `src/ethernity/cli/`.
- Both frontends call the same job checks and execution function. Each builds only the
  presentation it uses. Never parse display text to recover facts or copy business rules.

### Jobs

- Give each operation its own `jobs/<job>/` when needed. Start with one module and split only
  for distinct responsibilities. Use ordinary functions. No universal task base class, job
  registry, plugin system, or intermediate service layer.
- Keep one typed request, one set of checks, one execution entry point and one result containing
  facts read by callers. Do not mirror request fields in a frontend state, approval subclass or
  workflow input. Keep tables, rows, button labels and next-step instructions in the frontend.
- A preview may ask for checks or estimates. Execution must enforce the rules itself even when
  called directly. Check once per execution and recheck mutable conditions where safety requires
  it. Preserve overwrite consent, reviewed configuration, retries and publication safeguards.
- Capture mutable inputs when ownership changes, such as handing work to a worker. Report
  progress through one callback and use `core/execution_control.py` for cancellation. Preserve
  the boundary after which saving cannot be cancelled.
- Jobs never import `app`, `run`, Click, Rich or Textual. Use `jobs/shared/` for logic needed by
  two jobs or both frontends. It never imports individual jobs. Apply saved defaults across
  job requests in `jobs/defaults.py`. Keep single-job logic with that job.

### Core and browser kit

- Keep the core unchanged during frontend and job refactors. It owns formats, cryptography,
  recovery primitives, encoding, QR, extensions, security, rendering and configuration. It
  imports nothing above it. Printed document layout belongs to `render/`.
- `kit/` contains the browser recovery kit source and tests. Printing the kit is a Python job.

## Keeping it small

- Measure Python lines across all affected production packages, including new files. Aim for
  fewer responsibilities and a net reduction. Never trade clarity, safety or coverage for size.
- Verify direct job checks, both frontends, failures, cancellation and outputs. Preserve recorded
  CLI output and visual baselines. Use the verification matrix below and report omissions.
- Name two production consumers before extracting shared code or introducing an abstraction.
  Tests alone do not count. A protocol that keeps the core independent is a valid exception.
- Avoid forwarding functions, unused values, speculative options and test-only parameters.
  Use fixtures for test setup. A guard or fallback needs a reachable input and a test for it.
- Fix defects at their source. When a consumer goes, remove the types, fields, events, options
  and tests used only by it. Keep unrelated cleanup out of the change.
- Never remove a core, publication or recovery check because it looks unreachable or untested.
  Add a test or ask the owner.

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
- Use plain async tests with pytest-asyncio. Keep unit tests with their package under `tests/unit/`.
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

- Drive rendering from typed inputs, geometry and style capabilities. Keep backend-specific
  drawing behind the local surface and component abstractions in `render/direct_pdf/`.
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

Follow [the testing strategy](CONTRIBUTING.md#choose-what-to-test) when adding or retiring
checks. Keep each risk covered at the boundary that can detect the failure.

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
  (also `rendering`, `ui`, `e2e`, `visual`, `portability`).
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
