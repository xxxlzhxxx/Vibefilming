import json
import http.client
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


class InteractiveStoryCanvasTest(unittest.TestCase):
    def _write_project(self, root: Path) -> Path:
        project_dir = root / "canvas_project"
        project_dir.mkdir()
        manifest = {
            "project_id": "canvas_project",
            "brief": "雨夜车站里的失踪案",
            "phases": {"game_story": {"status": "done"}, "game_assets": {"status": "pending"}},
            "interactive_game": {"template_id": "branching_cinema_v1"},
        }
        bible = {
            "title": "雨夜车站",
            "logline": "侦探必须决定相信谁。",
            "theme": "信任与真相",
            "visual_style": "写实电影感，冷雨与暖色站灯形成对比。",
            "characters": {"detective": "穿深色风衣的年轻侦探"},
            "locations": {"station": "雨夜封闭的旧火车站"},
            "props": {"ticket": "边缘烧焦的蓝色车票"},
        }
        story = {
            "schema": "vibefilming.interactive_story.v1",
            "template_id": "branching_cinema_v1",
            "title": "雨夜车站",
            "start_node": "opening",
            "nodes": {
                "opening": {
                    "title": "封站前一分钟",
                    "subtitle": "侦探发现两条互相矛盾的线索。",
                    "duration": 8,
                    "mood": "紧张",
                    "asset_requirements": {"scene": "雨夜站台", "continuity_refs": ["detective", "station"]},
                    "choices": [
                        {"id": "follow", "text": "追随脚印", "next": "left_path", "effects": {"courage": 1}},
                        {"id": "inspect", "text": "检查车票", "next": "right_path", "effects": {"clue": 1}},
                    ],
                },
                "left_path": {
                    "title": "废弃月台",
                    "subtitle": "脚印通向黑暗。",
                    "duration": 7,
                    "mood": "压迫",
                    "asset_requirements": {"scene": "废弃月台", "continuity_refs": ["detective", "station"]},
                    "choices": [{"id": "enter", "text": "走入黑暗", "next": "true_end", "effects": {"courage": 1}}],
                },
                "right_path": {
                    "title": "售票室",
                    "subtitle": "车票背面写着一个名字。",
                    "duration": 7,
                    "mood": "悬疑",
                    "asset_requirements": {"scene": "旧售票室", "continuity_refs": ["detective", "ticket"]},
                    "choices": [{"id": "reveal", "text": "公开名字", "next": "open_end", "effects": {"clue": 1}}],
                },
                "true_end": {
                    "title": "找到失踪者",
                    "subtitle": "真相被完整揭开。",
                    "duration": 9,
                    "mood": "释然",
                    "asset_requirements": {"scene": "晨光站台", "continuity_refs": ["detective", "station"]},
                    "ending": "true",
                    "choices": [],
                },
                "open_end": {
                    "title": "下一班列车",
                    "subtitle": "谜团留下新的入口。",
                    "duration": 9,
                    "mood": "余韵",
                    "asset_requirements": {"scene": "驶离的列车", "continuity_refs": ["detective", "ticket"]},
                    "ending": "open",
                    "choices": [],
                },
            },
        }
        assets = {
            "schema": "vibefilming.asset_manifest.v1",
            "status": "pending",
            "consistency_bible": {
                "visual_style": bible["visual_style"],
                "characters": bible["characters"],
                "locations": bible["locations"],
            },
            "nodes": {
                "opening": {"status": "image_ready", "poster": "shots/opening.png", "video": ""},
            },
        }
        for name, data in (
            ("manifest.json", manifest),
            ("drama_bible.json", bible),
            ("story_graph.json", story),
            ("asset_manifest.json", assets),
        ):
            (project_dir / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (project_dir / "shots").mkdir()
        (project_dir / "shots" / "opening.png").write_bytes(b"existing-poster")
        return project_dir

    def test_canvas_payload_builds_branching_tree(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            payload = canvas.build_canvas_payload(project_dir, project_id="canvas_project")

        self.assertEqual("vibefilming.interactive_story_canvas.v1", payload["schema"])
        self.assertEqual(5, len(payload["nodes"]))
        self.assertEqual(4, len(payload["edges"]))
        nodes = {node["id"]: node for node in payload["nodes"]}
        self.assertEqual(0, nodes["opening"]["depth"])
        self.assertEqual(2, nodes["true_end"]["depth"])
        self.assertEqual(2, nodes["open_end"]["depth"])
        self.assertEqual("/project/canvas_project/shots/opening.png", nodes["opening"]["asset"]["poster_url"])
        self.assertEqual(
            ["追随脚印", "检查车票", "走入黑暗", "公开名字"],
            [edge["label"] for edge in payload["edges"]],
        )
        common_kinds = {item["kind"] for item in payload["common_assets"]}
        self.assertEqual({"character", "location", "prop", "style"}, common_kinds)

    def test_canvas_normalizes_codex_bible_aliases_and_recurring_props(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            bible_path = project_dir / "drama_bible.json"
            bible = json.loads(bible_path.read_text(encoding="utf-8"))
            bible["character_bible"] = {
                "侦探": {"appearance": "深色风衣，银色胸针"},
            }
            bible["location_bible"] = {
                "旧火车站": "雨夜封闭的旧火车站",
            }
            bible.pop("characters", None)
            bible.pop("locations", None)
            bible.pop("props", None)
            bible_path.write_text(json.dumps(bible, ensure_ascii=False), encoding="utf-8")

            story_path = project_dir / "story_graph.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            for node in story["nodes"].values():
                node["asset_requirements"]["continuity_refs"] = [
                    "侦探深色风衣",
                    "旧火车站",
                    "烧焦车票",
                ]
            story_path.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")

            payload = canvas.build_canvas_payload(project_dir, project_id="canvas_project")

        common = {item["id"]: item for item in payload["common_assets"]}
        self.assertIn("character:侦探", common)
        self.assertIn("location:旧火车站", common)
        self.assertIn("prop:烧焦车票", common)
        opening = next(node for node in payload["nodes"] if node["id"] == "opening")
        self.assertIn("character:侦探", opening["asset"]["reference_assets"])
        self.assertEqual({"侦探"}, set(payload["public_settings"]["characters"]))
        self.assertEqual({"旧火车站"}, set(payload["public_settings"]["locations"]))

    def test_atomic_json_writes_do_not_share_a_temporary_file(self):
        from film import interactive_story_canvas as canvas

        barrier = threading.Barrier(2)
        errors = []
        original_write_text = Path.write_text

        def synchronized_write(path, *args, **kwargs):
            result = original_write_text(path, *args, **kwargs)
            if ".tmp" in path.name:
                barrier.wait(timeout=2)
            return result

        with TemporaryDirectory() as tmp:
            destination = Path(tmp) / "state.json"

            def write(value):
                try:
                    canvas._write_json_atomic(destination, value)
                except Exception as exc:
                    errors.append(exc)

            with patch.object(Path, "write_text", synchronized_write):
                threads = [
                    threading.Thread(target=write, args=({"writer": index},))
                    for index in range(2)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=3)

            written = json.loads(destination.read_text(encoding="utf-8"))

        self.assertEqual([], errors)
        self.assertIn(written["writer"], {0, 1})

    def test_asset_actions_generate_public_poster_and_video_outputs(self):
        from film import interactive_story_canvas as canvas

        image_calls = []
        video_calls = []

        def fake_image(prompt, save_path, reference_images=None, size="", watermark=True):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            image_calls.append({"prompt": prompt, "refs": list(reference_images or []), "size": size})
            return {"path": str(save_path), "url": "https://example.invalid/image.png", "raw": {}, "body": {}}

        def fake_submit(prompt, **kwargs):
            video_calls.append({"prompt": prompt, **kwargs})
            return {"task_id": "video-task-1", "model": "fake-video", "raw": {}, "body": {}}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path), "raw": {"id": task_id}}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            common_result = canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            image_result = canvas.run_asset_action(
                project_dir,
                "node_image",
                node_id="right_path",
                image_generator=fake_image,
            )
            video_result = canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))

            self.assertEqual(4, len(common_result["completed"]))
            self.assertEqual("right_path", image_result["completed"][0])
            self.assertEqual("right_path", video_result["completed"][0])
            self.assertTrue((project_dir / assets["nodes"]["right_path"]["poster"]).is_file())
            self.assertTrue((project_dir / assets["nodes"]["right_path"]["video"]).is_file())
            self.assertEqual("done", assets["nodes"]["right_path"]["status"])
            self.assertGreaterEqual(len(image_calls[-1]["refs"]), 2)
            self.assertEqual("video-task-1", assets["nodes"]["right_path"]["video_job"]["task_id"])
            self.assertGreaterEqual(len(video_calls[0]["reference_images"]), 2)

    def test_regenerating_a_poster_invalidates_the_dependent_video(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            return {"task_id": "video-task-2"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            node_asset = json.loads(
                (project_dir / "asset_manifest.json").read_text(encoding="utf-8")
            )["nodes"]["right_path"]

        self.assertEqual("", node_asset["video"])
        self.assertEqual({}, node_asset["video_job"])
        self.assertEqual("image_ready", node_asset["status"])

    def test_regenerating_common_asset_invalidates_dependent_node_media(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            return {"task_id": "video-task-common-refresh"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            canvas.run_asset_action(
                project_dir,
                "common",
                common_asset_id="character:detective",
                image_generator=fake_image,
            )
            node_asset = json.loads(
                (project_dir / "asset_manifest.json").read_text(encoding="utf-8")
            )["nodes"]["right_path"]

        self.assertEqual("", node_asset["poster"])
        self.assertEqual("", node_asset["video"])
        self.assertEqual("pending", node_asset["status"])
        self.assertEqual({}, node_asset["image_job"])
        self.assertEqual({}, node_asset["video_job"])

    def test_reference_assets_are_recomputed_with_only_the_best_match(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            bible_path = project_dir / "drama_bible.json"
            bible = json.loads(bible_path.read_text(encoding="utf-8"))
            bible["characters"] = {"station_master": "wears a navy uniform"}
            bible["locations"] = {"station": "an abandoned station"}
            bible_path.write_text(json.dumps(bible), encoding="utf-8")
            story_path = project_dir / "story_graph.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            story["nodes"]["opening"]["asset_requirements"]["continuity_refs"] = ["station"]
            story_path.write_text(json.dumps(story), encoding="utf-8")
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["opening"]["reference_assets"] = ["character:removed"]
            assets_path.write_text(json.dumps(assets), encoding="utf-8")

            normalized = canvas.ensure_asset_manifest(project_dir)

        references = normalized["nodes"]["opening"]["reference_assets"]
        self.assertEqual(["location:station", "style:visual_style"], references)

    def test_asset_job_reads_persisted_state_while_holding_job_lock(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        class ProbeLock:
            def __init__(self):
                self.held = False

            def __enter__(self):
                self.held = True
                return self

            def __exit__(self, exc_type, exc, traceback):
                self.held = False

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            job_path = jobs_dir / "guarded.json"
            job_path.write_text(json.dumps({
                "job_id": "guarded",
                "project_id": "canvas_project",
                "status": "succeeded",
            }), encoding="utf-8")
            probe = ProbeLock()
            original_read = canvas._read_json

            def guarded_read(path):
                self.assertTrue(probe.held)
                return original_read(path)

            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                canvas,
                "_JOB_LOCK",
                probe,
            ), patch.object(canvas, "_read_json", guarded_read):
                result = canvas.read_asset_job("canvas_project", "guarded")

        self.assertEqual("succeeded", result["status"])

    def test_node_video_requires_a_generated_poster(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            with self.assertRaisesRegex(ValueError, "场景图"):
                canvas.run_asset_action(project_dir, "node_video", node_id="left_path")

    def test_batch_images_preserve_successful_siblings_when_one_fails(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, reference_images=None, **kwargs):
            if "right_path" in str(save_path):
                raise RuntimeError("synthetic image failure")
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path), "url": "https://example.invalid/image.png", "raw": {}, "body": {}}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            result = canvas.run_asset_action(project_dir, "batch_images", image_generator=fake_image)
            assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))

        self.assertIn("right_path", result["failed"])
        self.assertIn("left_path", result["completed"])
        self.assertTrue(assets["nodes"]["left_path"]["poster"])
        self.assertEqual("failed", assets["nodes"]["right_path"]["status"])
        self.assertIn("synthetic image failure", assets["nodes"]["right_path"]["error"])

    def test_batch_images_report_missing_references_as_skipped(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            result = canvas.run_asset_action(project_dir, "batch_images")

        self.assertIn("right_path", result["skipped"])
        self.assertNotIn("right_path", result["failed"])
        self.assertIn("公共设定", result["skipped"]["right_path"])

    def test_batch_images_regenerate_a_missing_poster_file(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            (project_dir / "shots" / "opening.png").unlink()
            result = canvas.run_asset_action(project_dir, "batch_images", image_generator=fake_image)
            assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))

        self.assertIn("opening", result["completed"])
        self.assertNotIn("opening", result["skipped"])
        self.assertTrue(assets["nodes"]["opening"]["poster"])

    def test_running_common_reference_blocks_node_generation_even_with_an_old_file(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["common_assets"]["character:detective"]["status"] = "running"
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "公共设定"):
                canvas.run_asset_action(
                    project_dir,
                    "node_image",
                    node_id="right_path",
                    image_generator=fake_image,
                )

    def test_rendered_canvas_embeds_project_graph_without_secrets(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"ARK_API_KEY": "secret-sentinel-must-not-render"},
            ):
                html = canvas.render_story_canvas("canvas_project")

        self.assertIn("雨夜车站", html)
        self.assertIn('"opening"', html)
        self.assertIn("/api/projects/canvas_project/story-canvas", html)
        self.assertIn("/api/projects/canvas_project/asset-jobs", html)
        self.assertIn('/?play=1&project=${encodeURIComponent(projectId)}', html)
        self.assertNotIn('fetch("/api/games/open"', html)
        self.assertIn("job.result?.skipped", html)
        self.assertNotIn("secret-sentinel-must-not-render", html)

    def test_loading_canvas_polls_project_job_and_replaces_on_success(self):
        from film import interactive_story_canvas as canvas

        html = canvas.render_story_canvas_loading(
            "loading_project",
            "game_abc123",
            {
                "job_id": "game_abc123",
                "project_id": "loading_project",
                "status": "running",
                "progress": 42,
                "message": "正在设计剧情分支",
                "stages": {},
                "events": [],
            },
        )

        self.assertIn("正在生成剧情画布", html)
        self.assertIn("/api/jobs/game_abc123", html)
        self.assertIn('expectedProjectId = "loading_project"', html)
        self.assertIn("window.location.replace", html)
        self.assertIn("公共设定", html)
        self.assertIn("剧情节点", html)
        self.assertIn("networkFailures", html)
        self.assertIn("window.setTimeout(poll", html)

    def test_canvas_normalizes_untrusted_duration_before_rendering(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        payload = '<img src=x onerror="globalThis.durationXss=true">'
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            story_path = project_dir / "story_graph.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            story["nodes"]["opening"]["duration"] = payload
            story_path.write_text(json.dumps(story), encoding="utf-8")
            with patch.object(ws, "PROJECTS_ROOT", root):
                html = canvas.render_story_canvas("canvas_project")

        self.assertNotIn(payload, html)
        self.assertIn('"duration": 8', html)

    def test_story_canvas_ready_rejects_malformed_bible(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            (project_dir / "drama_bible.json").write_text("[]", encoding="utf-8")
            with patch.object(ws, "PROJECTS_ROOT", root):
                ready = canvas.story_canvas_ready("canvas_project")

        self.assertFalse(ready)

    def test_story_canvas_job_rejects_project_mismatch(self):
        from http.server import ThreadingHTTPServer
        from film import interactive_runtime
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root):
                interactive_runtime._write_job({
                    "job_id": "game_wrong",
                    "project_id": "another_project",
                    "status": "running",
                    "stages": {},
                    "events": [],
                })
                server = ThreadingHTTPServer(
                    ("127.0.0.1", 0),
                    interactive_runtime.InteractiveRuntimeHandler,
                )
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection(
                    "127.0.0.1",
                    server.server_port,
                    timeout=5,
                )
                try:
                    connection.request(
                        "GET",
                        "/project/loading_project/story_canvas.html?job=game_wrong",
                    )
                    response = connection.getresponse()
                    body = response.read().decode("utf-8")
                finally:
                    connection.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

        self.assertEqual(400, response.status)
        self.assertIn("任务与项目不匹配", body)
        self.assertNotIn("another_project", body)

    def test_succeeded_job_with_missing_canvas_is_persisted_as_failed(self):
        from http.server import ThreadingHTTPServer
        from film import interactive_runtime
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root):
                interactive_runtime._write_job({
                    "job_id": "game_missing_canvas",
                    "project_id": "missing_canvas",
                    "status": "succeeded",
                    "stages": {},
                    "events": [],
                })
                server = ThreadingHTTPServer(
                    ("127.0.0.1", 0),
                    interactive_runtime.InteractiveRuntimeHandler,
                )
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection(
                    "127.0.0.1",
                    server.server_port,
                    timeout=5,
                )
                try:
                    connection.request(
                        "GET",
                        "/project/missing_canvas/story_canvas.html?job=game_missing_canvas",
                    )
                    response = connection.getresponse()
                    response.read()
                    persisted = interactive_runtime._read_job("game_missing_canvas")
                finally:
                    connection.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

        self.assertEqual(200, response.status)
        self.assertEqual("failed", persisted["status"])
        self.assertIn("画布文件不完整", persisted["error"])

    def test_rendered_canvas_keeps_unicode_project_id_for_play_handoff(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = self._write_project(root)
            project_dir = root / "中文项目"
            original.rename(project_dir)
            manifest_path = project_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["project_id"] = "中文项目"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with patch.object(ws, "PROJECTS_ROOT", root):
                html = canvas.render_story_canvas("中文项目")

        self.assertIn('const projectId = "中文项目";', html)
        self.assertIn("/api/projects/%E4%B8%AD%E6%96%87%E9%A1%B9%E7%9B%AE/story-canvas", html)

    def test_film_sdk_prefers_ark_environment_model_aliases(self):
        from film import film_sdk

        with patch.dict(
            os.environ,
            {
                "ARK_DEFAULT_CHAT_MODEL": "chat-from-env",
                "ARK_DEFAULT_IMAGE_MODEL": "image-from-env",
                "ARK_DEFAULT_VIDEO_MODEL": "video-from-env",
            },
            clear=False,
        ):
            self.assertEqual("chat-from-env", film_sdk.get_model("text", "fallback"))
            self.assertEqual("image-from-env", film_sdk.get_model("image", "fallback"))
            self.assertEqual("video-from-env", film_sdk.get_model("video", "fallback"))

    def test_asset_jobs_reject_overlapping_batch_and_node_work(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root), patch.object(threading.Thread, "start", lambda self: None):
                    canvas.start_asset_job("canvas_project", "node_image", node_id="left_path")
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        canvas.start_asset_job("canvas_project", "batch_images")
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        canvas.start_asset_job("canvas_project", "node_video", node_id="left_path")
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        canvas.start_asset_job(
                            "canvas_project",
                            "common",
                            common_asset_id="character:detective",
                        )
            finally:
                canvas._RUNNING_JOBS.clear()

    def test_asset_jobs_mark_unrecoverable_persisted_work_failed_after_restart(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            stale_job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": "stale-job",
                "project_id": "canvas_project",
                "action": "node_image",
                "node_id": "left_path",
                "common_asset_id": "",
                "status": "running",
                "progress": 40,
                "created_at": 1,
                "result": None,
                "error": "",
            }
            (jobs_dir / "stale-job.json").write_text(json.dumps(stale_job), encoding="utf-8")
            canvas.ensure_asset_manifest(project_dir)
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["left_path"].update({
                "status": "image_running",
                "image_job": {"status": "running"},
            })
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root), patch.object(threading.Thread, "start", lambda self: None):
                    canvas.start_asset_job("canvas_project", "node_image", node_id="left_path")
                    recovered = canvas.read_asset_job("canvas_project", "stale-job")
                    recovered_assets = canvas.ensure_asset_manifest(project_dir)
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual("failed", recovered["status"])
        self.assertIn("重启", recovered["error"])
        self.assertEqual("failed", recovered_assets["nodes"]["left_path"]["status"])
        self.assertEqual("failed", recovered_assets["nodes"]["left_path"]["image_job"]["status"])

    def test_asset_job_ids_cannot_escape_the_project_job_directory(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                with self.assertRaisesRegex(ValueError, "job_id"):
                    canvas.read_asset_job("canvas_project", "../../manifest")

    def test_safe_asset_names_include_a_collision_resistant_suffix(self):
        from film import interactive_story_canvas as canvas

        first = canvas._safe_name("scene/a")
        second = canvas._safe_name("scene?a")

        self.assertNotEqual(first, second)
        self.assertLessEqual(len(first), 100)
        self.assertLessEqual(len(second), 100)

    def test_runtime_serves_canvas_payload_and_rejects_unknown_node(self):
        from http.server import ThreadingHTTPServer
        from film import interactive_runtime
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                server = ThreadingHTTPServer(("127.0.0.1", 0), interactive_runtime.InteractiveRuntimeHandler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    connection.request("GET", "/project/canvas_project/story_canvas.html")
                    canvas_response = connection.getresponse()
                    canvas_body = canvas_response.read().decode("utf-8")
                    connection.request("GET", "/api/projects/canvas_project/story-canvas")
                    payload_response = connection.getresponse()
                    payload = json.loads(payload_response.read().decode("utf-8"))
                    connection.request(
                        "POST",
                        "/api/projects/canvas_project/asset-jobs",
                        body=json.dumps({"action": "node_image", "node_id": "missing_node"}),
                        headers={"Content-Type": "application/json"},
                    )
                    invalid_response = connection.getresponse()
                    invalid_response.read()
                    connection.request("GET", "/api/projects/..%2Fcanvas_project/story-canvas")
                    traversal_response = connection.getresponse()
                    traversal_response.read()
                finally:
                    connection.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

        self.assertEqual(200, canvas_response.status)
        self.assertIn("互动剧制作画布", canvas_body)
        self.assertEqual(200, payload_response.status)
        self.assertEqual("vibefilming.interactive_story_canvas.v1", payload["schema"])
        self.assertEqual(400, invalid_response.status)
        self.assertEqual(400, traversal_response.status)


if __name__ == "__main__":
    unittest.main()
