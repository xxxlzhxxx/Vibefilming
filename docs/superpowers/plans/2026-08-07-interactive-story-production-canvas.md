# Interactive Story Production Canvas Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a tree-shaped interactive-drama production canvas with shared continuity assets and real per-node image/video generation.

**Architecture:** Add a focused `film.interactive_story_canvas` module that derives its UI payload from existing project JSON, owns asset job execution, and renders a dependency-free HTML canvas. Extend `film.interactive_runtime` only with project-scoped canvas/job routes and branching-cinema URL selection.

**Tech Stack:** Python 3, existing `film.film_sdk`, `ThreadingHTTPServer`, JSON, SVG/HTML/CSS/vanilla JavaScript, `unittest`.

## Global Constraints

- Reuse `drama_bible.json`, `story_graph.json`, and schema `vibefilming.asset_manifest.v1`.
- Preserve flat node `poster` and `video` fields for player compatibility.
- Use `ARK_DEFAULT_IMAGE_MODEL` and `ARK_DEFAULT_VIDEO_MODEL` through `film_sdk`; never expose secrets.
- Use `seed-evolving` for any direct language-model call and Codex SDK for any Agent orchestration.
- One story node owns one poster and one video.
- No React, Vite, React Flow, or external frontend runtime dependency.

---

### Task 1: Canvas Data Contract

**Files:**
- Create: `film/interactive_story_canvas.py`
- Create: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Produces: `ensure_asset_manifest(project_dir: Path) -> dict[str, Any]`.
- Produces: `build_canvas_payload(project_dir: Path, project_id: str | None = None) -> dict[str, Any]`.

- [x] **Step 1: Write the failing payload test**

Create a temporary project containing a literal five-node branching graph and drama bible. Assert that the payload has five nodes, four labeled edges, depth `0` for the start node, depth `2` for both endings, public character/location/style assets, and relative media URLs.

- [x] **Step 2: Verify RED**

Run: `python3 -m unittest smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_canvas_payload_builds_branching_tree`

Expected: import failure because `film.interactive_story_canvas` does not exist.

- [x] **Step 3: Implement manifest normalization and graph derivation**

Implement atomic JSON writes, public-asset normalization from dictionary or string bible entries, node asset defaults that preserve existing paths, BFS graph depth, ordered node projection, labeled choice edges, and readiness counts.

- [x] **Step 4: Verify GREEN**

Run the focused test and expect PASS.

### Task 2: Real Asset Job Service

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Modify: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Produces: `run_asset_action(project_dir: Path, action: str, node_id: str | None = None, common_asset_id: str | None = None, image_generator: Any | None = None, video_submitter: Any | None = None, video_waiter: Any | None = None) -> dict[str, Any]`.
- Produces: `start_asset_job(project_id: str, action: str, node_id: str | None = None, common_asset_id: str | None = None) -> dict[str, Any]`.
- Produces: `read_asset_job(project_id: str, job_id: str) -> dict[str, Any]`.

- [x] **Step 1: Write failing generation tests**

Use filesystem-writing fake image/video functions and assert: public generation writes completed common assets; node image generation receives public references and writes `poster`; node video rejects a missing poster; successful video writes flat `video`; batch images record blocked and successful nodes independently.

- [x] **Step 2: Verify RED**

Run: `python3 -m unittest smoke_tests.test_25_interactive_story_canvas`

Expected: failures because job functions do not exist.

- [x] **Step 3: Implement generation and persistent jobs**

Use `film_sdk.gen_image`, `submit_video_task`, and `wait_video_task` as defaults. Store public images under `entities/interactive_common/`, node posters/videos under `shots/interactive/`, persist every state transition under `logs/interactive_asset_jobs/`, and update `asset_manifest.json` atomically.

- [x] **Step 4: Verify GREEN**

Run the complete `test_25_interactive_story_canvas` module and expect PASS.

### Task 3: Tree Canvas UI

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Modify: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Produces: `render_story_canvas(project_id: str) -> str`.

- [x] **Step 1: Write the failing rendered-canvas behavior test**

Render a real temporary project and assert that its initial payload includes the literal story title and node IDs, while the generated document exposes project-scoped payload/job URLs and no secret environment values.

- [x] **Step 2: Verify RED**

Run the focused render test and expect failure because `render_story_canvas` does not exist.

- [x] **Step 3: Implement the production canvas**

Render a compact toolbar, public-settings sidebar, zoomable/pannable center graph, stable 16:9 media cards, SVG choice edges, right detail drawer, single/batch generation commands, polling, failure/retry states, and player navigation.

- [x] **Step 4: Verify GREEN**

Run the canvas test module and expect PASS.

### Task 4: Runtime Integration And Verification

**Files:**
- Modify: `film/interactive_runtime.py`
- Modify: `film/interactive_game_factory.py`
- Modify: `smoke_tests/test_23_interactive_runtime.py`
- Modify: `smoke_tests/test_24_interactive_game_factory.py`

**Interfaces:**
- Adds: `GET /project/{project_id}/story_canvas.html`.
- Adds: `GET /api/projects/{project_id}/story-canvas`.
- Adds: `POST /api/projects/{project_id}/asset-jobs`.
- Adds: `GET /api/projects/{project_id}/asset-jobs/{job_id}`.

- [x] **Step 1: Write failing runtime URL and HTTP tests**

Assert that branching-cinema projects resolve `canvas_url` to `story_canvas.html`, non-branching projects retain `game_canvas.html`, the canvas endpoint returns HTML, payload returns JSON, and invalid node actions return a client error.

- [x] **Step 2: Verify RED**

Run: `python3 -m unittest smoke_tests.test_23_interactive_runtime smoke_tests.test_24_interactive_game_factory smoke_tests.test_25_interactive_story_canvas`

Expected: route/URL assertions fail.

- [x] **Step 3: Implement runtime routes**

Add project-scoped route parsing before generic project-file serving, return structured JSON errors, choose the production canvas for branching-cinema projects, and include `template_id` in plain-project results.

- [x] **Step 4: Run regression verification**

Run the three interactive smoke modules, `python3 -m compileall -q film smoke_tests`, and `git diff --check`. Restart the local runtime on port `8790`, verify the canvas and payload endpoints return HTTP 200, and inspect the live layout.
