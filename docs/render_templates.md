# PDF templates

All five designs use the same rendering engine. Their artwork lives in `style.json`;
`design.json` declares supported document types and minimum paper dimensions. Neither file
contains Python, and adding a design requires no registration table.

The existing designs are part of the product. Refactoring the renderer must preserve their
appearance: typography, colors, borders, instruction panels, QR arrangements, and continuation
pages. Changes to those designs need a separate, deliberate decision.

## Add or edit a design

Copy a directory under `src/ethernity/resources/designs/`, change the name in both JSON files,
and edit the template. The renderer discovers built-in directories automatically. It also
accepts an external directory as `RenderInputs.design_name`. A page is one of the registered
papers, A4, Letter or A5: `RenderInputs.page_size`, `plan_qr_pages`, and `plan_page_elements`
refuse any other paper.

A design written for 1.2.0b1 does not load as it is: an unknown setting is refused by its
name ("Extra inputs are not permitted"), and nothing reads the older form. Settings that
placed things by hand are gone, such as `qr_capacity`, a `grid` or a `sheet` of a page, and
the recovery metadata box. Stacks measure in their place: see [Stacks](#stacks), the grid of
a stack for pages of QR codes, and [Fallback lines](#fallback-lines).

A template has three parts:

- `styles`: fonts named for their use, such as `document-title`, `metadata-label`, and
  `fallback-body`, with size, weight, color, and optional character spacing.
- `components`: reusable artwork, such as a header, QR card, or instruction panel.
- `documents`: first-page and continuation layouts for each supported document type.

A design can list JSON files in `component_sources`, each containing a `components` map.
The loader looks in the design directory first, then `resources/designs/_shared/`. Local
components override imported ones; later imports override earlier imports. Imports contain artwork only, with no nested imports;
the complete template still validates all component and style references before rendering.
Archive, Ledger, and Maritime share A5 guide sections through `kit-guide.json`. Ledger and
Maritime also share the original full-size text layout through `kit-guide-wide.json`. The
full-size designs retain their original frames, icons, cards, checklists, and text positions.
Their own styles supply the typography and colors. Instruction wording lives in
`copy_catalog.py`, including the shorter lines that fit the original layouts.

Elements have a stable key, a kind, and a rectangle `[x, y, width, height]`. Coordinates are
millimeters on the template's `reference_size`, which defaults to `[210, 297]` for A4. The engine
adapts placement to the requested paper size while measuring text with the actual font metrics
and keeping QR images square. Font sizes are physical points, not scaled page coordinates.

For example, this component prints a title using values supplied by the engine:

```json
{
  "key": "title",
  "kind": "text",
  "box": [15, 15, 180, 12],
  "text": "{copy_title}",
  "style": "heading",
  "fit": "wrap"
}
```

Text, panels, rules, lines, ellipses, paths, and QR images are shared primitives. A `group` references
a named component and supplies its position. `repeat` and `step` describe regular decoration,
such as dashed lines. A `qr_slot` gives an element one QR code of its page by number; the
other codes of a backup or kit page are the cards of its grid, which a stack lays out in the
room it has (see Stacks).

Archive, Ledger, and Maritime each share a QR card between backup and kit pages. On A4 and
Letter their room holds three columns and four rows, including the first page. Partial pages
fill from the top left without moving the remaining codes. Backup and recovery instructions appear
only on the first QR or fallback page. Kit QR pages share one layout without an instruction
card; full kit instructions appear on the final page.

Within each design, recovery documents and both shard types share fallback cards, headings,
and numbered rows across sizes. A5 uses measured cards for recovery keys and an upper-right
identity card. Shards show their number there, with the page number in the footer. Both shard
types reference the same document layout and receive their own instructions through bindings.
Kits omit backup identifiers and metadata cards. Each design shares its footer across all
document types and sizes.

Instruction cards reuse the design's typography and insets. Full-size recovery and shard
pages share a card; the shorter main card leaves room for four QR rows. A5 main and recovery
pages share a full-width card, while shard instructions fit beside their QR code.
`instructions_text` supplies brief scanning copy where available, otherwise the document's
full instruction lines. The individual `instruction_N` bindings remain available for step lists.

Define a shared section once in `components`, then reference it from each page that needs it:

```json
{"key": "footer", "kind": "group", "ref": "footer", "box": [0, 0, 0, 0]}
```

Group coordinates offset every child, including nested groups. Keep reusable instructions and
decorations relative to their group so they can appear at different positions. A repeated row
inside a repeated group can describe a dot grid without listing every dot. Keep unique artwork
in its page component; share sections with the same appearance and purpose.
A group on a page only moves its component: every element of the component needs a box of its
own. A component that must fit boxes of different sizes is held by a stack instead; see
[Stacks](#stacks). Archive uses this for one footer and one card across documents and paper
sizes; only the box of the stack changes.

Omit settings that equal the defaults in `template.py`, such as left alignment, normal font
weight, and zero character spacing. Omit `continuation` when it is identical to `first`.
Use descriptive component names and remove floating-point arithmetic noise from coordinates.
Check any coordinate changes against the original-design fixtures.

For text that follows a variable-length heading, `after` names an earlier element in the same
component and `gap_after` sets the minimum gap in millimeters. The original position is retained
when the heading fits. `max_lines` is the most lines a text may take; `scale_height` lets
instruction boxes fit within their allotted space on smaller paper.

Document layouts declare the content areas they need. A recovery page is laid out by
[stacks](#stacks) among its elements. The recovery facts, what stands between them and the
fallback text, and the stack that takes the fallback lines are children of one stack, so facts
that need more lines push the text down and leave it fewer rows, and short facts give the room
back. A page whose facts stand below the text is the same stack in the other order. The facts
bind `{passphrase}`, `{quorum}`, `{signing_public_key}` and `{signing_public_key_inline}`, the
labels `{passphrase_label}` and `{quorum_label}`, and `{passphrase_guidance}`; a value that is
not printed is empty, so `visible` hides its field. A continuation page that shows the facts
again has them among its own elements; a passphrase that has pages of its own is left out
there. The stack that takes the fallback text has `lines` in place of children, on the first
page and on the pages after it; see [Fallback lines](#fallback-lines). `recovery.passphrase`
gives the `width` and `height` a passphrase has among the facts, and the `page` that one too
long for them continues on: its room there is the box of the text that prints
`{continuation_text}`, so that text stands outside a stack.
Inventory tables measure each row and paginate without truncating descriptions. Templates
choose appearance; the engine owns encoding, content measurement, pagination, and payload
accounting.
A sheet is one [stack](#stacks) among the elements of its page that holds the QR code and the
fallback text. The stack that takes the text has `lines` in place of children. The QR code
fills what the text leaves, down to its `min_height`, so the text of a large payload takes
room from the code and not the other way round. QR frames and corner marks belong in the same
`qr_slot` group.

`src/ethernity/render/template.py` defines the settings. Unknown fields, invalid colors,
non-finite dimensions, missing styles, and cyclic component references are rejected before
rendering. Text fitting is explicit: `fail`, `wrap`, or `shrink`, with a readable minimum size.
Impossible page layouts raise an error.

Use named bindings for variable content. Never paste sample IDs, recovery phrases, payloads,
quorum values, or page counts into artwork. Document behavior comes from typed
`RenderInputs.doc_type`, `origin`, and `recovery_meta`, not displayed text.

## Shapes

A `path` draws filled or stroked outlines:

```json
{
  "key": "leaves",
  "kind": "path",
  "box": [15, 40, 20, 20],
  "fill": "#1e823c",
  "stroke": "#0b3d1a",
  "line_width": 0.15,
  "path": {
    "proportional": true,
    "outlines": [
      [[10, 20], [2, 16, 2, 8, 8, 4], [12, 8, 14, 14, 10, 20]],
      [[10, 10], [14, 8, 18, 5, 20, 0], [15, 1, 11, 4, 10, 10]]
    ]
  }
}
```

Each outline starts with a point, measured in millimeters from the top left corner of the box.
Two more numbers draw a straight line to that point. Six numbers draw a cubic curve: two control
points and the end. A polygon is an outline of points only. One element holds up to 2,000
segments, so a drawing with many leaves is one path, not hundreds of lines.

Outlines are closed and need `fill`, `stroke`, or both. Set `closed` to `false` for an open line,
which takes a stroke and no fill. Outlines that overlap are all filled. To cut a hole, draw the
inner outline in the opposite direction.

The outlines must stay inside the box; the control points of a curve may lie outside it. No
number of an outline may be further than 10,000 mm from zero. Like a panel, a path is stretched
with the page, and with the stack that gives it its size. `proportional` keeps its shape and
centers it in the box instead.

Half of the line width counts toward the edge of the page. The renderer rejects a path that is
drawn after a QR code if their bounds overlap. A ring around a code is therefore placed before
the code.

## Several styles in one text

A text element can hold `runs` instead of `text`. Each run is printed in its own style:

```json
{
  "key": "quorum",
  "kind": "text",
  "box": [120, 40, 60, 14],
  "style": "body",
  "fit": "wrap",
  "runs": [
    {"text": "{shard_threshold}", "style": "numeral"},
    {"text": " of "},
    {"text": "{shard_total}", "style": "numeral"},
    {"text": " sheets restore this backup."}
  ]
}
```

A run without a style takes the one of its element. Runs follow each other without a gap, so
write the spaces between words in the text of a run. Each run can have bindings; one with an
empty value prints nothing.

Text sizes do not shrink with the page, so the box needs room for the largest style and the
longest value. This one holds a `numeral` style of about 20 pt on A4, Letter, and A5, also when
both numbers have two digits.

The runs of a line share a baseline, and the line is as high as its tallest run needs. `align`,
`max_lines`, and `line_height` work as in plain text. With `fit: "wrap"`, lines break at spaces
in any run, but not where two runs meet inside a word. With `fit: "shrink"`, all runs keep their
relative sizes until the smallest reaches `min_size`. A run of spaces only does not count.

Recovery values with `metadata` take plain `text`, because the engine measures and checks
them. Fallback lines are not text of the design at all: see [Fallback lines](#fallback-lines).

## Turned text

`angle` turns a text element, with its lines or runs, by any number of degrees:

```json
{
  "key": "spine",
  "kind": "text",
  "box": [8, 250, 200, 6],
  "angle": -90,
  "text": "{doc_id}",
  "style": "label",
  "fit": "shrink"
}
```

Positive angles turn clockwise, so `-90` reads upwards. The box describes the text before it is
turned: width, wrapping, shrinking, and alignment work inside it as usual. It turns about its
top left corner, or about `pivot`, a point measured in millimeters from that corner. The example
takes the space from 50 to 250 mm down the page and from 8 to 14 mm across.

The angle stays the same on every paper size. The pivot moves with the page, and the box is
scaled in the direction that it is read. A stack that gives the text another size changes the
box before it is turned, and the pivot keeps its place within it. It cannot follow another
element with `after`.

The renderer compares each letter of turned text with the other text and the QR codes on the page
and rejects a page where they overlap. Free space beside a tilted line can be used.

## Text on a circle

`arc` prints one line of text along a circle:

```json
{
  "key": "seal-text",
  "kind": "text",
  "box": [130, 20, 60, 60],
  "text": "{doc_id}",
  "style": "label",
  "align": "center",
  "fit": "shrink",
  "arc": {"center": [30, 30], "radius": 24, "at": -90, "sweep": 200}
}
```

`center` and `radius` are in millimeters, with the center measured from the top left corner of
the box. `at` is the place on the circle where `align` starts, centers, or ends the text: 0 is
the right, 90 the bottom, and -90 the top. `sweep` is the largest part of the circle, in degrees,
that the text may take.

Text reads clockwise with its feet toward the center. For text at the bottom of a circle that is
read from left to right, set `direction` to `counterclockwise` and `at` to 90. The letters stand
on the outside of the circle; `side: "inside"` puts them within it. With the same radius and
side, two texts in opposite directions fill the same band.

All letters must stay inside the box. `fit` is `fail` or `shrink`: a line cannot wrap, contain a
line break, or have `runs`. On a paper other than the one that the template is drawn for, and
in a stack that gives it another size, an arc behaves like a `proportional` path. The rules for
turned text about `after` and overlaps also apply here. A QR code or other text can stand inside
a ring of text.

## Stacks

A `stack` places its children one after another, each after the one before is measured, so a
value that needs more lines pushes what follows it. Its settings are under `stack`:

```json
{"key": "facts", "kind": "stack", "box": [20, 30, 80, 0], "stroke": "#bbae9c", "min_height": 12,
 "stack": {"gap": 2, "padding": [1, 3, 1, 3], "children": [
  {"key": "label", "kind": "text", "text": "{document_id_label_upper}", "style": "label",
   "fit": "shrink", "height": 3.5, "margin": [0, 0, 1, 0]},
  {"key": "value", "kind": "text", "text": "{doc_id}", "style": "body", "fit": "wrap"}
]}}
```

- `direction` is `down` (the default), `across` or `layers`. `gap` lies between children,
  `padding` inside the stack; `padding` and `margin` are four lengths: top, right, bottom, left.
- `align` places children across the stack and `justify` along it, when there is room to
  spare: `start`, `center` or `end`.
- A child has no `box`. It has `width` and `height` instead: a length, `"content"` for the
  size of its text, or `"fill"` for the room that is left. Without them a child fills the
  stack across and is as long as its content along it. Children that fill share the room by
  `share`. `min_height` is the least height of a child or of a stack.
- Children are text, panels, rules, ellipses, hatching, images, groups and other stacks. A
  shape has no content, so it needs a length, or `"fill"`, along its stack.
- A `group` child is its component laid out as layers. With `qr_slot`, a group or an image
  shows that QR code. An image without a size is the largest square that its room holds, at
  the top, on the side of its `align`.
- A child takes no `after`: it follows the child before it. Only a child with a `box`, in
  layers or in the component of a group, takes `repeat` and `step`.
- `hatch` draws slanted lines in the color of its `fill`, `line_width` wide and `spacing`
  apart, over the room it is given.
- A child with `visible` that is not shown takes no room and no gap. A stack with nothing to
  show prints nothing, and so does a component whose elements are all left out, whatever
  height it is given.
- A stack with `stroke` or `fill` draws a panel behind its children, with `line_width` and
  `radius`.

In `layers` the children lie over each other, each in the stack by itself. A child fills the
stack inside its margin. With a `width` or `height` it is that large, placed by `align` and
`justify`, and never larger than the stack. With a `box` it keeps that place and size, counted
from the corner of the stack; a negative offset reaches out of the stack. Layers may also hold
a `path` and a `line`, whose points count from the same corner. A stack of layers without a
height is as high as the highest of them. This is how a card is made: a panel that fills, and
the content over it.

```json
{"key": "card", "kind": "stack", "box": [14, 200, 182, 0],
 "stack": {"direction": "layers", "children": [
  {"key": "panel", "kind": "panel", "fill": "#ffffff", "stroke": "#bbae9c"},
  {"key": "rail", "kind": "rule", "width": 1.2, "fill": "#2b3f46"},
  {"key": "text", "kind": "stack", "stack": {"padding": [2, 3, 2, 4], "children": [
   {"key": "value", "kind": "text", "text": "{doc_id}", "style": "body", "fit": "wrap"}
  ]}}
]}}
```

The `box` of a stack is in template coordinates and scales with the page like any other. Every
length inside a stack is in printed millimeters and does not scale, like the size of text.
`"scale": "page"` changes that for a stack and the stacks inside it: their lengths then follow
the page, across by its width and down by its height, like a box. Use it for a part that was
drawn to fill the page, such as a sheet. A stack inside it returns to printed millimeters with
`"scale": "none"`. The `min_height` of a stack is one of its own lengths and scales as they
do. The size of text never scales.

A box with zero height is as high as the content, and at least `min_height`. With
`"anchor": "bottom"` the stack ends where its box ends and grows up the page; a box with a
height is then the most it may grow. A box with a height is an error when the content needs
more.

A stack with `rows` in place of `children` is filled by the document: `rows` names an element
for each kind of row, and the engine makes one from it for each row it prints. A page has one
such stack, and its height is the room the rest of the page leaves it.

An inventory page has this kind of stack, with a `box` that is the room of its table. The
engine makes a `row` for each component, with the bindings `{identifier}`, `{detail}` and
`{status}`. A row is as high as its content, so give it the `min_height` of a row of the
table; text that wraps makes its row higher and moves the rows after it. When the next row
has no room, it starts the next page. `empty`, when the stack names it, is printed in each
place for a row that the page has left. A rule between rows belongs to the row, so that it
moves with it.

A stack with a `grid` in place of `children` shows the QR codes of a backup or kit page as
cards, in the room the rest of its stack leaves it. The design says what a card is and how
small it may be printed. The engine counts the columns, the rows and the codes of a page from
the room, so no template names them.

```json
{"key": "body", "kind": "stack", "box": [14, 43, 182, 234], "stack": {"scale": "page", "children": [
  {"key": "codes", "kind": "stack", "height": "fill", "stack": {"grid": {
    "card": {"key": "qr", "kind": "group", "ref": "qr-card"},
    "largest": [58.4, 57], "smallest": [58, 53.5], "gap": [3.4, 2]
  }}}
]}}
```

- `card` is the element made for each code: a group or a stack, without a `box`, a size or a
  `qr_slot`. Its image shows the code, and its texts have the bindings of that code, such as
  `{segment_number}`.
- `largest` is the width and height the card is drawn for. It is a length of the stack: with
  `"scale": "page"` it follows the page, as `gap`, `padding` and `grid_step` do.
- `smallest` is the least width and height a card is printed at, in printed millimeters on
  every paper.
- `gap` lies between the columns and between the rows.
- `horizontal` and `vertical` place the cards when there is room to spare: `start`, `center`
  or `space_between`. With `reserve_rows` the rows of a page that is not full stand where
  those of a full page do.
- `background`, `border`, `rule`, `border_width`, `grid_step` and `padding` draw a ruled panel
  behind the cards that a page prints.

The room holds as many columns and rows as fit at the `smallest` size with the gaps between
them. A card is then its share of the room, and no larger than `largest`. A card smaller than
`largest` has its drawing made smaller with it; its code stays square. On a page larger than
the design is drawn for, `largest` grows with the page and `smallest` does not: once another
column or row fits, the page holds more codes instead of larger ones. A design that wants
fewer, larger codes there gives a larger `smallest`.

A stack with a grid takes no `direction`, `gap`, `align`, `justify` or `column_gap`. Cards
have no content to measure, so as a child it has `"height": "fill"` or a length, and at the
top level of a page a `box` with a height. A page has one grid.

A page shows the codes of its `qr_slot` elements first, numbered from zero without a gap,
then the cards of its grid. A first page with one large code and a row of cards below it
holds one code more than the row. A document is cut into pages by what its first page and
its later pages hold. A page that does not hold one card at the `smallest` size is refused
with the names of the design, the document and the paper; a card is never printed smaller.
A backup or kit page without a slot and without a grid is refused in the same way.

`plan_qr_pages(design, paper, doc_type)` in `backend_dispatch.py` gives this measure without
rendering: the codes each page holds, the pages of a document with a given number of codes,
and the square of each code on a page. The renderer cuts the pages with the same function,
so a count taken from it is the count that is printed.

`plan_page_elements(design, paper, doc_type, values, page_number=, page_count=, codes=, rows=,
recovery_meta=)`, beside it, gives the elements of one page of any document where the design
puts them: each text with the names of its words, what it says, its colour and how it is set
(`setting`: the height of its letters and lines, its side, and whether it wraps), each panel
and rule with its colours, and each code with its square. It is for a picture of a page before
the document exists, and nothing outside the renderer needs to read a template for one. The
page is laid out by the engine that prints it. Three things it cannot know are settled as
follows. A word that is not in `values` prints as a dash, or as 0 where the design asks for a
number, an element that is shown only with that word is left out, and a text that prints it
says nothing. The details of a recovery
document are words too: `recovery_meta` gives them as the renderer makes them. `rows` is how
many rows the document has for the page: lines of text for a recovery document and for a
sheet, below the one title of a sheet, and components for an inventory; without it they fill
the page. This matters for a sheet: some designs print its code lower or larger above a
shorter text. The rows are apart from the elements: `rows` of the result has the elements of
the rows of an inventory and the names over the columns of a fallback text, and `columns` the
place, the line height and the colour of each column of that text. Lines, the background of a
grid, the titles of the parts of a fallback text, and what is drawn behind its single lines
are not listed.

`plan_document_words(doc_type, origin=, shard=, recovery_meta=)`, beside them, gives the words
for `values` that are known before a document exists: its copy and its instructions by their
names in a design, each once more in capitals under its name with `_upper`, as the renderer
makes them for a printed document. The ID of a document, its date, the name of the program
and the numbers of a shard are not among them. A kit index says what to keep it apart from by
the documents in its rows; before it exists these words are the ones of an index that lists
shards.

### Fallback lines

A stack with `lines` in place of `children` prints the fallback text of a recovery document
or of a sheet. One component makes every row of it, in every design and on every paper. A
design says how the rows look. It has nowhere to say where the number or the words stand, how
many groups a line has, or how many lines a page holds: those are measured.

```json
{"key": "fallback", "kind": "stack", "box": [14, 80, 182, 190],
 "stack": {"scale": "page", "column_gap": 4, "lines": {
  "style": "fallback-body",
  "number_style": "fallback-number",
  "title_style": "fallback-title",
  "padding": [0.85, 3, 0.85, 3],
  "gap": 2,
  "rule": "#e5e7eb",
  "sizes": [{"font_size": 8.5}, {"columns": 2, "font_size": 6.5}]
}}}
```

A row is a stack across: the number of the line, `gap`, the words, and the element `after`
them if the design has one.

- The number starts the row, after its left `padding`, in a column of its own. The column is
  as wide as the longest number that the page prints, measured in `number_style` with the
  widest digit, and never narrower than two digits; numbers end at one edge. A text with
  10,000 lines needs no setting for it: the column is wider and the lines are shorter.
  Without `number_style` the lines are not numbered and the words start the row.
- The words take the rest of the row. A line holds as many groups of four letters as fit the
  measured width of the words at the printed size, less `safety` (0.2 mm unless set). A
  wider paper prints longer lines, a narrower one shorter lines; nothing is made smaller to
  fit, and nothing is left out.
- A row is as high as its text and its `padding` over and under it. There is no row height
  to set. Number and words stand on one baseline, and the line stands in the middle of the
  padded row whatever letters it has.
- `padding` and `words_padding` are top, right, bottom, left. Lengths across follow the scale
  of the stack. Lengths down are printed millimeters, so a row is as high on every paper.
  With `scale_height` a row is lower on paper that is lower than the drawing, by as much as
  the paper: the text keeps its size and the padding around it gives way. A row is never
  made higher.

The other settings are the look of the rows:

- `style` is the style of the words, `title_style` that of the heading of a frame.
  `title_align` is `left`, `words` (the heading starts where the words do) or `center`.
  `title_fill` and `title_stroke` draw a panel behind the heading. A heading row is as high
  as a line row, or as its own text if that is higher.
- `rule` is the color of a rule under each row, `rule_width` its thickness.
- `words_fill` and `words_stroke` draw a panel behind the words, `words_padding` lies between
  that panel and the words, and `line_width` is the stroke of the panels.
- `after` is an element that ends each row, such as a box to tick: a stack child with a
  `width` in millimeters.
- `head` is a row over the lines of each page that names the columns: `number`, `words` and
  `after` are its texts, `style` their style, `padding` the room over and under them. Its
  height is taken from the room of the rows, and the column of numbers is at least as wide
  as its name.
- `section` is an element drawn behind the rows of one frame on a page, from its heading to
  its last line there, which makes them a card. `section_gap_rows` keeps that many empty
  rows between two frames on a page; the gap counts in pagination and is left out at the
  start of a page.
- The rows are made before their pages are counted, so `after`, `head` and `section` cannot
  print `{page_number}` or `{page_count}`: a design that asks for it does not load. A text
  of the page outside the rows prints them.
- `fill_rows` shares the room that is left on a page among its rows. `empty_rows` prints the
  rule of a row in every place of the page that holds no line, so that a ruled page is
  ruled to its end.
- `section`, `section_gap_rows`, `fill_rows` and `empty_rows` are for the pages of a recovery
  document. A sheet takes them and prints the same without them. `row_gap` of a size is for a
  sheet: a recovery document prints the same with any.
- `sizes` lists the sizes the text may be printed at, each with `font_size` and `title_size`
  in points (not under 6), `columns` (1 or 2), its own `padding`, and `row_gap` under each
  row. Without `sizes` the text has the size of its styles in one column. A set `font_size`
  scales the numbers with the words, but not under 6.5 pt. `column_gap` of the stack lies
  between two columns. `balanced_columns` fills the columns of a sheet evenly.

A sheet prints its text on one page: the engine takes the first of the `sizes` at which all
lines fit the room of the stack, and refuses a sheet whose text fits at none of them. A
recovery document continues on further pages: it takes the first size at which a line holds
one group. Each page has lines as long as its own stack and its own numbers leave room for:
a continuation page with a wider stack prints longer lines, and a page whose numbers have
three digits prints shorter lines than one before it whose numbers have two. Line numbers
continue within each frame across page breaks and restart for a new frame.

A stack too narrow for one group at its smallest size is refused with the names of the
design, the document and the paper. A text of the design cannot print `{payload}` or
`{number}`, and a recovery page or a sheet whose stack has `rows` or children in place of
`lines` is refused: there is no second way to print a fallback line.

Recovery from typed text does not depend on how a line is cut: `docs/format.md` has spaces,
dashes and line breaks ignored and one leading number removed from each line. The lines of a
page can therefore be any length that fits.

With two columns the lines go down the first column and then down the second, and each
column is painted whole before the next. On a recovery page this holds for the lines of each
frame: its second column starts beside its first line. Two lines that follow each other
never stand in one row, so two lines of a frame stand under each other, not side by side.
Text copied from a row of a page arrives as one line, and recovery takes one numbered line
from each line of text: a row with lines 21 and 22 would be copied as one line that no
reader takes.

Every text that is painted is tagged in the PDF in the order in which it is painted, upright,
turned or on an arc, with one structure element for each page. A viewer that copies text, and
a screen reader, then follow that order and do not guess one from where the text stands: some
would read a column of numbers whole before the words beside it. So list the elements of a
page in the order in which they are read. A row of fallback text paints its number before its
words.

One tool is known to ignore that order. In its default mode, poppler's `pdftotext` reads a
two-column page across the columns, so text copied that way from a Forge recovery document is
refused by recovery. `pdftotext -raw` follows the painted order and recovers.

An element with `after` can follow a stack: it then follows the measured bottom of the stack.
Children are named by their own `key`, so keys are unique within a component, stacks included.

A component is checked where it is used. On a page, a group needs a box on each element of its
component, apart from nested groups and lines. In a stack, a `group` child lays its component
out as layers: an element without a box fills the stack inside its margin, an element with a
box keeps it, and an element with only a `width` or a `height` is placed by `align` and
`justify`. A footer holds a rule and a page number this way, and a card holds a panel that
fills it. A component of panels alone has no height of its own, so the child takes one from
`height`:

```json
"components": {
  "card": [
    {"key": "panel", "kind": "panel", "fill": "#f8fafc", "stroke": "#cbd5e1"},
    {"key": "rail", "kind": "panel", "width": 1, "fill": "#1d4ed8"}
  ]
},
"elements": [
  {"key": "note", "kind": "stack", "box": [10, 40, 128, 30], "stack": {"scale": "page", "children": [
    {"key": "card", "kind": "group", "ref": "card", "height": "fill"}
  ]}}
]
```

## Compact paper layouts

A5 is available throughout the app and commands through the paper-size registry. All five
built-in designs use `resources/designs/_shared/compact.json` for it. Its reference
size is `[148, 210]`. Each design supplies fonts, colors, and decoration through a
`compact_layout` entry in `style.json`. A4 and Letter retain their existing composition.

For example, an external design can select a local compact template with:

```json
"compact_layout": {
  "source": "small.json",
  "below_width_mm": 200,
  "below_height_mm": 279.4,
  "styles": {
    "compact-title": {"source": "document-title", "size_pt": 18},
    "compact-body": {"source": "body", "size_pt": 8.5}
  }
}
```

The engine selects this layout if either physical dimension is below its threshold: with the
built-in designs that is A5. `design.json` still defines the minimum supported dimensions. `source`
names a JSON file in the design directory, falling back to the packaged `_shared` directory.
Each style entry inherits a font and color from the base template and clears character spacing;
`size_pt` is optional. Components inherit from the base design, then the compact source, then
the design's compact overrides. Optional `documents` replace named entries in the compact
source. Components retain the usual group references. This needs no new Python builder.

The card of a sheet is a stack of layers: its panel fills the stack, and the stack is as high
as the rows it holds.

The compact layout uses fewer QR codes per page, a single fallback column, and measured metadata
stacks. Ordinary recovery sheets start at 8pt fallback text; unusually large sheet payloads can
use the smaller `sizes` of their lines, down to the 6pt floor, to keep one QR and its complete
fallback on one sheet. Line numbers remain at least 6.5pt. Passphrases and recovery-document
fallback continue onto extra pages without dropping content. Keep passphrase pagination and
text-box line heights equal.

Document types that share composition can use a reference such as
`"signing_key_shard": {"use": "shard"}`. The engine still supplies each document's own typed
content and instructions. Missing and cyclic references fail validation.

## Code ownership

- `engine.py` validates inputs and dispatches the shared document compositions.
- `artwork.py` resolves bindings and paints declared components.
- `flow.py` measures and places the children of stacks and cuts rows into pages: a page takes
  the rows its stack has room for, and a row that keeps with the next one never ends a page.
- `artwork_codes.py` measures how many QR codes the pages of a backup or kit hold and cuts
  the codes into pages; `responsive_layout.py` sizes the grid of a page in its room.
- `fallback_rows.py` makes every row of fallback text: the number, the gap and the words,
  and how many groups a line holds. `artwork_recovery.py` cuts those rows into the pages of
  a recovery document and `artwork_sheet.py` fits them on a sheet; neither draws a row of
  its own. `artwork_inventory.py` makes a row for each component of an inventory.
- `page_elements.py` returns the elements of one page and where the design puts them, laid
  out by the code that prints the page, for a picture of a page before a document exists.
- `document_inputs.py` builds metadata, document copy, and QR payloads.
- `fallback_layout.py` encodes fallback data and hands it out as numbered lines of the length
  each page asks for, and checks the printed lines against the data.
- `recovery_metadata.py` writes a passphrase as lines for the page that prints them: as it
  came, as wrapped words, or as numbered JSON parts that join again without loss.
- `text_runs.py` and `placed_text.py` place runs, turned text, and text on a circle.
- `components.py`, `page.py`, and `surface.py` measure and paint PDF primitives.

Add new layout behavior to these shared components with a typed setting and tests. Do not add
per-design builders, branches on design names, or another renderer alongside this one.

## Verify a change

Run the template and output contracts:

```sh
uv run pytest tests/unit/test_design_style.py tests/rendering/test_template_documents.py tests/rendering/test_template_recovery.py tests/rendering/test_template_shards.py tests/rendering/test_render_output_validation.py
```

These cover all built-in document types, supported page geometries, maximum-size sheets, long
passphrases, new templates without registration, and multi-page fallback payloads. Output checks
decode the composed QR images and extracted fallback text and compare them with the inputs.

The original-design regression fixtures compare rendered pages with the previous renderer,
including QR continuations and instruction inserts. Deliberate visual revisions have separate
references under `tests/fixtures/render/revised-designs`, with the reason in its manifest.
Those cases replace the original comparison; the historical images remain intact. Do not add
revisions merely because a refactor changes the output. Use `scripts/render_visual_baselines.py`
for PDFs, raster
previews, layout reports, and scan checks. `RenderInputs.layout_debug_json_path` adds diagnostics
without changing the document.

All built-in template fonts are embedded as subsets. Helvetica, Courier, and Times resolve to
the bundled Nimbus Sans, Nimbus Mono PS, and Nimbus Roman faces, with their original template
line boxes retained. Font files, license texts, and the pinned upstream source are under
`resources/designs/_shared/assets/fonts`. This avoids viewer-dependent font substitution and
allows the same visual references to run on macOS, Linux, and Windows.

```sh
uv run pytest tests/rendering/test_original_render_designs.py
```

Keep older backup-format fixtures and recovery tests intact. A renderer refactor is not a reason
to regenerate compatibility fixtures.
