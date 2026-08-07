# Canvas-First Generation Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make prompt submission navigate immediately to a resumable story-canvas loading screen, then reveal public continuity settings and per-node asset generation when the branching script is ready.

**Architecture:** `POST /api/games` keeps creating the project and background job, but now returns a project-scoped `canvas_url`. The story-canvas route validates the query job against that project and renders either a loading shell that polls the existing job API or the existing production canvas once generation succeeds. The launcher uses the canvas URL while retaining the old job URL as a compatibility fallback.

**Tech Stack:** Python 3 standard-library HTTP server, HTML/CSS/vanilla JavaScript renderers, `unittest`, existing Codex SDK project-generation pipeline.

## Global Constraints

- Preserve the existing public-settings and per-node material-generation canvas after the story graph is ready.
- Keep `job_url` backward compatible while making `canvas_url` the launcher default.
- Validate that a loading job belongs to the project in the canvas URL before exposing status.
- Persist the job ID in the URL so refreshing resumes the same loading state.
- Do not expose credentials from `/Users/bytedance/WorkSpace/LLM_env.md` or `/Users/bytedance/.codex/llm/ark.env`.
- Use `seed-evolving` for language-model generation and the existing Codex SDK integration for agentic project generation.

---

### Task 1: Project-Scoped Canvas Job Contract

**Files:**
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_24_interactive_game_factory.py`

**Interfaces:**
- Consumes: `_start_game_job(prompt: str, template_id: str, project_id: str | None) -> dict[str, Any]` and the existing persistent job store.
- Produces: a response containing `canvas_url: str` in the form `/project/{project_id}/story_canvas.html?job={job_id}`, while preserving `job_url`.

- [x] **Step 1: Write the failing response-contract test**

```python
def test_start_game_job_returns_project_scoped_canvas_url(self):
    with mock.patch.object(runtime.threading.Thread, "start"):
        result = runtime._start_game_job("一座会改变记忆的剧院", "branching_cinema", "中文 项目")

    self.assertEqual(
        result["canvas_url"],
        f"/project/%E4%B8%AD%E6%96%87%20%E9%A1%B9%E7%9B%AE/story_canvas.html?job={result['job_id']}",
    )
    self.assertIn("job_url", result)
```

- [x] **Step 2: Run the focused test and verify red**

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory.InteractiveGameFactoryTests.test_start_game_job_returns_project_scoped_canvas_url -v`

Expected: FAIL because `_start_game_job` does not yet return `canvas_url`.

- [x] **Step 3: Add the encoded canvas URL to the job response**

```python
encoded_project_id = quote(project_id, safe="")
encoded_job_id = quote(job_id, safe="")
return {
    "job_id": job_id,
    "project_id": project_id,
    "status": "queued",
    "job_url": f"/?job={encoded_job_id}",
    "canvas_url": (
        f"/project/{encoded_project_id}/story_canvas.html?job={encoded_job_id}"
    ),
}
```

- [x] **Step 4: Run the focused test and verify green**

Run: `python3 -m unittest smoke_tests.test_24_interactive_game_factory.InteractiveGameFactoryTests.test_start_game_job_returns_project_scoped_canvas_url -v`

Expected: PASS.

- [x] **Step 5: Commit the contract**

```bash
git add film/interactive_runtime.py smoke_tests/test_24_interactive_game_factory.py
git commit -m "feat: return project-scoped story canvas jobs"
```

### Task 2: Resumable Story-Canvas Loading State

**Files:**
- Modify: `film/interactive_story_canvas.py`
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

**Interfaces:**
- Consumes: `project_id: str`, `job_id: str`, and the persisted job object returned by `_read_job(job_id)`.
- Produces: `render_story_canvas_loading(project_id: str, job_id: str, job: dict[str, Any]) -> str`; the page polls `/api/jobs/{job_id}`, validates the expected project, calls `location.replace()` after success, and renders an inspectable failure state.

- [x] **Step 1: Write failing renderer and HTTP-route tests**

```python
def test_loading_canvas_polls_project_job_and_replaces_on_success(self):
    html = story_canvas.render_story_canvas_loading(
        "loading_project",
        "game_abc123",
        {"status": "running", "progress": 42, "message": "正在设计剧情分支"},
    )
    self.assertIn("正在生成剧情画布", html)
    self.assertIn('/api/jobs/game_abc123', html)
    self.assertIn('expectedProjectId = "loading_project"', html)
    self.assertIn("window.location.replace", html)
    self.assertIn("公共设定", html)

def test_story_canvas_job_rejects_project_mismatch(self):
    self.write_job("game_wrong", project_id="another_project", status="running")
    response = self.client_get(
        "/project/loading_project/story_canvas.html?job=game_wrong"
    )
    self.assertEqual(response.status, 400)
```

- [x] **Step 2: Run focused canvas tests and verify red**

Run: `python3 -m unittest smoke_tests.test_25_interactive_story_canvas -v`

Expected: FAIL because the loading renderer and query-aware route do not exist.

- [x] **Step 3: Implement the loading renderer**

```python
def render_story_canvas_loading(
    project_id: str,
    job_id: str,
    job: dict[str, Any],
) -> str:
    encoded_job_id = quote(job_id, safe="")
    initial_job_json = json.dumps(job, ensure_ascii=False).replace("</", "<\\/")
    expected_project_json = json.dumps(project_id, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="zh-CN">
  <!-- production-shaped loading shell with public-setting and story-node skeletons -->
  <script>
    const expectedProjectId = {expected_project_json};
    const initialJob = {initial_job_json};
    const jobUrl = "/api/jobs/{encoded_job_id}";
    // renderJob validates project_id, updates progress/events, retries while active,
    // replaces the URL after success, and keeps failures visible.
  </script>
</html>"""
```

- [x] **Step 4: Make the story-canvas route job-aware**

```python
query = parse_qs(parsed.query)
job_id = query.get("job", [""])[0]
if job_id:
    job = _read_job(job_id)
    if job.get("project_id") != project_id:
        self._send_json({"error": "job does not belong to project"}, status=400)
        return
    if job.get("status") != "succeeded" or not _story_canvas_ready(project_id):
        self._send_html(
            interactive_story_canvas.render_story_canvas_loading(
                project_id, job_id, job
            )
        )
        return
self._send_html(interactive_story_canvas.render_story_canvas(project_id))
```

- [x] **Step 5: Run focused canvas tests and verify green**

Run: `python3 -m unittest smoke_tests.test_25_interactive_story_canvas -v`

Expected: PASS, including running, failed, succeeded, missing-job, mismatch, and refresh-resume behavior.

- [x] **Step 6: Commit the loading canvas**

```bash
git add film/interactive_story_canvas.py film/interactive_runtime.py smoke_tests/test_25_interactive_story_canvas.py
git commit -m "feat: add resumable story canvas loading state"
```

### Task 3: Launcher Navigation and End-to-End Verification

**Files:**
- Modify: `film/interactive_runtime.py`
- Test: `smoke_tests/test_23_interactive_runtime.py`

**Interfaces:**
- Consumes: the Task 1 `canvas_url` response field and Task 2 loading route.
- Produces: launcher behavior `window.location.assign(data.canvas_url || data.job_url)` with `branching_cinema` selected by default.

- [x] **Step 1: Write the failing launcher test**

```python
def test_launcher_prefers_story_canvas_url(self):
    html = runtime.render_runtime_html()
    self.assertIn("window.location.assign(data.canvas_url || data.job_url)", html)
    self.assertIn('<option value="branching_cinema" selected>', html)
    self.assertNotIn("window.location.assign(data.job_url)", html)
```

- [x] **Step 2: Run the focused launcher test and verify red**

Run: `python3 -m unittest smoke_tests.test_23_interactive_runtime.InteractiveRuntimeTests.test_launcher_prefers_story_canvas_url -v`

Expected: FAIL because the launcher still navigates to the root job page.

- [x] **Step 3: Update launcher navigation and interactive-drama default**

```javascript
const data = await res.json();
if (data.error) throw new Error(data.error);
window.location.assign(data.canvas_url || data.job_url);
```

```html
<option value="branching_cinema" selected>互动影游</option>
```

- [x] **Step 4: Run all automated checks**

Run: `python3 -m unittest discover -s smoke_tests -p 'test_*.py' -v`

Expected: all smoke tests PASS.

Run: `python3 -m compileall -q film smoke_tests`

Expected: exit code 0.

Run: `git diff --check`

Expected: no output and exit code 0.

- [x] **Step 5: Run a live browser flow**

Start the runtime after loading the private Ark environment, without printing it:

```bash
source /Users/bytedance/.codex/llm/ark.env
python3 -m film.interactive_runtime --graph projects/interactive_drama_demo_20260807/story_graph.json --assets projects/interactive_drama_demo_20260807/asset_manifest.json --port 8790
```

Open `http://127.0.0.1:8790/`, submit a branching-drama prompt, and verify:

```text
1. The URL immediately becomes /project/{project_id}/story_canvas.html?job={job_id}.
2. The loading shell shows progress and survives refresh.
3. Success replaces the URL with /project/{project_id}/story_canvas.html.
4. Public settings and per-node image/video controls render on the completed canvas.
5. A project/job mismatch returns HTTP 400 without leaking job details.
```

- [x] **Step 6: Commit the completed flow**

```bash
git add film/interactive_runtime.py smoke_tests/test_23_interactive_runtime.py docs/superpowers/plans/2026-08-07-canvas-first-generation-flow.md
git commit -m "feat: open generation jobs in story canvas"
```

### Task 4: Review Hardening

**Files:**
- Modify: `film/interactive_game_factory.py`
- Modify: `film/interactive_runtime.py`
- Modify: `film/interactive_story_canvas.py`
- Test: `smoke_tests/test_23_interactive_runtime.py`
- Test: `smoke_tests/test_24_interactive_game_factory.py`
- Test: `smoke_tests/test_25_interactive_story_canvas.py`

- [x] **Step 1: Serialize asset job completion and polling under the same lock**

- [x] **Step 2: Recompute exact node dependencies and invalidate media after public-setting regeneration**

- [x] **Step 3: Replace process-global playback state with a project-scoped runtime API and media base URL**

- [x] **Step 4: Validate drama bible fields and node durations before marking generation successful**

- [x] **Step 5: Persist incomplete-canvas contract failures and add bounded loading retries**

- [x] **Step 6: Run independent code review, full tests, browser playback, compile, and diff checks**
