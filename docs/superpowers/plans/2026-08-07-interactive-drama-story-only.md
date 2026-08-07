# Interactive Drama Story-Only Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a user brief into a validated, playable branching-drama project with placeholder assets and no media-model calls.

**Architecture:** Extend the deterministic fallback in `film.interactive_game_factory` so local and CI runs generate the complete story layer. Reuse the existing branching-cinema runtime, validator, drama playtest, manifest, and canvas contracts rather than introducing a new parser or player.

**Tech Stack:** Python 3, JSON contracts, `unittest`, existing `film.interactive_runtime` and `film.workspace` modules.

## Global Constraints

- Generate `vibefilming.interactive_story.v1` with template `branching_cinema_v1`.
- Generate at least 8 named nodes and at least 3 reachable endings.
- Non-ending nodes have 1-2 choices and use only `courage`, `trust`, and `clue` in effects and conditions.
- Every node has `title`, `subtitle`, `duration`, `mood`, and `asset_requirements`, with no real `video` path.
- Media generation remains skipped; do not call Seedream, Seedance, BigMusic, VLM, or any LLM.
- If a future LLM path is added, it must use the private environment from `/Users/bytedance/WorkSpace/LLM_env.md` and the `seed-evolving` alias. Agent work must use Codex SDK.

---

### Task 1: Story Graph And Drama Bible

**Files:**
- Modify: `film/interactive_game_factory.py`
- Test: `smoke_tests/test_24_interactive_game_factory.py`

**Interfaces:**
- Consumes: `build_story_graph_from_brief(brief: str, template_id: str) -> dict[str, Any]`.
- Produces: `build_drama_bible_from_brief(brief: str, story_graph: dict[str, Any]) -> dict[str, Any]` and an expanded deterministic graph.

- [x] **Step 1: Write the failing contract test**

```python
def test_story_only_graph_and_bible_contract(self):
    story = interactive_game_factory.build_story_graph_from_brief("赛博茶馆里调查一封会自己改写的信")
    bible = interactive_game_factory.build_drama_bible_from_brief("赛博茶馆里调查一封会自己改写的信", story)
    self.assertGreaterEqual(len(story["nodes"]), 8)
    self.assertGreaterEqual(sum(bool(node.get("ending")) for node in story["nodes"].values()), 3)
    self.assertEqual({"courage", "trust", "clue"}, set(bible["variables"]))
    self.assertEqual(story["title"], bible["title"])
```

- [x] **Step 2: Run the test and verify RED**

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory.InteractiveGameFactoryTest.test_story_only_graph_and_bible_contract`

Expected: FAIL because `build_drama_bible_from_brief` does not exist and the current graph has only 7 nodes.

- [x] **Step 3: Implement the deterministic story package**

Add `build_drama_bible_from_brief` returning schema `vibefilming.drama_bible.v1`, title, logline, theme, characters, locations, visual style, the three declared variables, and ending intent. Expand the graph with investigation and reveal beats so every branch remains valid, every ending is reachable, and all runtime fields are present.

- [x] **Step 4: Run the test and verify GREEN**

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory.InteractiveGameFactoryTest.test_story_only_graph_and_bible_contract`

Expected: PASS.

### Task 2: Validated Story-Only Project Assembly

**Files:**
- Modify: `film/interactive_game_factory.py`
- Modify: `smoke_tests/test_24_interactive_game_factory.py`

**Interfaces:**
- Consumes: `build_drama_bible_from_brief`, `test_interactive_drama`, `interactive_runtime._validate_story_graph`, and `write_game_canvas`.
- Produces: `create_plain_game_project(...)` results containing paths for the bible, graph, assets, validation reports, and canvas.

- [x] **Step 1: Extend the end-to-end test and verify RED**

```python
self.assertTrue((project_dir / "drama_bible.json").is_file())
self.assertTrue((project_dir / "drama_playtest_report.json").is_file())
self.assertTrue((project_dir / "runtime_story_validation.json").is_file())
self.assertTrue((project_dir / "game_canvas.html").is_file())
self.assertEqual("done", manifest["phases"]["drama_playtest"]["status"])
self.assertEqual("done", manifest["phases"]["runtime_story_validation"]["status"])
self.assertEqual("skipped", manifest["phases"]["game_assets"]["status"])
```

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory.InteractiveGameFactoryTest.test_create_plain_game_project_without_media_assets`

Expected: FAIL because the plain path does not yet write the bible, reports, or canvas.

- [x] **Step 2: Assemble and validate the project**

Write `drama_bible.json`, run the drama contract and runtime validator, persist both reports, and raise `RuntimeError` if either fails. Record completed story/playtest/validation/canvas phases, record skipped assets, generate `game_canvas.json` and `game_canvas.html`, and return all produced paths.

- [x] **Step 3: Run focused tests and verify GREEN**

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory`

Expected: all factory tests PASS.

- [x] **Step 4: Run regression verification**

Run: `python3 -m unittest smoke_tests.test_23_interactive_runtime smoke_tests.test_24_interactive_game_factory`

Expected: all runtime and factory tests PASS with no warnings or errors.
