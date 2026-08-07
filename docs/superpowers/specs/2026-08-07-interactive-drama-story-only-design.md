# Interactive Drama Story-Only Generation Design

## Context

The repository is already on `feat/interactive-drama-generation` and contains an early interactive film-game path:

- `film/interactive_runtime.py` provides a browser runtime that merges a game template, story graph, and asset manifest into a playable story.
- `film/interactive_game_factory.py` can create interactive projects, choose the `branching_cinema` template, write `story_graph.json`, and run contract tests.
- `docs/interactive_runtime_contract.md` defines the three-layer contract: story design, framework/runtime, and media assets.

For this milestone, the product should become an interactive drama generator without generating real media. Users should be able to describe an interactive drama idea and receive a playable branching story with clear placeholders for later media generation.

## Goal

Implement the story-only version of the interactive drama workflow:

1. Understand a user brief as an interactive drama premise.
2. Produce a tree-shaped branching script inspired by Ink-style nodes, choices, variables, conditions, and endings.
3. Validate that the script is structurally playable.
4. Open it in the existing runtime with placeholder asset states.

Real image, video, audio, and final assembly generation are explicitly out of scope for this milestone.

## Product Behavior

The default interactive drama path should:

- Treat `branching_cinema` as the primary template for interactive drama prompts.
- Generate a `drama_bible.json` with logline, theme, characters, locations, visual style, variables, and ending intent.
- Generate a `story_graph.json` using schema `vibefilming.interactive_story.v1` and template `branching_cinema_v1`.
- Generate an `asset_manifest.json` with `status: "skipped"` or a similarly explicit non-media status, one node entry per story node, and no real media paths.
- Mark media generation as skipped in `manifest.json`, while keeping asset requirements on each node for future media production.
- Serve the generated graph through `film.interactive_runtime`.

## Story Graph Contract

The graph should be deterministic enough for tests and local smoke runs, but structured enough to represent user intent.

Minimum contract:

- 8 or more named story nodes.
- 3 or more reachable endings.
- One valid `start_node`.
- Each non-ending node has 1-2 choices.
- Each choice has `text`, `next`, and optional `effects` and `condition`.
- Effects and conditions only use variables declared by `BRANCHING_CINEMA_TEMPLATE`: `courage`, `trust`, and `clue`.
- Each node includes `title`, `subtitle`, `duration`, `mood`, and `asset_requirements`.
- Story nodes do not include real `video` paths.

This is intentionally close to Ink's model, but stored as JSON because the runtime already consumes JSON contracts.

## Architecture

Keep the existing three-layer architecture and tighten the first layer:

- `interactive_game_factory` remains the project creation entry.
- Story-only interactive drama creation writes:
  - `game_template.json`
  - `drama_bible.json`
  - `story_graph.json`
  - `asset_manifest.json`
  - `game_canvas.json` / `game_canvas.html`
- `interactive_runtime` remains the player and validator.
- Existing media tools remain untouched.

The first implementation can enhance the deterministic fallback generator so tests pass without external LLM or media calls. The Codex SDK agent path may continue to produce richer stories, but the local non-media path must be reliable.

## Data Flow

```text
user brief
  -> interactive drama intent/template selection
  -> drama_bible.json
  -> story_graph.json
  -> placeholder asset_manifest.json
  -> runtime validation
  -> playable browser runtime
```

## Error Handling

- Invalid template IDs should fail early with a clear error.
- Invalid story graphs should block runtime launch and write validation details.
- If a node references an unknown next node, the contract test fails.
- If an asset manifest references an unknown story node, runtime validation fails.
- No real media generation failure can block this milestone because media is skipped.

## Tests

Add or update smoke tests to prove:

- The story-only interactive drama path writes `drama_bible.json`.
- `story_graph.json` has at least 8 nodes and 3 reachable endings.
- All choices point to valid nodes.
- Runtime validation accepts the generated story.
- `asset_manifest.json` has one skipped placeholder entry per story node and no media path.
- Manifest phases show playable story generation complete and media generation skipped.

## Out Of Scope

- Calling Seedream, Seedance, BigMusic, or VLM review.
- Generating actual posters, keyframes, videos, or audio.
- Building a new custom Ink parser.
- Replacing the existing browser runtime.
- General tower defense or card game improvements.

## Open Decision

The user selected the story-only milestone, so this design assumes option A: a playable interactive drama with placeholder assets.
