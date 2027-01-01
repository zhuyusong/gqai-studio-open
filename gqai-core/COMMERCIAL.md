# Commercial composition

An optional `execution_program` with schema `gqai-picture-program-1.0` extends the
composition with a model-authored Canvas2D function body. It receives `ctx` and
`input`. A full `function(ctx,input){...}` expression is also accepted; async
functions are rejected because each frame must be drawn synchronously. The
input provides
(dimensions, project frame/fps/time, original picture, source, transparent
captions, optional subject, bound image/video assets and a deterministic random
function). It can draw any frame-based picture composition without a preset list.
Optional pure JSON `data` is provided as immutable `input.data`, independently of
the code. The execution runner snapshots it before the first frame.
The host separately snapshots the canonical final `asr_words` as read-only
`input.words` (`text/start_ms/end_ms`, with optional `id`). Code and program data
cannot replace this clock. Use `Math.ceil(input.words[i].start_ms*input.fps/1000)`
for a word's first frame; the standalone `PictureProgram` and `check` APIs accept
the snapshot through their `words=` keyword. Commercial render, preview and CLI
checks pass the same final clock.
Canvas code can select the explicitly loaded `GQAISans` family at weights 500
and 700, for example `ctx.font='500 48px "GQAISans"'`. Both come from the existing
Noto font resources, and execution proof records their actual paths and hashes.
The built-in host-scenes renderer retains its `GQAIHostSans` 700 contract.
`requires_subject=true` resolves the same source-bound matte used by behind text.

Programs can instead select `renderer="host-scenes-v1"` and provide typed scene
`data`, with no `code` field. This built-in renderer supports physical narrative
boards, full-frame footage and full-frame presenter cuts. See
[HOST-SCENES.md](HOST-SCENES.md) for the frame and geometry contract. Scene choices,
words, assets and timings come from the caller; Core does not interpret ASR.

Core runs the code in a separate Chromium process with network requests blocked;
frame evaluation has a five-second deadline. Assets must stay in the workspace
and match their SHA-256. Static images are decoded once at initialization;
video assets loop at the project frame rate. The output
retains source audio and passes the usual full decode, frame count and exclusive
publication checks. Browser execution uses locked `playwright-core` and an installed
Chromium browser, or `GQAI_EXECUTION_BROWSER`/`HYPERFRAMES_BROWSER_PATH`.
`python -m gqai_core.execution_program --check <plan.json>` checks representative
frames before saving a program; it does not establish visual acceptance.
Add `--all-frames` to evaluate every project frame consecutively in small browser
batches without PNG output. This uses the canonical word clock with dummy source,
captions and subject, and holds video assets at their first frame. It catches
late code exceptions but does not verify actual footage, motion or visual quality.

Core renders the fixed `gqai-commercial-composition-1.0` contract with local
Pillow glyph assets and FFmpeg. The caller owns semantic planning, ASR and sound
design. No model API is called from this module.

```powershell
$env:GQAI_WORKSPACE_ROOT = (Get-Location).Path
python -m gqai_core.commercial_render --plan plan.json --source base.mp4 --output picture.mp4
```

`render(plan, source, output, matte_map=None)` accepts a dictionary or a saved plan
path. All file inputs and outputs must stay inside `GQAI_WORKSPACE_ROOT`.
Progress goes to stderr; the CLI prints one final JSON result to stdout and exits
nonzero on failure. The output path and its `.proof.json` must be new.

The plan has `schema`, `source_sha256`, `words_sha256`, `timing_origin='final_asr'`,
`original_text`, `asr_words`, integer `width/height/fps/frames`, `events` and
`panels`. `words_sha256` is the SHA-256 of UTF-8 JSON serialized with
`ensure_ascii=False, sort_keys=True, separators=(',', ':')`. ASR words contain
`text/start_ms/end_ms` and optional `id`, and concatenate to `original_text`.
Each text event retains its exact `source_quote/source_char_range`, and begins at
its first source word's ceil-quantized frame, allowing at most one frame of
quantization difference. Source character spans cover the script exactly once,
including punctuation. Display punctuation is limited to ASCII/CJK question
marks. Explicit `representation='ordinal'` maps 第一 through 第九 to 1 through 9
or two-digit labels. A `decorative=True` event stays source-bound but is excluded
from the exactly-once coverage count. Source text and clocks are never rewritten.

Events use unique `id`, `text`, `source_quote`, half-open `source_char_range`,
`start_frame/end_frame`, `x/y/size`, and finite `role`, `layer` and `motion_key`.
`x` is the glyph left; `y` is the font baseline, in actual picture pixels.
Roles are `body/accent/risk/hero/muted/aux/outline/background`. Optional `runs`
concatenate exactly to text and choose these roles. Vertical layers use
`vertical=True` and optional `line_step`. Front/behind layers share the same
source clock. Optional inheritance fields continuously move, scale and fade an
old phrase while blending two baseline-aligned glyph assets. All frame fields
are authoritative; seconds are not accepted. The final proof records actual
font sizes, glyph baselines, padding and swept motion bounds. Width fitting may
reduce a requested size, and is disclosed; invalid vertical placement fails.
`scenes` and `sound_events` are optional caller metadata ignored by picture
rendering.

Typography requires a Chinese display-serif/utility-sans font pair. Portable
releases include the unchanged Source Han Serif and Noto Sans CJK fonts and their
OFL licenses. Core searches its adjacent `fonts` directory before system fonts;
explicit font environment settings still take priority. Core also discovers
installed Source Han Serif Heavy or supported Noto Serif CJK bold fonts and Noto
Sans CJK fonts. Set `GQAI_COMMERCIAL_SERIF_FONT` and `GQAI_COMMERCIAL_SANS_FONT`
to explicit font files to select a managed pair. Missing fonts or required glyphs
fail instead of silently changing the visual language. Proof includes each actual
font path, family/style and SHA-256.

Behind-subject text uses Core's existing RVM MatteResourceProvider. With no
`--matte-map`, the provider generates or verifies a complete current-source matte
artifact. An explicit `aperture-matte-artifact-0.1` manifest or the historical
`gqai-commercial-matte-map-v1` mapping is accepted only after source hash, clock,
geometry, ordered frame identity, gray8 PNG and every file hash are verified.
A mask file is hashed again when used. A matte for another source is rejected.

The renderer preserves every source audio stream through stream copying. It
verifies full decode, video frame count and geometry, frame rate, source/audio
format, source/plan/font hashes and matte identity before publishing. Its result
includes `output`, `output_sha256`, `proof_path`, `frames`, `media`,
`full_decode_verified=True` and `verification.passed=True`. These checks prove
media and source contracts; the caller still audits composition, emphasis and
reading rhythm. Failed rendering publishes no final video or success proof.

Planner metadata is accepted through explicit fields, retained in the canonical
plan digest and returned in proof. Top-level fields include coordinate contract,
source coverage, subject occlusion, sampled faces/evidence, visual acceptance and
layout repair notes. Events can retain scene id, semantic role, word indices,
normalized bounds and reading-region translation. Word indices must agree with
the verified source spans; coverage metadata must agree with the actual script.
Panel metadata supports scene id and front layer. This renderer does not turn
sampled-face evidence or caller visual-acceptance metadata into visual approval.

`PictureProgram.draw(..., capture=False)` still executes that exact project frame
with its current source, captions, subject and video assets in the same browser
instance. It validates the returned frame acknowledgement and omits only the
output PNG encoding and return value. Preview sampling uses this for intervening
frames; saved sample pixels and the final full renderer keep normal capture.
