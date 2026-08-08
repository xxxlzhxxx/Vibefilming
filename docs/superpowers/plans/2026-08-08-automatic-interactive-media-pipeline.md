# Automatic Interactive Media Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Automatically generate shared references, node posters, and node videos after story creation while allowing users to edit each node's prompts and references before manual regeneration.

**Architecture:** Extend the existing persisted asset-job system with an idempotent `auto_pipeline` action that composes the current generation primitives in dependency order. Keep configuration writes in `interactive_story_canvas`, expose them through a narrow project-scoped PATCH route, and start the pipeline from the successful game-job worker without blocking canvas availability.

**Tech Stack:** Python 3.9 standard library, existing Ark-compatible `film_sdk`, dependency-free canvas JavaScript, `unittest`.

## Global Constraints

- Load real model tests from `/Users/bytedance/.codex/llm/ark.env` without logging secrets.
- Use environment model aliases and the existing Ark base URL.
- Preserve Seedance task IDs and fail closed on uncertain submissions.
- Continue independent items after an item-level failure.
- Do not add runtime dependencies.

---

### Task 1: Editable Node Configuration

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Produces: `update_node_configuration(project_dir: Path, node_id: str, *, image_prompt: str, video_prompt: str, reference_assets: list[str]) -> dict[str, Any]`.
- Produces: `PATCH /api/projects/{project_id}/story-canvas/nodes/{node_id}`.

- [x] **Step 1: Write failing tests for persistence and validation**

Add tests that update prompts and an ordered, de-duplicated reference list, reject unknown node/reference IDs and unknown request fields, and prove the next image call receives the edited prompt and selected reference files.

```python
updated = canvas.update_node_configuration(
    project_dir,
    "opening",
    image_prompt="EDITED IMAGE",
    video_prompt="EDITED VIDEO",
    reference_assets=["character:detective", "character:detective", "location:station"],
)
self.assertEqual("EDITED IMAGE", updated["image_prompt"])
self.assertEqual(
    ["character:detective", "location:station"],
    updated["reference_assets"],
)
with self.assertRaisesRegex(ValueError, "unknown reference"):
    canvas.update_node_configuration(
        project_dir,
        "opening",
        image_prompt="EDITED IMAGE",
        video_prompt="EDITED VIDEO",
        reference_assets=["prop:missing"],
    )
```

- [x] **Step 2: Run the focused tests and verify RED**

Run: `.venv/bin/python -m unittest -v smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_node_configuration_persists_prompts_and_references smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_node_configuration_rejects_unknown_references smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_runtime_updates_node_configuration`

Expected: FAIL because the update function and PATCH route do not exist.

- [x] **Step 3: Implement the configuration contract and route**

Validate exact fields, non-empty string prompts, list-valued references, known project-local asset IDs, and a known node ID. Persist under `_MANIFEST_LOCK`, return the refreshed projected node, and map malformed input to HTTP 400.

- [x] **Step 4: Run focused and existing node-generation tests**

Run: `.venv/bin/python -m unittest -v smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_node_configuration_persists_prompts_and_references smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_node_configuration_rejects_unknown_references smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_runtime_updates_node_configuration smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_regenerating_a_poster_invalidates_the_dependent_video`

Expected: PASS.

### Task 2: Durable Automatic Pipeline

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Adds: `auto_pipeline` to `ASSET_ACTIONS`.
- Produces: pipeline result with ordered `stages.common`, `stages.posters`, and `stages.videos` summaries.
- Produces: persisted job progress containing stage state and item counts.

- [x] **Step 1: Write failing pipeline behavior tests**

Add tests proving common assets run before posters and videos, a failed poster blocks only its video while later nodes continue, retries skip valid files, and an already-running pipeline is reused rather than duplicated.

```python
events = []
result = canvas.run_asset_action(
    project_dir,
    "auto_pipeline",
    image_generator=recording_image_generator(events),
    video_submitter=recording_video_submitter(events),
    video_waiter=recording_video_waiter(events),
)
self.assertLess(events.index("common"), events.index("poster"))
self.assertLess(events.index("poster"), events.index("video"))
self.assertEqual(["common", "posters", "videos"], list(result["stages"]))
```

- [x] **Step 2: Run the focused tests and verify RED**

Run: `.venv/bin/python -m unittest -v smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_auto_pipeline_runs_in_dependency_order smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_auto_pipeline_continues_after_item_failure smoke_tests.test_25_interactive_story_canvas.InteractiveStoryCanvasTest.test_auto_pipeline_start_is_idempotent`

Expected: FAIL because `auto_pipeline` is unknown.

- [x] **Step 3: Implement the pipeline orchestrator**

Compose the existing `common`, `batch_images`, and `batch_videos` operations under one job. Translate child progress into total progress, persist stage summaries, skip valid completed media, and preserve submission-unknown safety. Update overlap scope so a pipeline conflicts with any manual generation in the same project while an identical active pipeline returns the existing job.

- [x] **Step 4: Run focused pipeline and recovery tests**

Run the three new tests plus interrupted-video, submission-unknown, overlapping-job, and restart reconciliation tests from `test_25_interactive_story_canvas`.

Expected: PASS.

### Task 3: Automatic Start And Canvas Controls

**Files:**
- Modify: `film/interactive_runtime.py`
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_24_interactive_game_factory.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Consumes: `start_asset_job(project_id, "auto_pipeline")`.
- Produces: game-job result field `asset_job_id` when automatic generation starts.
- Produces: editable drawer controls and a `生成全部素材` retry action.

- [x] **Step 1: Write failing automatic-start and rendered-UI tests**

Add a synchronous worker test proving a successful branching project starts exactly one pipeline job after contracts pass. Add HTML assertions for editable prompt fields, grouped reference checkboxes, save request code, manual pipeline retry, and existing confirmed video resubmission.

```python
with patch.object(
    interactive_game_factory,
    "create_agent_game_project",
    return_value={"project_id": "auto_project", "template_id": "branching_cinema"},
), patch.object(canvas, "start_asset_job", return_value={"job_id": "asset-auto-1"}) as start:
    run_game_job_worker_inline("自动生成互动剧")
start.assert_called_once_with("auto_project", "auto_pipeline")
self.assertEqual("asset-auto-1", persisted_game_job["result"]["asset_job_id"])

html = canvas.render_story_canvas("canvas_project")
self.assertIn('data-action="auto_pipeline"', html)
self.assertIn("保存设置", html)
self.assertIn('method: "PATCH"', html)
```

- [x] **Step 2: Run the focused tests and verify RED**

Run the new test methods in `test_24_interactive_game_factory` and `test_25_interactive_story_canvas`.

Expected: FAIL because automatic start and editable controls are absent.

- [x] **Step 3: Implement start hook and canvas editing**

Start the asset job after `create_agent_game_project` succeeds and before the game job is persisted as succeeded. Do not fail the completed story job if pipeline startup fails; record `asset_generation_error` instead. Replace read-only prompts with editable fields, render reference checkboxes from project data, persist via PATCH, refresh payload after save, and route the toolbar retry through `auto_pipeline`.

- [x] **Step 4: Run focused runtime and rendering tests**

Run all tests in `smoke_tests.test_24_interactive_game_factory` and `smoke_tests.test_25_interactive_story_canvas`.

Expected: PASS.

### Task 4: Verification And Delivery

**Files:**
- Modify: this plan to record completion.

- [ ] **Step 1: Run the complete automated suite**

Run: `.venv/bin/python -m unittest discover -s smoke_tests -p 'test_*.py' -v`

Expected: all tests pass.

- [ ] **Step 2: Run static validation**

Run: `.venv/bin/python -m compileall -q film smoke_tests && node --check film/codex_game_agent_runner.mjs && git diff --check`

Expected: exit code 0.

- [ ] **Step 3: Run a bounded real-model verification**

Source `/Users/bytedance/.codex/llm/ark.env`, create or reuse an original small branching project, and verify automatic generation reaches at least one valid shared reference, poster, and video without printing credentials.

- [ ] **Step 4: Restart and verify the local service**

Restart the `com.codex.vibefilming8790` user service, verify home/canvas/API/player return HTTP 200, and inspect the canvas at desktop and mobile widths without overlapping controls.

- [ ] **Step 5: Commit implementation files only**

Stage the plan, Python modules, and smoke tests. Leave unrelated `node_modules/` untracked.
