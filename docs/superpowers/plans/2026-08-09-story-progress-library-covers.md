# Story Progress And Library Covers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep users informed while a branching story tree is generated, transition automatically to the finished canvas, and give every historical interactive drama a visual cover in Game Library.

**Architecture:** Reuse the persisted interactive game job and story-canvas loading route as the only generation status source. Add a project-cover resolver to the runtime library API, then render semantic image-backed library cards with a built-in visual fallback. Keep media selection read-only and bounded to each project directory.

**Tech Stack:** Python 3.9, standard-library `unittest`, server-rendered HTML/CSS/JavaScript, existing interactive runtime HTTP server.

## Global Constraints

- Do not add model calls for cover discovery or fallback rendering.
- Do not expose absolute filesystem paths in API responses.
- Only serve cover files that resolve inside the owning project directory.
- Keep `/api/jobs/<job_id>` as the source of truth for story generation.
- Do not block first canvas display on the automatic asset pipeline.
- Leave unrelated `node_modules/` untracked.

---

### Task 1: Reliable Story Generation Progress

**Files:**
- Modify: `film/interactive_runtime.py`
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_23_interactive_runtime.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Consumes: `_start_game_job(brief, template_id, project_id)` and the persisted job JSON returned by `/api/jobs/<job_id>`.
- Produces: `_ensure_game_project_shell(project_id, brief) -> Path` and a loading page with `updateElapsedTime()` driven by the active stage.

- [x] **Step 1: Write failing tests**

Add tests that call `_start_game_job` with `threading.Thread.start` patched and assert the project manifest exists before the function returns. Extend loading-page assertions for `updateElapsedTime`, `elapsed`, `stage-active`, the 1200 ms poll, and `window.location.replace(fullCanvasUrl)`.

- [x] **Step 2: Run focused tests and verify RED**

```bash
.venv/bin/python -m unittest smoke_tests.test_23_interactive_runtime.InteractiveRuntimeTest.test_game_job_creates_project_shell_before_returning smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_loading_canvas_polls_project_job_and_replaces_on_success
```

Expected: FAIL because project setup still happens only inside the background worker and the elapsed-time UI does not exist.

- [x] **Step 3: Implement synchronous project shell creation**

Add `_ensure_game_project_shell` that creates the project directory, required subdirectories, and a minimal manifest only when no manifest exists. Call it before writing and returning the job. Let `create_agent_game_project` reuse that shell without overwriting its project identity.

- [x] **Step 4: Implement continuous loading feedback**

Add an elapsed-time element and an activity stripe to the loading canvas. Track the current running stage and update the copy once per second with truthful elapsed time while the existing 1.2-second job poll updates real stage states. Stop the timer on success or failure.

- [x] **Step 5: Run focused tests and verify GREEN**

Run the command from Step 2. Expected: PASS.

- [x] **Step 6: Commit Task 1**

```bash
git add film/interactive_runtime.py film/interactive_story_canvas.py smoke_tests/test_23_interactive_runtime.py smoke_tests/test_25_interactive_story_canvas.py
git commit -m "feat: show continuous story generation progress"
```

---

### Task 2: Project Cover Discovery And Library Cards

**Files:**
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_23_interactive_runtime.py`

**Interfaces:**
- Consumes: a project directory containing optional `story_graph.json`, `asset_manifest.json`, and image files.
- Produces: `_project_cover(project_id) -> dict[str, str]` with `{cover_url, cover_source}` and corresponding fields in `/api/library` entries.

- [x] **Step 1: Write failing cover tests**

Create temporary projects that cover these cases: start-node poster wins; another node poster is the fallback; common image is the next fallback; missing, corrupt, absolute-external, and parent-traversal paths return empty cover fields. Assert runtime HTML contains `game-cover`, a real `<img>`, `onerror`, `aspect-ratio`, and no per-card decorative inline gradient.

- [x] **Step 2: Run focused tests and verify RED**

```bash
.venv/bin/python -m unittest smoke_tests.test_23_interactive_runtime.InteractiveRuntimeTest.test_project_cover_prefers_start_node_poster smoke_tests.test_23_interactive_runtime.InteractiveRuntimeTest.test_project_cover_rejects_invalid_or_missing_media smoke_tests.test_23_interactive_runtime.InteractiveRuntimeTest.test_runtime_library_renders_visual_covers
```

Expected: FAIL because `_project_cover` and image-backed cards do not exist.

- [x] **Step 3: Implement bounded cover discovery**

Resolve relative candidates against `ws.project_dir(project_id)`, reject paths outside the project, require an existing image extension, and return a URL under `/project/<encoded-project>/<encoded-relative-path>`. Catch malformed project JSON and return empty fields.

- [x] **Step 4: Add cover metadata to Library API**

Merge `_project_cover(item["project_id"])` into each interactive game entry. Do not mutate manifests or generate files.

- [x] **Step 5: Render image-backed cards**

Replace inline gradients with a stable `.game-cover` media layer, `<img loading="lazy">` for valid URLs, a visual fallback layer for empty or failed images, and a bottom metadata overlay. Keep cards at a fixed aspect ratio and switch to one column below 680 px.

- [x] **Step 6: Run focused tests and verify GREEN**

Run the command from Step 2. Expected: PASS.

- [ ] **Step 7: Commit Task 2**

```bash
git add film/interactive_runtime.py smoke_tests/test_23_interactive_runtime.py
git commit -m "feat: add covers to game library"
```

---

### Task 3: Regression And Browser Verification

**Files:**
- Modify: this plan to record completion.

**Interfaces:**
- Consumes: completed progress and Library behavior.
- Produces: a verified local service at `http://127.0.0.1:8790/`.

- [ ] **Step 1: Run complete automated verification**

```bash
.venv/bin/python -m unittest discover -s smoke_tests -p 'test_*.py'
.venv/bin/python -m compileall -q film smoke_tests
node --check film/codex_game_agent_runner.mjs
git diff --check
```

- [ ] **Step 2: Restart and verify the local service**

Restart `com.codex.vibefilming8790` with `/Users/bytedance/.codex/llm/ark.env` loaded. Verify `/`, `/api/library`, and an existing story canvas return HTTP 200.

- [ ] **Step 3: Verify desktop and mobile UI**

Inspect the launcher at desktop and 390×844 viewports. Confirm each Library card has a visible media region, real generated posters appear where available, fallback covers appear where unavailable, text does not overflow, and the page has no horizontal overflow or console errors. Verify the loading page with a persisted nonterminal fixture without invoking a model.

- [ ] **Step 4: Record completion and commit**

Mark every checkbox complete and commit this plan.
