# Interactive Story Production Canvas Design

## Goal

Replace the linear interactive-drama production preview with a tree-shaped production canvas. The canvas must show the generated branching story, expose shared continuity settings, and let users generate real shared references, node posters, and node videos before opening the existing player.

## Chosen Approach

Reuse the repository's existing `workflow_canvas` conventions: server-rendered HTML, JSON graph payloads, SVG edges, media cards, pan/scroll behavior, drawers, and polling. Do not add React, Vite, React Flow, or a new frontend build chain.

The new canvas is a focused interactive-drama module instead of an extension of the read-only audit canvas. This keeps production actions separate from the generic film audit graph while preserving the same interaction language.

## User Experience

The default project canvas for `branching_cinema` projects contains:

- A compact top toolbar with public-reference generation, batch poster generation, batch video generation, refresh, and play commands.
- A left sidebar with structured public settings and a chapter/branch outline.
- A pannable and zoomable center canvas that lays story nodes from left to right by graph depth and draws labeled SVG choice edges.
- One stable-size card per story node. A node represents one playable scene and owns one poster plus one video.
- A right drawer that shows the complete scene text, choices, conditions, asset prompts, bound public references, current jobs, errors, and per-node generation/retry commands.

The player remains available through a secondary Play command and continues consuming the same runtime package.

## Data Contracts

The implementation keeps the current source-of-truth files:

- `drama_bible.json` stores public continuity settings: characters, locations, props, visual style, variables, and ending intent.
- `story_graph.json` stores nodes, choices, conditions, effects, and endings.
- `asset_manifest.json` stores generated media and job state.

`asset_manifest.json` remains schema `vibefilming.asset_manifest.v1` for runtime compatibility and gains these backward-compatible fields:

```json
{
  "common_assets": {
    "character:protagonist": {
      "kind": "character",
      "title": "protagonist",
      "description": "...",
      "prompt": "...",
      "status": "pending",
      "image": "",
      "error": ""
    }
  },
  "nodes": {
    "opening": {
      "status": "pending",
      "poster": "",
      "video": "",
      "image_prompt": "...",
      "video_prompt": "...",
      "reference_assets": ["character:protagonist", "location:main_location"],
      "image_job": {},
      "video_job": {},
      "error": ""
    }
  }
}
```

The existing flat `poster` and `video` paths remain intact so `interactive_runtime._build_playable_story` needs no migration.

## Canvas Payload

`film.interactive_story_canvas.build_canvas_payload(project_dir)` reads the three contracts and returns:

- Project metadata and generation phases.
- Structured public settings and public asset cards.
- Story nodes with graph depth, display order, scene content, asset state, and media URLs.
- Choice edges with labels, conditions, and effects.
- Batch readiness counts and blocking reasons.

The payload is derived from project files on every refresh. The canvas never becomes a competing source of truth.

## Real Asset Generation

Generation uses the existing `film.film_sdk` functions and private model environment.

- Model configuration comes from `/Users/bytedance/.codex/llm/ark.env`, generated from `/Users/bytedance/WorkSpace/LLM_env.md`.
- Image generation uses `ARK_DEFAULT_IMAGE_MODEL` through `film_sdk.MODEL_IMG`.
- Video generation uses `ARK_DEFAULT_VIDEO_MODEL` through `film_sdk.MODEL_VIDEO`.
- No key, token, endpoint secret, or raw authorization header is returned by an API or written into project artifacts.
- Direct language-model generation is not required for the canvas. If later used to rewrite scripts or prompts, it must use `seed-evolving`. Agent orchestration, if introduced, must use Codex SDK.

Generation order:

1. Generate public character, location, prop, and visual-style reference images from `drama_bible.json`.
2. Generate a node poster using the node's scene requirements plus up to fourteen completed public references.
3. Generate a node video using its poster plus up to eight public references, with duration clamped to 4-15 seconds and native audio enabled.
4. Write relative output paths and job state back to `asset_manifest.json` after every state transition.

Batch poster generation processes nodes whose required public references are complete. Batch video generation processes nodes with a completed poster. One node failure is recorded and does not discard successful siblings.

## Jobs And APIs

Asset generation runs in daemon background threads with job state persisted under `logs/interactive_asset_jobs/`.

Runtime endpoints:

- `GET /project/{project_id}/story_canvas.html`
- `GET /api/projects/{project_id}/story-canvas`
- `POST /api/projects/{project_id}/asset-jobs`
- `GET /api/projects/{project_id}/asset-jobs/{job_id}`

POST actions are `common`, `node_image`, `node_video`, `batch_images`, and `batch_videos`. Node actions require a valid `node_id`. Duplicate running work for the same project/action/node is rejected with a clear conflict response.

## Error Handling

- Missing or malformed story, bible, or asset files return a structured error and never overwrite valid artifacts.
- Node image generation is blocked until at least one public reference exists and all selected references are complete.
- Node video generation is blocked until the node poster exists.
- Model failures set the relevant asset and job to `failed`, preserve successful outputs, and expose a retry command.
- Writes use a temporary file followed by replacement so polling never observes partial JSON.
- Project file serving remains constrained to the project root.

## Tests

Tests use real filesystem contracts and fake only external model calls.

- Canvas payload contains all story nodes, labeled edges, depth values, public settings, and asset readiness.
- Existing manifests are migrated without losing flat `poster` or `video` paths.
- Public asset generation writes reference images and updates manifest status.
- Node poster generation binds public references and writes a poster path.
- Node video generation rejects missing posters and records successful video output.
- Batch actions skip blocked nodes while preserving successful siblings.
- Runtime routes serve the canvas and job JSON without exposing secrets.
- Existing interactive runtime and game factory tests remain green.

## Out Of Scope

- Free-form node dragging that rewrites story topology.
- Multi-shot decomposition inside one story node.
- Timeline editing or final video concatenation.
- Collaborative editing, authentication, billing, or remote deployment.
- Replacing the existing player.
