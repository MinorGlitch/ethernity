# Independent Replace experiment

Can one Textual widget take an opened backup through shard selection, preview, folder checks
and review, with the same visible results and less code to maintain?

**Keep this as an experiment.** Replace can run without either panel base class. The new
choice logic is smaller, but independent review and its connection to the desk consume most
of the saving. Adopting this version would leave two ways to handle the same review behavior
while Add, Restore and Rebuild still use the existing one.

## Run it

From the repository root with the project's development environment installed, run any of the
following. Each command copies the current source to a temporary directory, substitutes the two
Replace files there and applies `host.patch` there. It leaves the working desk untouched.

```sh
.venv/bin/python experiments/replace/run.py size
.venv/bin/python experiments/replace/run.py compare
.venv/bin/python experiments/replace/run.py test
.venv/bin/python experiments/replace/run.py desk
```

The interactive command launches the real app with the experimental panel. It uses real
settings and can write files if you confirm a job. The automated exercises use test data.

## Boundary

- `replace_facts.py` derives the displayed choices and arrow limits directly from the job
  request and the loaded shards. An edit calls the job's setters. There is no table of
  per-choice callbacks.
- `replace.py` uses a Textual Vertical, reactive values, messages and exclusive workers.
  It keeps the request in the desk. It still has to order rapid edits, distinguish changes
  that affect pagination from changes to the folder, wait for a count, and recheck the
  destination before review. A pending review and an event for the count coordinate that work.
- `host.patch` connects the widget to the existing shard reader and confirmation screen.
  The host supplies the opened backup, job request, settings, active tab, dialogs and action bar.
  Backup opening, shared visual widgets, print helpers, styles, confirmation, execution,
  result text, jobs and core are unchanged. No new shared framework is installed.
- `standalone.py` runs the widget in a plain Textual app with the desk theme and a small
  fixture for the host. It checks that neither base panel nor the opened-backup or run screen
  was imported. It changes the count, checks the review request and the absence of output,
  then calls the real job and checks all four PDFs.

## Measurements

Python lines in the working tree when the experiment was run, including blanks and comments.
The harness and this document are outside both application counts.

| File or scope | Original | Experiment | Change |
| --- | ---: | ---: | ---: |
| panels/replace_facts.py | 476 | 352 | -124 |
| panels/replace.py | 267 | 333 | +66 |
| screens/opened.py | 759 | 796 | +37 |
| Entire desk | 31,868 | 31,847 | -21 |

The size command also imports the panel, result text, opened backup and job handoff in
fresh processes. This loads 56 desk files originally and 50 with the experiment. The six
files no longer loaded in isolation include both base panels and the facts for Restore and
Rebuild. All six remain in the full app. The import counts describe dependencies in isolation.

## Verification

All 131 targeted tests passed. Every scripted edit and captured frame matched. The test
harness reported that 176 of 611 waits for the UI to settle reached their time limit during
the concurrent runs. No performance conclusion follows from this run.
The full repository suite was outside this experiment.

### What the comparison covers

- Seven sets of loaded recovery and signing-key shards, with 500 deterministic arrow edits
  each. Every step compares displayed rows, options, selected sheets, the serialized request
  and any refusal. This covers the single-step edits available in the UI.
- Twelve states at 116x34, 120x36 and 160x45. The comparison checks the rendered characters
  and styles across 185,568 terminal cells and the normalized SVG for each frame. It includes
  a pending count, a refused folder, changed options and the confirmation screen. It uses
  the visual test fixtures with animations disabled and writes no snapshots.
- The targeted test selection in `run.py` includes the eight approved Replace snapshots,
  late worker results, switching tabs, review during edits, dialog timing and the real
  replacement and restore round trip. The latter creates five shards, restores from three
  and compares the files byte for byte while checking the original backup is intact.

These checks sample behavior. They cannot establish equivalence for every possible input
or scheduling order. The experiment does not measure a rewrite of the surrounding desk.
