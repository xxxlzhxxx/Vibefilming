import json
import http.client
import io
import os
import threading
import unittest
import urllib.error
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

    def test_node_asset_display_states(self):
        from film import interactive_story_canvas as canvas

        cases = (
            ({}, ("waiting", "等待生成", False, "")),
            (
                {"status": "image_running", "image_job": {"status": "running"}},
                ("image_running", "场景图生成中", True, ""),
            ),
            (
                {"status": "image_ready", "poster": "shots/opening.png"},
                ("awaiting_video", "等待生成视频", False, ""),
            ),
            (
                {
                    "status": "video_running",
                    "poster": "shots/opening.png",
                    "video_job": {"status": "running"},
                },
                ("video_running", "视频生成中", True, ""),
            ),
            (
                {"status": "failed", "error": "image failed"},
                ("failed", "生成失败", False, "node_image"),
            ),
            (
                {
                    "status": "failed",
                    "poster": "shots/opening.png",
                    "video_job": {"status": "failed"},
                },
                ("failed", "生成失败", False, "node_video"),
            ),
            (
                {
                    "status": "video_running",
                    "poster": "shots/opening.png",
                    "video_job": {"status": "submission_unknown"},
                },
                ("submission_unknown", "待核对提交", False, ""),
            ),
            (
                {
                    "status": "done",
                    "poster": "shots/opening.png",
                    "video": "videos/opening.mp4",
                    "video_job": {"status": "done"},
                },
                ("done", "已完成", False, ""),
            ),
        )

        for asset, expected in cases:
            with self.subTest(asset=asset):
                state = canvas._node_asset_display_state(asset)
                self.assertEqual(expected, tuple(state[key] for key in ("key", "label", "busy", "retry_action")))

    def test_canvas_payload_projects_asset_display_states(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["opening"].update(
                status="video_running",
                video_job={"status": "running"},
            )
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")
            payload = canvas.build_canvas_payload(project_dir, project_id="canvas_project")

        opening = next(node for node in payload["nodes"] if node["id"] == "opening")
        self.assertEqual("video_running", opening["asset"]["display_state"]["key"])
        self.assertTrue(opening["asset"]["display_state"]["busy"])
        self.assertTrue(all("display_state" in item for item in payload["common_assets"]))

    def test_canvas_payload_exposes_live_asset_jobs_after_refresh(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": "live-refresh-job",
                "project_id": "canvas_project",
                "action": "common",
                "node_id": "",
                "common_asset_id": "character:detective",
                "status": "running",
                "progress": 45,
                "message": "正在生成公共设定素材",
                "current_item": "character:detective",
                "completed_items": 0,
                "total_items": 1,
            }
            (jobs_dir / "live-refresh-job.json").write_text(json.dumps(job), encoding="utf-8")
            canvas._RUNNING_JOBS.clear()
            canvas._RUNNING_JOBS[("canvas_project", "common", "", "character:detective")] = "live-refresh-job"
            try:
                with patch.object(ws, "PROJECTS_ROOT", root):
                    payload = canvas.build_canvas_payload(project_dir, project_id="canvas_project")
                    html = canvas.render_story_canvas("canvas_project")
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual(["live-refresh-job"], [item["job_id"] for item in payload["active_jobs"]])
        self.assertIn("data.active_jobs", html)
        self.assertIn("pollingJobs", html)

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
            self.assertEqual(
                [str((project_dir / assets["nodes"]["right_path"]["poster"]).resolve())],
                video_calls[0]["reference_images"],
            )

    def test_node_prompts_remove_runtime_media_placeholders(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            story_path = project_dir / "story_graph.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            story["nodes"]["opening"]["asset_requirements"]["scene"] = (
                "空荡末班车厢；scene_video 与 scene_poster 占位"
            )
            story_path.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")

            assets = canvas.ensure_asset_manifest(project_dir)

        image_prompt = assets["nodes"]["opening"]["image_prompt"]
        video_prompt = assets["nodes"]["opening"]["video_prompt"]
        self.assertNotIn("scene_video", image_prompt)
        self.assertNotIn("scene_poster", image_prompt)
        self.assertNotIn("占位", image_prompt)
        self.assertNotIn("scene_video", video_prompt)
        self.assertNotIn("scene_poster", video_prompt)
        self.assertIn("不要出现字幕", image_prompt)
        self.assertIn("不要出现字幕", video_prompt)

    def test_asset_action_reports_item_level_progress(self):
        from film import interactive_story_canvas as canvas

        events = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            result = canvas.run_asset_action(
                project_dir,
                "common",
                image_generator=fake_image,
                progress_callback=events.append,
            )

        self.assertEqual("succeeded", result["status"])
        self.assertGreaterEqual(len(events), 5)
        self.assertEqual(sorted(event["progress"] for event in events), [event["progress"] for event in events])
        self.assertEqual(4, events[-1]["completed_items"])
        self.assertEqual(4, events[-1]["total_items"])
        self.assertIn(events[-1]["current_item"], result["completed"])
        self.assertTrue(events[-1]["message"])

    def test_interrupted_video_reuses_persisted_seedance_task(self):
        from film import interactive_story_canvas as canvas

        submit_calls = []
        waited = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            submit_calls.append({"prompt": prompt, **kwargs})
            return {"task_id": "duplicate-paid-task"}

        def fake_wait(task_id, save_path, **kwargs):
            waited.append(task_id)
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["right_path"].update({
                "status": "image_ready",
                "video_job": {"status": "interrupted", "task_id": "resume-task-1"},
            })
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")

            result = canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )

        self.assertEqual([], submit_calls)
        self.assertEqual(["resume-task-1"], waited)
        self.assertEqual(["right_path"], result["completed"])

    def test_unknown_video_submission_never_automatically_resubmits(self):
        from film import interactive_story_canvas as canvas

        submit_calls = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def response_lost_submit(prompt, **kwargs):
            submit_calls.append("lost")
            raise TimeoutError("submit response lost after cloud acceptance")

        def must_not_submit(prompt, **kwargs):
            submit_calls.append("duplicate")
            return {"task_id": "duplicate-paid-task"}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            with self.assertRaises(TimeoutError):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=response_lost_submit,
                )
            after_loss = canvas.ensure_asset_manifest(project_dir)["nodes"]["right_path"]
            with self.assertRaisesRegex(RuntimeError, "提交结果未知"):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=must_not_submit,
                )

        self.assertEqual(["lost"], submit_calls)
        self.assertEqual("submission_unknown", after_loss["video_job"]["status"])
        self.assertTrue(after_loss["video_job"]["submission_attempt_id"])

    def test_video_submit_response_without_task_id_is_submission_unknown(self):
        from film import film_sdk
        from film import interactive_story_canvas as canvas

        submit_calls = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def no_id_submit(prompt, **kwargs):
            submit_calls.append("no-id")
            return {"raw": {"accepted": True}}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            with self.assertRaises(film_sdk.VideoTaskSubmissionUnknown):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=no_id_submit,
                )
            unknown = canvas.ensure_asset_manifest(project_dir)["nodes"]["right_path"]
            with self.assertRaisesRegex(RuntimeError, "提交结果未知"):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=no_id_submit,
                )

        self.assertEqual(["no-id"], submit_calls)
        self.assertEqual("submission_unknown", unknown["video_job"]["status"])

    def test_video_submit_http_5xx_is_submission_unknown(self):
        from film import film_sdk

        response = urllib.error.HTTPError(
            "https://ark.invalid/contents/generations/tasks",
            500,
            "gateway failure",
            None,
            io.BytesIO(b'{"error":{"code":"InternalError"}}'),
        )
        with patch.object(film_sdk, "get_ark_key", return_value="configured"), patch.object(
            film_sdk.urllib.request,
            "urlopen",
            side_effect=response,
        ):
            with self.assertRaises(film_sdk.VideoTaskSubmissionUnknown):
                film_sdk.submit_video_task("test scene")

    def test_explicit_video_resubmit_recovers_submission_unknown(self):
        from film import interactive_story_canvas as canvas

        submit_calls = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def response_lost_submit(prompt, **kwargs):
            submit_calls.append("lost")
            raise TimeoutError("response lost")

        def confirmed_submit(prompt, **kwargs):
            submit_calls.append("confirmed")
            return {"task_id": "confirmed-new-task"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            with self.assertRaises(TimeoutError):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=response_lost_submit,
                )
            result = canvas.run_asset_action(
                project_dir,
                "node_video_resubmit",
                node_id="right_path",
                video_submitter=confirmed_submit,
                video_waiter=fake_wait,
            )

        self.assertEqual(["lost", "confirmed"], submit_calls)
        self.assertEqual(["right_path"], result["completed"])

    def test_legacy_video_waiter_signature_keeps_submitted_task_safe(self):
        from film import interactive_story_canvas as canvas

        submit_calls = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            submit_calls.append("submitted")
            return {"task_id": "legacy-waiter-task"}

        def legacy_waiter(task_id, save_path, timeout, poll_interval):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            result = canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=legacy_waiter,
            )

        self.assertEqual(["submitted"], submit_calls)
        self.assertEqual(["right_path"], result["completed"])

    def test_film_sdk_video_wait_tolerates_transient_poll_errors(self):
        from film import film_sdk

        responses = iter([
            OSError("temporary network error"),
            {"status": "running", "raw": {"status": "running"}},
            {"status": "succeeded", "video_url": "https://example.invalid/video.mp4", "raw": {}},
        ])
        progress = []

        def fake_query(task_id):
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        def fake_download(url, destination):
            Path(destination).write_bytes(b"fake-mp4")
            return Path(destination)

        with TemporaryDirectory() as tmp, patch.object(
            film_sdk,
            "query_video_task",
            fake_query,
        ), patch.object(film_sdk, "_download", fake_download), patch.object(
            film_sdk.time,
            "sleep",
            lambda _seconds: None,
        ):
            output = Path(tmp) / "video.mp4"
            result = film_sdk.wait_video_task(
                "task-with-transient-error",
                output,
                timeout=30,
                poll_interval=0,
                progress_callback=progress.append,
            )

        self.assertEqual(str(output), result["path"])
        self.assertEqual("poll_error", progress[0]["status"])
        self.assertEqual("running", progress[1]["status"])
        self.assertEqual("succeeded", progress[-1]["status"])

    def test_film_sdk_video_wait_does_not_retry_permanent_query_errors(self):
        from film import film_sdk

        calls = []

        def permanently_denied(task_id):
            calls.append(task_id)
            raise film_sdk.VideoTaskQueryError(
                task_id,
                "authorization denied",
                status_code=403,
                retryable=False,
            )

        with TemporaryDirectory() as tmp, patch.object(
            film_sdk,
            "query_video_task",
            permanently_denied,
        ), patch.object(film_sdk.time, "sleep", lambda _seconds: None):
            with self.assertRaises(film_sdk.VideoTaskQueryError):
                film_sdk.wait_video_task(
                    "permanent-query-error",
                    Path(tmp) / "video.mp4",
                    timeout=30,
                    poll_interval=0,
                )

        self.assertEqual(["permanent-query-error"], calls)

    def test_film_sdk_video_wait_rejects_cancelled_terminal_state(self):
        from film import film_sdk

        with TemporaryDirectory() as tmp, patch.object(
            film_sdk,
            "query_video_task",
            lambda _task_id: {"status": "cancelled", "raw": {"status": "cancelled"}},
        ), patch.object(film_sdk.time, "sleep", lambda _seconds: None):
            with self.assertRaises(film_sdk.VideoTaskTerminalError):
                film_sdk.wait_video_task(
                    "cancelled-task",
                    Path(tmp) / "video.mp4",
                    timeout=30,
                    poll_interval=0,
                )

    def test_permanent_video_query_error_blocks_automatic_resubmit(self):
        from film import film_sdk
        from film import interactive_story_canvas as canvas

        submit_calls = []

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            submit_calls.append("submitted")
            return {"task_id": "permission-blocked-task"}

        wait_calls = []

        def denied_waiter(task_id, save_path, **kwargs):
            wait_calls.append("denied")
            raise film_sdk.VideoTaskQueryError(task_id, "authorization denied", status_code=403)

        def recovered_waiter(task_id, save_path, **kwargs):
            wait_calls.append("recovered")
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            with self.assertRaises(film_sdk.VideoTaskQueryError):
                canvas.run_asset_action(
                    project_dir,
                    "node_video",
                    node_id="right_path",
                    video_submitter=fake_submit,
                    video_waiter=denied_waiter,
                )
            blocked = canvas.ensure_asset_manifest(project_dir)["nodes"]["right_path"]
            recovered = canvas.run_asset_action(
                project_dir,
                "node_video",
                node_id="right_path",
                video_submitter=fake_submit,
                video_waiter=recovered_waiter,
            )

        self.assertEqual(["submitted"], submit_calls)
        self.assertEqual(["denied", "recovered"], wait_calls)
        self.assertEqual("blocked", blocked["video_job"]["status"])
        self.assertEqual(["right_path"], recovered["completed"])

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

    def test_common_batch_retry_skips_valid_completed_assets(self):
        from film import interactive_story_canvas as canvas

        image_calls = []

        def fake_image(prompt, save_path, **kwargs):
            image_calls.append(str(save_path))
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            first = canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            second = canvas.run_asset_action(project_dir, "common", image_generator=fake_image)

        self.assertEqual(4, len(first["completed"]))
        self.assertEqual(4, len(image_calls))
        self.assertEqual([], second["completed"])
        self.assertEqual(4, len(second["skipped"]))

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
        self.assertIn("job.current_item", html)
        self.assertIn("job.message", html)
        self.assertNotIn("secret-sentinel-must-not-render", html)

    def test_asset_manifest_synchronizes_project_asset_phase_counts(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.run_asset_action(project_dir, "node_image", node_id="right_path", image_generator=fake_image)
            manifest = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))

        phase = manifest["phases"]["game_assets"]
        self.assertEqual("pending", phase["status"])
        self.assertEqual(4, phase["common_done"])
        self.assertEqual(4, phase["common_total"])
        self.assertEqual(1, phase["posters_done"])
        self.assertEqual(5, phase["nodes_total"])
        self.assertEqual(0, phase["videos_done"])

    def test_asset_phase_sync_preserves_blocked_state_on_read(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            manifest_path = project_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["phases"]["game_assets"] = {"status": "blocked", "reason": "manual review"}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

            canvas.ensure_asset_manifest(project_dir)
            synchronized = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual("blocked", synchronized["phases"]["game_assets"]["status"])
        self.assertEqual("manual review", synchronized["phases"]["game_assets"]["reason"])

    def test_asset_phase_running_wins_over_stale_complete_paths(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            assets = canvas.ensure_asset_manifest(project_dir)
            for node_id, item in assets["nodes"].items():
                poster = project_dir / "shots" / f"{node_id}.png"
                video = project_dir / "shots" / f"{node_id}.mp4"
                poster.write_bytes(b"poster")
                video.write_bytes(b"video")
                item.update({"status": "done", "poster": f"shots/{node_id}.png", "video": f"shots/{node_id}.mp4"})
            assets["nodes"]["opening"]["status"] = "video_running"
            (project_dir / "asset_manifest.json").write_text(
                json.dumps(assets, ensure_ascii=False),
                encoding="utf-8",
            )

            canvas._sync_project_asset_phase(project_dir, assets)
            manifest = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))

        self.assertEqual("running", manifest["phases"]["game_assets"]["status"])

    def test_blocked_asset_phase_rejects_generation_before_model_call(self):
        from film import interactive_story_canvas as canvas

        image_calls = []

        def fake_image(prompt, save_path, **kwargs):
            image_calls.append(str(save_path))
            raise AssertionError("model must not be called")

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            manifest_path = project_dir / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["phases"]["game_assets"] = {"status": "blocked", "reason": "contract failed"}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "blocked"):
                canvas.run_asset_action(project_dir, "common", image_generator=fake_image)

        self.assertEqual([], image_calls)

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
        self.assertIn('id="elapsed"', html)
        self.assertIn("updateElapsedTime", html)
        self.assertIn("stage-active", html)
        self.assertIn("window.setInterval(updateElapsedTime, 1000)", html)
        self.assertIn("window.location.replace(fullCanvasUrl)", html)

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

    def test_canvas_renders_editable_node_media_controls(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                html = canvas.render_story_canvas("canvas_project")

        self.assertIn('data-action="auto_pipeline"', html)
        self.assertIn("生成全部素材", html)
        self.assertIn('id="image-prompt"', html)
        self.assertIn('id="video-prompt"', html)
        self.assertIn("data-node-reference", html)
        self.assertIn("保存设置", html)
        self.assertIn('method:"PATCH"', html)
        self.assertIn("核对后重新提交", html)

    def test_canvas_renders_node_generation_feedback(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                html = canvas.render_story_canvas("canvas_project")

        for marker in (
            "@keyframes spin",
            "prefers-reduced-motion",
            "asset-state-overlay",
            "asset-state-spinner",
            "data-node-retry",
            "drawer-stage-status",
            "场景图生成中",
            "视频生成中",
            "setOptimisticAssetState",
            "displayState(item).label",
            ".status.submission_unknown::before",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, html)
        self.assertIn("event.stopPropagation()", html)
        self.assertIn('runAction(btn.dataset.retryAction, btn.dataset.nodeRetry)', html)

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

    def test_restart_marks_submitted_video_as_interrupted_for_resume(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            stale_job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": "stale-video-job",
                "project_id": "canvas_project",
                "action": "node_video",
                "node_id": "opening",
                "common_asset_id": "",
                "status": "running",
                "progress": 55,
                "created_at": 1,
                "result": None,
                "error": "",
            }
            (jobs_dir / "stale-video-job.json").write_text(json.dumps(stale_job), encoding="utf-8")
            assets = canvas.ensure_asset_manifest(project_dir)
            assets["nodes"]["opening"].update({
                "status": "video_running",
                "video_job": {"status": "running", "task_id": "seedance-resume-42"},
            })
            (project_dir / "asset_manifest.json").write_text(
                json.dumps(assets, ensure_ascii=False),
                encoding="utf-8",
            )
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root):
                    recovered = canvas.read_asset_job("canvas_project", "stale-video-job")
                    recovered_assets = canvas.ensure_asset_manifest(project_dir)
            finally:
                canvas._RUNNING_JOBS.clear()

        video_job = recovered_assets["nodes"]["opening"]["video_job"]
        self.assertEqual("failed", recovered["status"])
        self.assertEqual("image_ready", recovered_assets["nodes"]["opening"]["status"])
        self.assertEqual("interrupted", video_job["status"])
        self.assertEqual("seedance-resume-42", video_job["task_id"])

    def test_restart_keeps_taskless_video_submission_unknown(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            stale_job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": "unknown-submit-job",
                "project_id": "canvas_project",
                "action": "node_video",
                "node_id": "opening",
                "common_asset_id": "",
                "status": "running",
                "progress": 15,
                "created_at": 1,
                "result": None,
                "error": "",
            }
            (jobs_dir / "unknown-submit-job.json").write_text(json.dumps(stale_job), encoding="utf-8")
            assets = canvas.ensure_asset_manifest(project_dir)
            assets["nodes"]["opening"].update({
                "status": "video_running",
                "video_job": {
                    "status": "submitting",
                    "submission_attempt_id": "attempt-before-crash",
                },
            })
            (project_dir / "asset_manifest.json").write_text(
                json.dumps(assets, ensure_ascii=False),
                encoding="utf-8",
            )
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root):
                    canvas.read_asset_job("canvas_project", "unknown-submit-job")
                    recovered_assets = canvas.ensure_asset_manifest(project_dir)
            finally:
                canvas._RUNNING_JOBS.clear()

        video_job = recovered_assets["nodes"]["opening"]["video_job"]
        self.assertEqual("image_ready", recovered_assets["nodes"]["opening"]["status"])
        self.assertEqual("submission_unknown", video_job["status"])
        self.assertEqual("attempt-before-crash", video_job["submission_attempt_id"])

    def test_restart_does_not_downgrade_completed_asset_state(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
            jobs_dir.mkdir(parents=True)
            stale_job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": "outer-job-not-finished",
                "project_id": "canvas_project",
                "action": "node_image",
                "node_id": "opening",
                "common_asset_id": "",
                "status": "running",
                "progress": 95,
                "created_at": 1,
                "result": None,
                "error": "",
            }
            (jobs_dir / "outer-job-not-finished.json").write_text(json.dumps(stale_job), encoding="utf-8")
            assets = canvas.ensure_asset_manifest(project_dir)
            assets["nodes"]["opening"].update({
                "status": "image_ready",
                "image_job": {"status": "done", "finished_at": 2},
            })
            (project_dir / "asset_manifest.json").write_text(
                json.dumps(assets, ensure_ascii=False),
                encoding="utf-8",
            )
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root):
                    canvas.read_asset_job("canvas_project", "outer-job-not-finished")
                    recovered = canvas.ensure_asset_manifest(project_dir)["nodes"]["opening"]
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual("image_ready", recovered["status"])
        self.assertEqual("done", recovered["image_job"]["status"])

    def test_custom_prompts_survive_manifest_normalization(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["opening"].update({
                "image_prompt": "CUSTOM IMAGE PROMPT",
                "video_prompt": "CUSTOM VIDEO PROMPT",
            })
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")

            normalized = canvas.ensure_asset_manifest(project_dir)

        self.assertEqual("CUSTOM IMAGE PROMPT", normalized["nodes"]["opening"]["image_prompt"])
        self.assertEqual("CUSTOM VIDEO PROMPT", normalized["nodes"]["opening"]["video_prompt"])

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

    def test_node_configuration_persists_prompts_and_references(self):
        from film import interactive_story_canvas as canvas

        calls = []

        def fake_image(prompt, save_path, **kwargs):
            references = kwargs.get("reference_images") or []
            calls.append({
                "prompt": prompt,
                "references": references,
                "references_exist": all(Path(path).is_file() for path in references),
            })
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            updated = canvas.update_node_configuration(
                project_dir,
                "opening",
                image_prompt="EDITED IMAGE PROMPT",
                video_prompt="EDITED VIDEO PROMPT",
                reference_assets=[
                    "character:detective",
                    "character:detective",
                    "location:station",
                ],
            )
            canvas.run_asset_action(
                project_dir,
                "node_image",
                node_id="opening",
                image_generator=fake_image,
            )
            persisted = canvas.ensure_asset_manifest(project_dir)["nodes"]["opening"]

        self.assertEqual("EDITED IMAGE PROMPT", updated["image_prompt"])
        self.assertEqual("EDITED VIDEO PROMPT", persisted["video_prompt"])
        self.assertEqual(
            ["character:detective", "location:station"],
            persisted["reference_assets"],
        )
        self.assertEqual("EDITED IMAGE PROMPT", calls[-1]["prompt"])
        self.assertEqual(2, len(calls[-1]["references"]))
        self.assertTrue(calls[-1]["references_exist"])

    def test_node_configuration_rejects_unknown_references(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            with self.assertRaisesRegex(ValueError, "unknown reference"):
                canvas.update_node_configuration(
                    project_dir,
                    "opening",
                    image_prompt="EDITED IMAGE PROMPT",
                    video_prompt="EDITED VIDEO PROMPT",
                    reference_assets=["prop:missing"],
                )
            with self.assertRaisesRegex(ValueError, "unknown story node"):
                canvas.update_node_configuration(
                    project_dir,
                    "missing",
                    image_prompt="EDITED IMAGE PROMPT",
                    video_prompt="EDITED VIDEO PROMPT",
                    reference_assets=[],
                )

    def test_auto_pipeline_runs_in_dependency_order(self):
        from film import interactive_story_canvas as canvas

        events = []

        def fake_image(prompt, save_path, **kwargs):
            stage = "common" if "interactive_common" in str(save_path) else "poster"
            events.append(stage)
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            events.append("video")
            return {"task_id": f"video-{events.count('video')}"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            result = canvas.run_asset_action(
                project_dir,
                "auto_pipeline",
                image_generator=fake_image,
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )

        self.assertEqual(["common", "posters", "videos"], list(result["stages"]))
        self.assertLess(max(i for i, event in enumerate(events) if event == "common"), events.index("poster"))
        self.assertLess(max(i for i, event in enumerate(events) if event == "poster"), events.index("video"))
        self.assertEqual("succeeded", result["status"])

    def test_auto_pipeline_continues_after_item_failure(self):
        from film import interactive_story_canvas as canvas

        submitted = []

        def fake_image(prompt, save_path, **kwargs):
            if "left_path" in str(save_path):
                raise RuntimeError("left poster failed")
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            task_id = f"video-{len(submitted) + 1}"
            submitted.append(task_id)
            return {"task_id": task_id}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            result = canvas.run_asset_action(
                project_dir,
                "auto_pipeline",
                image_generator=fake_image,
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            assets = canvas.ensure_asset_manifest(project_dir)

        self.assertIn("left_path", result["stages"]["posters"]["failed"])
        self.assertIn("left_path", result["stages"]["videos"]["skipped"])
        self.assertEqual("failed", assets["nodes"]["left_path"]["status"])
        self.assertEqual(len(assets["nodes"]) - 1, len(submitted))
        self.assertEqual("partial", result["status"])

    def test_auto_pipeline_start_is_idempotent(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                    threading.Thread,
                    "start",
                    lambda self: None,
                ):
                    first = canvas.start_asset_job("canvas_project", "auto_pipeline")
                    second = canvas.start_asset_job("canvas_project", "auto_pipeline")
                    with self.assertRaisesRegex(RuntimeError, "already running"):
                        canvas.start_asset_job("canvas_project", "node_image", node_id="opening")
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual("queued", second["status"])

    def test_completed_auto_pipeline_returns_succeeded_noop(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            return {"task_id": "complete-task"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            canvas.run_asset_action(
                project_dir,
                "auto_pipeline",
                image_generator=fake_image,
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                threading.Thread,
                "start",
                side_effect=AssertionError("no-op must not start a worker"),
            ):
                job = canvas.start_asset_job("canvas_project", "auto_pipeline")

        self.assertEqual("succeeded", job["status"])
        self.assertTrue(job["result"]["no_op"])

    def test_auto_pipeline_worker_persists_partial_child_status(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                self.target()

        partial_result = {
            "action": "auto_pipeline",
            "status": "partial",
            "completed": [],
            "failed": {},
            "skipped": {"posters:opening": "missing dependency"},
            "stages": {},
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                    canvas,
                    "run_asset_action",
                    return_value=partial_result,
                ), patch.object(threading, "Thread", ImmediateThread):
                    job = canvas.start_asset_job("canvas_project", "auto_pipeline")
                    persisted = canvas.read_asset_job("canvas_project", job["job_id"])
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual("partial", persisted["status"])
        self.assertIn("部分", persisted["message"])

    def test_submission_unknown_video_prevents_auto_pipeline_noop(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        def fake_submit(prompt, **kwargs):
            return {"task_id": "complete-task"}

        def fake_wait(task_id, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-mp4")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            canvas.run_asset_action(
                project_dir,
                "auto_pipeline",
                image_generator=fake_image,
                video_submitter=fake_submit,
                video_waiter=fake_wait,
            )
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            assets["nodes"]["opening"]["video_job"] = {
                "status": "submission_unknown",
                "submission_attempt_id": "lost-response",
            }
            assets_path.write_text(json.dumps(assets, ensure_ascii=False), encoding="utf-8")
            canvas._RUNNING_JOBS.clear()
            try:
                with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                    threading.Thread,
                    "start",
                    lambda self: None,
                ):
                    job = canvas.start_asset_job("canvas_project", "auto_pipeline")
            finally:
                canvas._RUNNING_JOBS.clear()

        self.assertEqual("queued", job["status"])
        self.assertFalse((job.get("result") or {}).get("no_op", False))

    def test_node_configuration_replaces_unresolved_story_references(self):
        from film import interactive_story_canvas as canvas

        def fake_image(prompt, save_path, **kwargs):
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(b"fake-png")
            return {"path": str(save_path)}

        with TemporaryDirectory() as tmp:
            project_dir = self._write_project(Path(tmp))
            story_path = project_dir / "story_graph.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            story["nodes"]["opening"]["asset_requirements"]["continuity_refs"].append(
                "undeclared_reference"
            )
            story_path.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
            canvas.run_asset_action(project_dir, "common", image_generator=fake_image)
            canvas.update_node_configuration(
                project_dir,
                "opening",
                image_prompt="EDITED IMAGE PROMPT",
                video_prompt="EDITED VIDEO PROMPT",
                reference_assets=["character:detective", "location:station"],
            )
            result = canvas.run_asset_action(
                project_dir,
                "node_image",
                node_id="opening",
                image_generator=fake_image,
            )
            persisted = canvas.ensure_asset_manifest(project_dir)["nodes"]["opening"]

        self.assertEqual(["opening"], result["completed"])
        self.assertEqual([], persisted["unresolved_references"])

    def test_canvas_polling_preserves_dirty_node_editor(self):
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                html = canvas.render_story_canvas("canvas_project")

        self.assertIn("let drawerDirty = false", html)
        self.assertIn('addEventListener("input", markDrawerDirty)', html)
        self.assertIn('addEventListener("change", markDrawerDirty)', html)
        self.assertIn("renderAll(drawerDirty)", html)
        self.assertIn("if (selectedId && !preserveDrawer)", html)

    def test_runtime_updates_node_configuration(self):
        from http.server import ThreadingHTTPServer
        from film import interactive_runtime
        from film import interactive_story_canvas as canvas
        from film import workspace as ws

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_project(root)
            canvas.ensure_asset_manifest(project_dir)
            with patch.object(ws, "PROJECTS_ROOT", root):
                server = ThreadingHTTPServer(("127.0.0.1", 0), interactive_runtime.InteractiveRuntimeHandler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    connection.request(
                        "PATCH",
                        "/api/projects/canvas_project/story-canvas/nodes/opening",
                        body=json.dumps({
                            "image_prompt": "PATCHED IMAGE",
                            "video_prompt": "PATCHED VIDEO",
                            "reference_assets": ["character:detective"],
                        }),
                        headers={"Content-Type": "application/json"},
                    )
                    response = connection.getresponse()
                    payload = json.loads(response.read().decode("utf-8"))
                    connection.request(
                        "PATCH",
                        "/api/projects/canvas_project/story-canvas/nodes/opening",
                        body=json.dumps({
                            "image_prompt": "PATCHED IMAGE",
                            "video_prompt": "PATCHED VIDEO",
                            "reference_assets": [],
                            "unexpected": True,
                        }),
                        headers={"Content-Type": "application/json"},
                    )
                    invalid_response = connection.getresponse()
                    invalid_payload = json.loads(invalid_response.read().decode("utf-8"))
                finally:
                    connection.close()
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

        self.assertEqual(200, response.status)
        self.assertEqual("opening", payload["id"])
        self.assertEqual("PATCHED IMAGE", payload["asset"]["image_prompt"])
        self.assertEqual(400, invalid_response.status)
        self.assertIn("unknown fields", invalid_payload["error"])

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
