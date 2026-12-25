# TUI styling

`StyledApp` owns the stylesheet manifest inherited by `EthernityApp` and UI test harnesses.
It applies the stylesheet to lazily created native scrollbars too; Textual skips normal
stylesheet registration for these widgets.

- `theme.tcss` owns native control skins, control height, text roles and shared action rows.
- `workbench.tcss` owns shared navigation, workflow and settings layouts.
- `workspace.tcss` owns the wide sidebar, continuous forms and preview panes.
- `dialogs.tcss` owns dialog/document frames and their screen-specific layout.

Keep responsive rules with their owner. Use Textual palette variables for both themes.
All task forms and Settings use single-row controls. Sidebar tasks occupy one line with a gap
when height permits. Dialog controls use three rows in tall terminals and one in short terminals.
Inputs, switches, checkboxes, radio choices and SelectCurrent use real vertical padding.
Buttons use centered content. Select labels and
arrows stay on one baseline. Compact rules preserve horizontal padding. Centered buttons use
native line padding without an extra CSS inset. Left-aligned step labels have one cell of
horizontal padding. Labels stay on one line.
Field text uses `field-text` to align with controls.
Focus uses a full-width fill and bold text. Keep both edges of focused controls flush. Never underline an entire widget: terminal renderers
underline its blank padding rows too, producing horizontal rules. Radio focus highlights the
whole candidate row; the radio mark continues to identify the committed value.
Form dropdowns use `FormSelect`, including settings, and fill their control column.
Form dropdowns and navigation menus share the popup frame, `popup-choice` padding and states
in `theme.tcss`. Each choice has one line of padding above and below its label. The whole row
is highlighted and clickable; do not insert dead spacer rows or outer vertical padding.
`FormSelectOverlay` includes that CSS padding in the measured option visual because Textual 8
omits vertical option component padding from its measurements. Prompts, values and native
search/navigation stay unchanged. Long menus scroll without shrinking their choices.
Keep space between form rows and action rows even in short terminals; scroll long forms.
Row spacing must not depend on which sibling is currently visible. Focus must not move a control.
The theme owns scrollbar widths and spacing. Vertical scrollbars reserve three cells: a
one-cell track and a two-cell inset beside the content. Do not add per-screen scrollbar sizes
or outer right padding to simulate that gap. Single-line inputs keep a zero-height horizontal
scrollbar so long values remain visible while their text scrolls.

Reserve the primary color for interaction. Headings use neutral text; warnings use orange,
errors rose, and success green, with labeled notices and borders in addition to color.
On the main screen the focused and blurred controls repaint themselves. Keep focus changes
local so Tab and F4 do not resend every line of a large terminal.
The canvas owns the page heading and fills the terminal. At 150 columns and above, the task
sidebar replaces top navigation. Every task shows its applicable sections together.
Below 150 columns the horizontal section links jump to controls within the same form.
Create backup and Restore files have a side pane for what the form cannot show: the planned
documents and the files in the selected version. At 110 columns and above it scrolls alongside
the editor. On smaller screens F4 or Preview swaps the editor for it. Escape returns to the
editor. The other tasks have no pane and no F4; never repeat form values in one.
Review, progress and results take the full workspace. Settings keeps its category links and
autosaves edits.
The editor shares a fixed action bar across tasks.
Workflow forms use open `FormSection` groups with neutral headings and thin dividers.
`FormRow` owns the shared label column, controls and notices. Values keep adjacent edit actions
unless their container is too narrow; then actions move below the value.
`ResponsiveActions` measures button labels and uses equal columns that fit the container.
Three source choices share a row at wide sizes; at intermediate sizes the primary action spans
the row above its two alternatives. Hidden actions do not reserve a column.
Rows stack based on their own width.
The workspace owns which sections belong to each step; focus routing uses that same map.
Conditional fields appear only when applicable. Files own base folders; print setup owns QR
density. Recovery separates its method, passphrase and signing-key recovery.
Use named `AppCollapsible` sections for secondary settings. Their closed titles show the selected
values; actionable warnings stay outside the collapsed contents. Edit and Fix actions expand
the target section before focusing its field. Do not reintroduce catch-all Advanced panels.
Simple passphrase and destination edits stay inline. `PassphraseInput` owns the pending edit,
masks it, clears the displayed value on commit, and lets review consume it exactly once.
Task reset discards any pending secret. File browsing remains a dialog with explicit selection.
Backup print setup groups paper, design and destination. The print overview lists the planned
documents and the QR code estimate. Open sample PDF uses the same renderer as real backups. Samples contain no selected files and live in the app cache.
Put background explanations in Help or control tooltips; keep actionable warnings visible.
A warning that only repeats a value on the same form belongs in Review, not beside the field.
Help is reachable through navigation and lists keyboard shortcuts. Workspace hints share the
fixed action row, so opening a dialog does not resize the underlying workspace.

Dialogs use `dialog`; review, progress and results use `document`, `document-header`, `document-body`
and the shared detail text classes. Keep IDs for events and queries; add ID styles only for
layout differences. Use native content-sized containers instead of repeating sizing resets.
Review and results use the shared `FormSection` and `FormRow` components inside the same
readable-width document. Headers and footer actions stay fixed while long content scrolls.
The canvas serializes document mounting and removal while preserving the underlying form. Progress locks navigation until cancellation or completion finishes. Review shows output
before other choices; results put the PDF recovery check before file-management actions.
Done returns to editing and resets a successful Backup. Show each destination once. Use normal Edit buttons and `action_grid` for groups of completion actions.

Change the owning rule and migrate its consumers together. Do not add embedded CSS, duplicate
screen skins, compatibility selectors or a second override stylesheet. Verify shared changes
against the existing production snapshots, including narrow terminals and the light theme.

Settings reuses `WorkbenchSteps` for categories. `SettingField` owns each label, control,
neutral custom marker and `InlineNotice`; `SETTINGS_SECTIONS` groups all task descriptors
without copying their defaults or validation. Settings uses one aligned form rather than
distributing short controls into unrelated columns. Its heading and footer share the form width.
Only actionable issues stay under fields, aligned with their control column.
The fixed footer shows focused-field help and save state. Numeric fields stay short, selects
fill their control column, and paths use the remaining width. Reset applies to the active category.

Keep the canvas style stable when changing tasks, opening documents or toggling the compact
preview. Change visibility on the affected panes. Restyling an ancestor can revisit every
control in cached workspaces. Focus styling belongs on the interactive control, including
the toggle title on a collapsed section. Settings mounts categories on first use and
synchronizes the visible category from task state on each visit.
