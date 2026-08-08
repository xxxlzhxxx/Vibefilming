# Durable Interactive Media Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make public-reference, node-poster, and node-video generation observable, resumable, and reflected in the project state.

**Architecture:** Keep `interactive_story_canvas` as the production orchestrator and `film_sdk` as the Ark transport. Persist item-level progress in the existing asset job files, retain Seedance task IDs across interrupted server workers, and derive project asset-phase counts from `asset_manifest.json`.

**Tech Stack:** Python standard library, existing Ark-compatible `film_sdk`, dependency-free canvas JavaScript, `unittest`.

## Global Constraints

- Load model tests from `/Users/bytedance/.codex/llm/ark.env` without logging secrets.
- Use `ARK_DEFAULT_IMAGE_MODEL` and `ARK_DEFAULT_VIDEO_MODEL`; do not hard-code endpoint IDs.
- Preserve the existing project-scoped canvas, asset manifest, and runtime contracts.
- Add no new runtime dependency.

---

### Task 1: Persistent Progress

**Files:**
- Modify: `smoke_tests/test_25_interactive_story_canvas.py`
- Modify: `film/interactive_story_canvas.py`

**Interfaces:**
- Produces: `run_asset_action(..., progress_callback: Callable | None) -> dict[str, Any]`.
- Produces: asset jobs with `message`, `current_item`, `completed_items`, and `total_items`.

- [x] Write tests asserting batch actions emit monotonically increasing item progress and persist the current item.
- [x] Run the focused tests and verify failure because callbacks and fields are absent.
- [x] Add a small progress emitter and update the job JSON under `_JOB_LOCK` after each item transition.
- [x] Run the focused tests and verify they pass.

### Task 2: Resumable Video Tasks

**Files:**
- Modify: `smoke_tests/test_25_interactive_story_canvas.py`
- Modify: `film/interactive_story_canvas.py`
- Modify: `film/film_sdk.py`

**Interfaces:**
- Produces: `film_sdk.wait_video_task(..., progress_callback=None)`.
- Consumes: a persisted `video_job.task_id` with status `interrupted`.

- [x] Write tests proving an interrupted node video reuses its Seedance task ID and does not submit another paid task.
- [x] Run the focused test and verify the current implementation submits a duplicate task.
- [x] Preserve task IDs when stale jobs are reconciled, mark resumable work `interrupted`, and resume polling on retry.
- [x] Add poll-status callbacks and bounded transient query retries in `film_sdk.wait_video_task`.
- [x] Run focused canvas and SDK tests.

### Task 3: Project Phase And Canvas Feedback

**Files:**
- Modify: `smoke_tests/test_25_interactive_story_canvas.py`
- Modify: `film/interactive_story_canvas.py`

**Interfaces:**
- Produces: synchronized `manifest.json.phases.game_assets` counts and status.
- Consumes: persisted asset-job progress fields in the canvas polling UI.

- [x] Write tests for pending/running/done project asset counts and rendered progress messaging.
- [x] Run tests and verify failure because project phase state is not synchronized.
- [x] Synchronize counts after each manifest state transition and render the active item/message in the job banner.
- [x] Run the focused tests and verify they pass.

### Task 4: Verification

**Files:**
- Modify: this plan only to record completion.

- [x] Run all smoke tests, Python compilation, Node syntax checks, and `git diff --check`.
- [x] Source the private Ark environment and generate the required public references, one node poster, and one node video in a real project.
- [x] Open the canvas and player, verifying that generated media is served from the project and shown on the correct node.
- [x] Commit the implementation without staging unrelated `node_modules/`.

## Validation Note

Real Seedance calls showed that passing the node poster together with multiple labeled public-reference sheets could trigger output copyright filtering even for an original story. A controlled single-poster call succeeded. The production chain therefore uses public references to create the node poster, removes runtime slot placeholders from prompts, and sends only that consolidated poster to Seedance.
