# Node Asset Generation Status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every story node clearly show whether its image or video is waiting, generating, failed, awaiting confirmation, or complete, with stable loading UI and direct retry controls.

**Architecture:** Derive a compact `display_state` from the persisted node/common asset state while building the canvas payload. Render that state in the existing server-generated canvas HTML, and apply the same shape optimistically after a job is accepted so feedback is immediate. Reuse the current asset job APIs, polling loop, drawer editor, and duplicate-submission protection.

**Tech Stack:** Python 3.9, standard-library `unittest`, server-rendered HTML/CSS/JavaScript, existing VibeFilming asset job API.

## Global Constraints

- Do not change generation order, model parameters, story contracts, or media paths.
- Node cards keep their current fixed dimensions.
- `submission_unknown` must never become an ordinary automatic retry.
- Polling must preserve unsaved Prompt and reference edits.
- Leave unrelated `node_modules/` untracked.

---

### Task 1: Persisted Display-State Projection

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Consumes: normalized node/common dictionaries from `ensure_asset_manifest(project_dir)`.
- Produces: `_node_asset_display_state(asset: dict[str, Any]) -> dict[str, Any]`, `_common_asset_display_state(asset: dict[str, Any]) -> dict[str, Any]`, and a `display_state` object on projected payload assets.

- [x] **Step 1: Write failing state-mapping tests**

Add table-driven tests that assert these node keys and labels: `waiting/等待生成`, `image_running/场景图生成中`, `awaiting_video/等待生成视频`, `video_running/视频生成中`, `failed/生成失败`, `submission_unknown/待核对提交`, and `done/已完成`. Assert failed nodes produce `retry_action=node_image` without a poster and `retry_action=node_video` with a poster.

- [x] **Step 2: Run the focused tests and verify RED**

Run:

```bash
.venv/bin/python -m unittest smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_node_asset_display_states smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_canvas_payload_projects_asset_display_states
```

Expected: FAIL because the helpers and projected `display_state` do not exist.

- [x] **Step 3: Implement minimal state projection**

Add helpers with explicit priority: unresolved submission, failed stage, active video, active image, valid completed video, poster awaiting video, waiting. Include `{key, label, busy, retry_action}`. Attach the result to every projected node and common asset in `build_canvas_payload`.

- [x] **Step 4: Run focused tests and verify GREEN**

Run the command from Step 2. Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add film/interactive_story_canvas.py smoke_tests/test_25_interactive_story_canvas.py
git commit -m "feat: project node generation states"
```

---

### Task 2: Node Loading, Retry, and Optimistic Feedback UI

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Consumes: `asset.display_state` from Task 1 and existing `runAction(action, nodeId, commonAssetId)`.
- Produces: `assetStateOverlay(asset)`, `setOptimisticAssetState(action, nodeId, commonAssetId)`, loading/retry markup, and spinner CSS.

- [ ] **Step 1: Write failing rendered-HTML tests**

Assert the rendered canvas contains `@keyframes spin`, `prefers-reduced-motion`, `asset-state-overlay`, `asset-state-spinner`, `data-node-retry`, Chinese stage labels, `setOptimisticAssetState`, and the drawer stage status. Assert the JavaScript binds retry buttons and calls `event.stopPropagation()`.

- [ ] **Step 2: Run rendered-canvas tests and verify RED**

Run:

```bash
.venv/bin/python -m unittest smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_canvas_renders_node_generation_feedback smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_canvas_renders_editable_node_media_controls
```

Expected: FAIL because loading overlays, retry controls, and optimistic state updates are absent.

- [ ] **Step 3: Implement stable loading overlays**

Add a CSS spinner and bottom status overlay inside the existing fixed media area. Busy states show spinner plus stage text; waiting states show stage text; failed states show a retry button; completed states render no overlay. Add reduced-motion CSS that disables rotation.

- [ ] **Step 4: Implement retry and optimistic state changes**

Bind `[data-node-retry]` to the projected `retry_action`, stop card click propagation, and submit through `runAction`. After a successful POST, immediately set the target node/common asset to its running display state and rerender without overwriting dirty drawer fields. Keep `node_video_resubmit` behind the existing confirmation flow.

- [ ] **Step 5: Show the same stage in the drawer**

Add the stage label at the top of the drawer body. Keep full errors and existing image/video commands in the drawer; use the projected retry stage to make the relevant command label explicit.

- [ ] **Step 6: Run focused tests and verify GREEN**

Run the command from Step 2. Expected: PASS.

- [ ] **Step 7: Commit Task 2**

```bash
git add film/interactive_story_canvas.py smoke_tests/test_25_interactive_story_canvas.py
git commit -m "feat: show node material generation progress"
```

---

### Task 3: Regression and Browser Verification

**Files:**
- Modify: this plan to record completion.

**Interfaces:**
- Consumes: completed Task 1 and Task 2 behavior.
- Produces: verified service and browser state.

- [ ] **Step 1: Run complete automated verification**

```bash
.venv/bin/python -m unittest discover -s smoke_tests -p 'test_*.py'
.venv/bin/python -m compileall -q film smoke_tests
node --check film/codex_game_agent_runner.mjs
git diff --check
```

Expected: all tests pass and all commands exit 0.

- [ ] **Step 2: Restart the local service**

Restart `com.codex.vibefilming8790` with `/Users/bytedance/.codex/llm/ark.env` loaded, then verify home, canvas API, and a generated story canvas return HTTP 200.

- [ ] **Step 3: Verify desktop and mobile UI**

Use an existing generated project and inspect waiting, generating, failed, and completed node states where available. Verify fixed card dimensions, readable overlays, visible spinner, direct retry, drawer stage text, and no control overlap at desktop and 390x844 mobile widths.

- [ ] **Step 4: Record completion and commit**

Mark all plan checkboxes complete, stage this plan, and commit with:

```bash
git add docs/superpowers/plans/2026-08-09-node-asset-generation-status.md
git commit -m "docs: complete node generation status plan"
```
