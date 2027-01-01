# Host scenes

`gqai-picture-program-1.0` accepts either existing `code` or
`renderer: "host-scenes-v1"`; the two fields are mutually exclusive. Renderer
programs contain `data` and the usual hash-bound `assets`. Code programs can also
receive optional pure JSON `data` as immutable `input.data`.

The scene renderer has no script text, asset names, number of nodes or ASR logic
built into it. The planner chooses board, real footage or presenter for each cut.
The caller compiles its final ASR anchors into absolute integer project frames,
binds real assets, copies exact captions and supplies measured presenter crops.

All times use zero-based half-open frame intervals. `data.scenes` starts at frame
zero, is ordered and contiguous, and covers exactly `plan.frames`. A frame at a
scene's `end_frame` belongs to the next scene. Nodes, items and relations carrying
`first_frame` are completely hidden before it. Optional `fade_frames` controls
the reveal after it; zero reveals immediately. Items without an onset are visible
when their containing node and scene are visible. Built-in rendering depends only
on the project frame and immutable data, including backward or sparse seeks.

`data.width/height` establish design pixels, scaled once to the output dimensions.
`background` is optional. `scenes` contains unique safe `id`, `type`,
`first_frame/end_frame` and type-specific data:

- `board`: a physical `board` with `width/height`, optional `title/subtitle`,
  `transform: [a,b,c,d,e,f]`, `pivot: [x,y]`, `camera`, `nodes` and `relations`.
- `footage`: declared `asset` and optional `fit: "cover" | "contain"`; fills the
  output picture with the real image or project-clock video asset.
- `presenter`: fills the picture from the original source, without a default
  duplicate presenter window.

A board node has unique `id`, `rect: [x,y,width,height]`, optional `title`,
`first_frame/fade_frames` and `items`. Its rectangle must fit within the physical
board. Item rectangles are relative to the node. Available items are:

| type | Required fields | Optional fields |
| --- | --- | --- |
| `text` | `rect`, `text` | `size`, `color`, `align` (`left/center/right`), `italic`, `first_frame`, `fade_frames` |
| `image` | `rect`, `asset` | `fit`, `circle`, `first_frame`, `fade_frames` |
| `stack` | `rect`, `asset`, `count` | `step: [dx,dy]`, `changes: [{frame,delta}]`, `first_frame`, `fade_frames` |
| `transfer` | `rect`, `asset`, `to: [x,y]`, `first_frame`, `duration_frames` | `arc`, `fade_frames` |

Stack changes are ordered and cannot produce negative counts. Transfers move from
their rectangle to `to` during the half-open duration and then disappear; a stack
arrival can use `changes` at the exact ending frame. There is no fixed number of
stacks or transfers. Images retain aspect ratio. Text wraps and reduces its font
size to fit its rectangle without changing any characters.

Relations use `from/to` node IDs, optional `kind: "parallel" | "condition" |
"flow"` and `first_frame/fade_frames`. Both endpoints must already be visible.
Camera keys use `first_frame/duration_frames` and optional incremental `pan_y`
and `zoom`. `pan_y > 0` moves the board upward. `zoom` is an additive change to
the initial scale of 1: `.04` adds 4%, `-.04` removes 4%; `1.04` is not an
absolute scale and is rejected. Each zoom increment must stay in `[-.5, .5]`.
Smooth curves act on the complete physical board around `pivot`;
they never move the screen overlays.

Built-in board title, textures, ornaments and camera default pivot scale from
the board-width baseline of 960 pixels. Node headers and numbers scale from the
node's own 840-by-350 baseline. Explicit item rectangles are already design
coordinates and are not scaled again. This keeps the default visual hierarchy
consistent when the caller uses a smaller design canvas or unequal node sizes.
An empty node with no title and no items draws only its physical slot, without
an ordinal. Content-bearing nodes receive consecutive ordinals in data order;
empty placeholder slots do not change later content numbers, including when a
later node fills a placeholder rectangle at its own reveal frame.
An explicit text item matching the node title in its header band replaces both
the automatic title and ordinal; the item keeps its exact text, rectangle and
clock. Matching body text is still an ordinary item. Otherwise automatic headers
reserve space for the node's static non-transfer item rectangles, including the
maximum extent of stacks, and wrap or shrink within the remaining space. This
reservation includes later-revealed items so headers do not jump when they appear.
Explicit item rectangles are never moved to accommodate automatic decorations.

Global `data.presenter`, or a scene's overriding `presenter`, is either `false`
or `{rect, crop?, fit?, circle?}`. `crop` is a normalized original-source
`[x,y,width,height]` rectangle. `circle: true` clips a true circle centered in
the supplied rectangle. A scene's `presenter: false` suppresses the global window.
`data.captions` contains exact `{text,first_frame,end_frame}` entries, ordered
without overlap. Optional `reveals: [{first_frame,end_char}]` progressively reveals
the Unicode code-point prefix at the caller's exact final-ASR word frames. Reveal
frames strictly increase within the caption's half-open interval, `end_char`
strictly increases and its last value equals the complete text's code-point
count (`Array.from(text).length` in JavaScript). Before the first reveal the
caption paints nothing. Core always computes font size, line wraps and alignment
from the complete `text`, then paints only the available prefix at those fixed
positions; later words cannot move existing words. Captions without `reveals`
retain their existing whole-text display behavior. Optional `caption_style` has
`rect`, `size`, and `color`.
For captions only, a greedy wrap that leaves one character alone on the final
line balances the last two wrapped lines when both can retain at least two
characters within the supplied width. Explicit paragraph breaks are preserved.
The balance is computed from the complete caption before applying `reveals`, so
future characters remain hidden and previously revealed glyphs never move.
Subtitle rectangles must be separate from all effective fixed presenter windows.
Caption placement and window placement stay in screen coordinates outside every
board camera. Captions wrap or shrink to the available independent rectangle.
`data.label` is optional. Colors use `#RRGGBB` or `#RRGGBBAA`.

The following complete data-only program draws two arbitrary text nodes and a
conditional relation, followed by a full presenter shot. A production caller
derives the numbers and text from its own final source evidence.

```json
{
  "schema": "gqai-picture-program-1.0",
  "renderer": "host-scenes-v1",
  "assets": [],
  "data": {
    "width": 1080,
    "height": 1920,
    "presenter": {"rect": [48, 1210, 320, 320], "crop": [0, 0.2, 1, 0.7], "circle": true},
    "caption_style": {"rect": [70, 1700, 940, 150], "size": 62},
    "captions": [{"text": "这里使用最终配音的实际字幕", "first_frame": 0, "end_frame": 90}],
    "scenes": [
      {
        "id": "reasoning",
        "type": "board",
        "first_frame": 0,
        "end_frame": 90,
        "board": {
          "width": 960,
          "height": 1150,
          "title": "由当前文案决定的标题",
          "transform": [0.848, -0.0833, 0, 0.874, 230, 240],
          "camera": [{"first_frame": 45, "duration_frames": 30, "pan_y": 120}],
          "nodes": [
            {"id": "premise", "rect": [60, 285, 840, 350], "title": "前提", "items": [
              {"type": "text", "rect": [155, 150, 620, 140], "text": "当前文案中的实际前提"}
            ]},
            {"id": "conclusion", "rect": [60, 690, 840, 350], "title": "结论", "first_frame": 60, "items": [
              {"type": "text", "rect": [155, 150, 620, 140], "text": "词钟到达后才显示的结论", "color": "#E7C890"}
            ]}
          ],
          "relations": [{"from": "premise", "to": "conclusion", "kind": "condition", "first_frame": 60}]
        }
      },
      {"id": "direct", "type": "presenter", "first_frame": 90, "end_frame": 120}
    ]
  }
}
```

Unknown fields, invalid frame ranges, broken asset or node references, collapsed
camera transforms, overlapping fixed subtitle/window regions and incomplete
project coverage fail validation. Pixel tests and representative-frame checks
verify execution, not automatic visual acceptance or packaged application testing.

Host text uses a binary-loaded `GQAIHostSans` font in the isolated browser, not
an installed browser font-family fallback. Core resolves its supported bold Sans
through `commercial_typography.font_path`, checks the actual glyphs, loads the
font bytes through `FontFace` before initialization, records the SHA-256 and
rechecks it after rendering. Explicit `GQAI_COMMERCIAL_SANS_FONT` takes priority;
portable deployments put the supported Noto font in Core's adjacent `fonts/`
directory. A missing configured font, missing glyph or font load fails the render.
