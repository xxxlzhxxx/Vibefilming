# Automatic Interactive Media Pipeline Design

## Goal

After a branching story passes its story and runtime contracts, automatically produce its shared reference assets, every node poster, and every node video. Keep the story canvas available throughout generation, and let users edit each node's prompts and reference selection before regenerating that node.

## User Flow

1. The user submits an interactive-drama prompt and is taken directly to the project story canvas.
2. While the story is being created, the canvas shows the existing loading state.
3. As soon as the validated story tree is available, the canvas renders and a project-level media pipeline starts automatically.
4. The pipeline generates shared character, location, and prop references first, then node posters, then node videos.
5. Project and item progress remain visible on the canvas. One failed item is marked with its error while independent items continue.
6. The user can expand any node, edit its poster and video prompts, choose its shared references, save the settings, and regenerate either the poster or video.
7. Regenerating a poster invalidates that node's existing video. Regenerating a shared reference invalidates only dependent node media.

## Architecture

`film.interactive_story_canvas` remains the owner of asset state and model orchestration. It gains one durable project-level `auto_pipeline` job that composes the existing shared-reference, poster, and video primitives without moving model calls into the browser.

`film.interactive_runtime` starts the pipeline after `create_agent_game_project` has completed successfully and the story canvas contracts are ready. Pipeline start is idempotent: a completed project is not regenerated, and a queued or running pipeline is reused rather than duplicated.

The dependency-free canvas continues polling persisted job JSON. It does not need to stay open for generation to continue.

## Pipeline Stages

The persisted pipeline job uses these ordered stages:

1. `common`: generate every missing or invalid shared reference.
2. `posters`: generate every missing node poster whose selected references are ready.
3. `videos`: generate every missing node video whose poster is ready.

Each stage records `pending`, `running`, `partial`, `succeeded`, or `failed`, plus item totals and errors. Item failures are accumulated and the pipeline continues with independent items. A stage is `partial` when at least one item failed or was blocked by a failed dependency.

The existing Seedance safety rules remain authoritative. A submitted task ID is resumed after interruption. A taskless or HTTP 5xx submission uncertainty is never automatically resubmitted; that node is marked for explicit, confirmed resubmission while the rest of the pipeline continues.

## Idempotency And Recovery

- Starting `auto_pipeline` while one is queued or running returns the existing job.
- Starting it after full media completion returns a succeeded no-op job.
- Restart reconciliation preserves completed files and item states.
- Missing files make the corresponding item eligible for regeneration even when stale metadata says it is complete.
- Pipeline retries skip valid completed items.
- Existing manual node jobs and the project pipeline use the same overlap rules, so the same node cannot be charged twice concurrently.

## Editable Node Configuration

Each node in `asset_manifest.json` persists:

- `image_prompt`: editable poster prompt.
- `video_prompt`: editable video prompt.
- `reference_assets`: ordered IDs selected from `common_assets`.

A project-scoped update endpoint accepts exactly one known node ID and these three fields. It validates that every reference ID exists in the same project's common asset map, removes duplicates while preserving order, and rejects unknown fields or malformed values.

Saving prompt or reference changes does not immediately spend model credits. The user explicitly clicks the poster or video generation command afterward. Poster regeneration clears the dependent video path and video job. Video-only regeneration retains the current poster and selected configuration.

## Canvas Interface

The existing node drawer becomes an editable work surface:

- Poster and video prompts use editable text areas.
- Shared references appear as checkboxes grouped by character, location, and prop.
- A `保存设置` command persists edits and shows a local success or error state.
- Poster and video commands remain available as `生成` or `重新生成` depending on current media.
- A submission-unknown video keeps the existing confirmed `核对后重新提交` action.

The top toolbar exposes pipeline state and a `生成全部素材` command for manual retry. Automatic start and manual retry call the same backend entry point.

## API Contracts

- `POST /api/projects/{project_id}/assets` with `action: "auto_pipeline"` starts or reuses the project pipeline.
- `PATCH /api/projects/{project_id}/story-canvas/nodes/{node_id}` persists prompts and references and returns the refreshed node payload.
- Existing project payloads expose the active pipeline job and stage progress so a refreshed canvas resumes polling.

All project and node identifiers continue through the existing workspace path validation. The update endpoint never accepts filesystem paths or model credentials.

## Error Handling

- Shared-reference failure blocks only nodes that selected that reference.
- Poster failure blocks only that node's video.
- Video failure leaves the poster intact and records a node-level retry message.
- Pipeline-level errors are persisted and shown in the canvas rather than hiding the story tree.
- A blocked `game_assets` project cannot start automatic or manual generation.

## Testing

Automated tests cover:

- automatic pipeline start after successful story generation;
- stage ordering and continue-on-item-failure behavior;
- idempotent start and restart recovery;
- duplicate-job exclusion between automatic and manual actions;
- node configuration validation and persistence;
- prompt and reference edits being used by the next model call;
- poster regeneration invalidating an existing video;
- rendered editable controls, save request, polling, and manual retry controls;
- existing submission-unknown and HTTP 5xx safety behavior.

Real-model verification uses the private Ark environment, generates a small original story project, confirms at least one shared reference, poster, and video are assembled into the player, and does not print credentials.
