# Canvas-First Interactive Drama Generation Flow

## Goal

After the user submits an interactive-drama prompt, navigate immediately to the project's story-canvas URL. The canvas owns the complete transition from story generation to shared continuity assets and then per-node media generation.

## User Flow

1. The launcher submits the prompt to `POST /api/games`.
2. The response immediately returns `project_id`, `job_id`, and a project-scoped `canvas_url` containing the job ID.
3. The launcher navigates directly to that canvas URL.
4. Before the story graph exists, the canvas shows generation stages and progress in a loading state.
5. When generation succeeds, the same page replaces the loading state with the production canvas.
6. The production canvas presents the story tree, public continuity settings, shared reference generation, and per-node poster/video generation.

The page must not send the user back through the launcher or a separate generic job page.

## Loading Canvas

The loading document is available at:

`GET /project/{project_id}/story_canvas.html?job={job_id}`

It renders even when the project directory or story files do not exist yet. It polls `GET /api/jobs/{job_id}` and displays:

- Overall percentage and current status.
- Project creation, template selection, Codex generation, playtest, canvas, and asset-readiness stages.
- Recent task events.
- A clear failure state with the recorded error and a command to return to the prompt editor.

When the job succeeds, the page navigates with `location.replace` to the result's project-scoped story-canvas URL without the job query. Browser refreshes during generation resume polling from the URL's job ID.

## Production Canvas

The existing production canvas remains the completed state:

- Left sidebar: story intent, public continuity settings, shared character/location/prop/style assets, and node outline.
- Center: tree-shaped story graph with labeled choice edges.
- Right drawer: node story content, choices, prompts, dependencies, poster, video, and retry state.
- Toolbar: shared-reference generation, batch poster generation, batch video generation, refresh, and play.

Shared continuity assets must be completed before dependent node posters. Each node owns one poster and one video. Missing dependencies disable the relevant command and explain what remains.

## API Changes

`POST /api/games` returns:

```json
{
  "job_id": "game_...",
  "project_id": "p...",
  "status": "queued",
  "canvas_url": "/project/p.../story_canvas.html?job=game_..."
}
```

The existing `job_url` may remain for backward compatibility, but the launcher uses `canvas_url`.

The story-canvas route reads the optional `job` query parameter. It serves the loading canvas while the project contracts are unavailable and serves the production canvas once they exist.

## Error Handling

- Unknown, malformed, or mismatched job/project IDs return a safe error state and never expose another project.
- A failed generation job remains inspectable after refresh.
- A succeeded job whose expected story files are missing shows a contract error instead of polling forever.
- Network polling retries with a bounded delay and keeps the last known progress visible.

## Tests

- Starting a game job returns a project-scoped canvas URL.
- Launcher JavaScript navigates to `canvas_url` instead of `job_url`.
- Loading canvas renders before the project directory exists.
- Loading canvas contains the job stages and polling endpoint without embedding secrets.
- Story-canvas route serves loading HTML for a valid matching job and rejects a mismatched project ID.
- Successful polling replaces the loading URL with the production canvas URL.
- Existing production-canvas, asset-generation, runtime, and play tests remain green.

## Out Of Scope

- Changing story-generation models or the Codex SDK contract.
- Automatically generating all shared and node media without user commands.
- Editing story topology while the story-generation job is still running.
- Replacing the existing player.
