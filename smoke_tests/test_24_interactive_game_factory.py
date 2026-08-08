import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from film import interactive_game_factory
from film import interactive_runtime
from film import workspace as ws


class InteractiveGameFactoryTest(unittest.TestCase):
    def test_codex_drama_contract_uses_canvas_bible_keys(self):
        runner = (
            Path(interactive_game_factory.__file__).resolve().parent
            / "codex_game_agent_runner.mjs"
        ).read_text(encoding="utf-8")

        self.assertIn('top-level keys "characters", "locations", and "props"', runner)

    def test_start_game_job_returns_project_scoped_canvas_url(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                interactive_runtime.threading.Thread,
                "start",
            ):
                result = interactive_runtime._start_game_job(
                    "一座会改变记忆的剧院",
                    "branching_cinema",
                    "中文 项目",
                )

        self.assertEqual(
            result["canvas_url"],
            (
                "/project/%E4%B8%AD%E6%96%87%20%E9%A1%B9%E7%9B%AE/"
                f"story_canvas.html?job={result['job_id']}"
            ),
        )
        self.assertEqual(f"/?job={result['job_id']}", result["job_url"])

    def test_successful_game_job_starts_automatic_asset_pipeline(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            generated = {
                "project_id": "auto_project",
                "project_dir": str(root / "auto_project"),
                "template_id": "branching_cinema",
                "test_status": "passed",
            }
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                interactive_game_factory,
                "create_agent_game_project",
                return_value=generated,
            ), patch.object(
                canvas,
                "start_asset_job",
                return_value={"job_id": "asset-auto-1", "status": "queued"},
            ) as start_assets, patch.object(
                interactive_runtime.threading.Thread,
                "start",
                lambda thread: thread.run(),
            ):
                started = interactive_runtime._start_game_job(
                    "自动生成一部互动短剧",
                    "branching_cinema",
                    "auto_project",
                )
                persisted = interactive_runtime._read_job(started["job_id"])

        start_assets.assert_called_once_with("auto_project", "auto_pipeline")
        self.assertEqual("succeeded", persisted["status"])
        self.assertEqual("asset-auto-1", persisted["result"]["asset_job_id"])

    def test_asset_pipeline_start_failure_does_not_fail_story_job(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                interactive_game_factory,
                "create_agent_game_project",
                return_value={
                    "project_id": "auto_project",
                    "project_dir": str(root / "auto_project"),
                    "template_id": "branching_cinema",
                    "test_status": "passed",
                },
            ), patch.object(
                canvas,
                "start_asset_job",
                side_effect=RuntimeError("asset queue unavailable"),
            ), patch.object(
                interactive_runtime.threading.Thread,
                "start",
                lambda thread: thread.run(),
            ):
                started = interactive_runtime._start_game_job(
                    "自动生成一部互动短剧",
                    "branching_cinema",
                    "auto_project",
                )
                persisted = interactive_runtime._read_job(started["job_id"])

        self.assertEqual("succeeded", persisted["status"])
        self.assertIn("asset queue unavailable", persisted["result"]["asset_generation_error"])

    def test_game_job_state_is_written_through_an_atomic_temporary_file(self):
        observed_paths = []
        original_write_text = Path.write_text

        def observe_write(path, *args, **kwargs):
            observed_paths.append(path.name)
            return original_write_text(path, *args, **kwargs)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(Path, "write_text", observe_write):
                interactive_runtime._write_job({
                    "job_id": "game_atomic_test",
                    "status": "running",
                    "stages": {},
                })

        self.assertTrue(any(".tmp." in name for name in observed_paths))
        self.assertNotIn("game_atomic_test.json", observed_paths)

    def test_story_only_graph_and_bible_contract(self):
        brief = "赛博茶馆里调查一封会自己改写的信"
        story = interactive_game_factory.build_story_graph_from_brief(brief)
        bible = interactive_game_factory.build_drama_bible_from_brief(brief, story)

        self.assertGreaterEqual(len(story["nodes"]), 8)
        self.assertGreaterEqual(
            sum(bool(node.get("ending")) for node in story["nodes"].values()),
            3,
        )
        self.assertEqual({"courage", "trust", "clue"}, set(bible["variables"]))
        self.assertEqual(story["title"], bible["title"])
        declared_refs = {
            *bible["characters"],
            *bible["locations"],
            *bible["props"],
        }
        required_refs = {
            ref
            for node in story["nodes"].values()
            for ref in node["asset_requirements"]["continuity_refs"]
        }
        self.assertEqual(set(), required_refs - declared_refs)

    def test_interactive_drama_playtest_rejects_invalid_bible_and_duration(self):
        with TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            story = interactive_game_factory.build_story_graph_from_brief("雨夜剧院")
            story["nodes"][story["start_node"]]["duration"] = '<img src=x onerror="alert(1)">'
            (project_dir / "story_graph.json").write_text(
                json.dumps(story, ensure_ascii=False),
                encoding="utf-8",
            )
            (project_dir / "drama_bible.json").write_text("[]", encoding="utf-8")

            report = interactive_game_factory.test_interactive_drama(
                project_dir,
                {
                    "interactive_drama_contract": {
                        "min_nodes": 8,
                        "min_endings": 3,
                    }
                },
            )

        self.assertEqual("failed", report["status"])
        failed_assertions = {
            check["assert"]
            for check in report["checks"]
            if check["status"] == "fail"
        }
        self.assertIn("valid drama_bible.json", failed_assertions)
        self.assertTrue(any("valid duration" in item for item in failed_assertions))

    def test_create_plain_game_project_without_media_assets(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root):
                result = interactive_game_factory.create_plain_game_project(
                    "赛博茶馆里调查一封会自己改写的信",
                    project_id="plain_game_test",
                )

                project_dir = root / "plain_game_test"
                self.assertEqual(str(project_dir), result["project_dir"])
                self.assertTrue((project_dir / "game_template.json").is_file())
                self.assertTrue((project_dir / "drama_bible.json").is_file())
                self.assertTrue((project_dir / "story_graph.json").is_file())
                self.assertTrue((project_dir / "asset_manifest.json").is_file())
                self.assertTrue((project_dir / "drama_playtest_report.json").is_file())
                self.assertTrue((project_dir / "runtime_story_validation.json").is_file())
                self.assertTrue((project_dir / "game_canvas.json").is_file())
                self.assertTrue((project_dir / "game_canvas.html").is_file())

                story = json.loads((project_dir / "story_graph.json").read_text(encoding="utf-8"))
                assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))
                drama_report = json.loads((project_dir / "drama_playtest_report.json").read_text(encoding="utf-8"))
                runtime_report = json.loads((project_dir / "runtime_story_validation.json").read_text(encoding="utf-8"))
                canvas = json.loads((project_dir / "game_canvas.json").read_text(encoding="utf-8"))
                manifest = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
                canvas_columns = {column["id"]: column for column in canvas["columns"]}

                self.assertEqual("vibefilming.interactive_story.v1", story["schema"])
                self.assertEqual("skipped", assets["status"])
                self.assertEqual("passed", drama_report["status"])
                self.assertEqual("passed", runtime_report["status"])
                self.assertEqual([], runtime_report["issues"])
                self.assertEqual("done", manifest["phases"]["drama_playtest"]["status"])
                self.assertEqual("done", manifest["phases"]["runtime_story_validation"]["status"])
                self.assertEqual("done", manifest["phases"]["game_canvas"]["status"])
                self.assertEqual("skipped", manifest["phases"]["game_assets"]["status"])
                self.assertEqual("skipped", manifest["interactive_game"]["asset_generation"])
                self.assertEqual("passed", result["test_status"])
                self.assertEqual("branching_cinema_v1", result["template_id"])
                self.assertEqual("剧本生成", canvas_columns["agent"]["title"])
                self.assertEqual("done", canvas_columns["agent"]["status"])
                self.assertEqual("剧本测试", canvas_columns["test"]["title"])
                self.assertEqual("done", canvas_columns["test"]["status"])
                self.assertGreaterEqual(len(story["nodes"]), 8)
                self.assertEqual(len(story["nodes"]), len(assets["nodes"]))
                self.assertEqual(
                    [],
                    interactive_runtime._validate_story_graph(
                        story,
                        interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
                    ),
                )

                for node in story["nodes"].values():
                    self.assertNotIn("video", node)
                    self.assertIn("asset_requirements", node)
                for node in assets["nodes"].values():
                    self.assertEqual("skipped", node["status"])
                    self.assertEqual("", node["video"])

    def test_plain_game_files_can_build_runtime_package(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root):
                result = interactive_game_factory.create_plain_game_project("雨林遗迹解谜", project_id="runtime_test")

            old_graph = interactive_runtime._STATE.get("graph_path")
            old_template = interactive_runtime._STATE.get("template_path")
            old_assets = interactive_runtime._STATE.get("assets_path")
            try:
                interactive_runtime._STATE["graph_path"] = Path(result["story_graph_path"])
                interactive_runtime._STATE["template_path"] = Path(result["template_path"])
                interactive_runtime._STATE["assets_path"] = Path(result["asset_manifest_path"])
                package = interactive_runtime._build_runtime_package()
            finally:
                interactive_runtime._STATE["graph_path"] = old_graph
                interactive_runtime._STATE["template_path"] = old_template
                interactive_runtime._STATE["assets_path"] = old_assets

            self.assertEqual("vibefilming.interactive_runtime_package.v1", package["schema"])
            self.assertIn("playable_story", package)
            self.assertEqual("skipped", package["playable_story"]["nodes"]["opening"]["asset_status"])

    def test_agent_game_project_builds_framework_canvas_and_pending_assets(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"VIBEFILMING_CODEX_MODE": "mock"},
            ):
                result = interactive_game_factory.create_agent_game_project(
                    "塔防：月球基地抵御陨石机器人",
                    project_id="agent_game_test",
                    template_id="tower_defense",
                )

            project_dir = root / "agent_game_test"
            manifest = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
            report = json.loads((project_dir / "game_playtest_report.json").read_text(encoding="utf-8"))
            assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))

            self.assertEqual("tower_defense", result["template_id"])
            self.assertTrue((project_dir / "game_framework" / "index.html").is_file())
            self.assertTrue((project_dir / "game_framework" / "game.js").is_file())
            self.assertTrue((project_dir / "game_canvas.html").is_file())
            self.assertEqual("passed", report["status"])
            self.assertEqual("pending", assets["status"])
            self.assertEqual("done", manifest["phases"]["game_framework"]["status"])
            self.assertEqual("done", manifest["phases"]["game_canvas"]["status"])
            self.assertEqual("pending", manifest["phases"]["game_assets"]["status"])

    def test_interactive_drama_agent_contract_requires_story_and_framework(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"VIBEFILMING_CODEX_MODE": "mock"},
            ):
                result = interactive_game_factory.create_agent_game_project(
                    "互动短剧：暴雨夜的海岛医院",
                    project_id="drama_agent_test",
                    template_id="branching_cinema",
                )

            project_dir = root / "drama_agent_test"
            drama_report = json.loads((project_dir / "drama_playtest_report.json").read_text(encoding="utf-8"))
            story = json.loads((project_dir / "story_graph.json").read_text(encoding="utf-8"))
            self.assertEqual("branching_cinema", result["template_id"])
            self.assertTrue((project_dir / "drama_bible.json").is_file())
            self.assertEqual("passed", drama_report["status"])
            self.assertGreaterEqual(len(story["nodes"]), 8)
            self.assertGreaterEqual(sum(bool(node.get("ending")) for node in story["nodes"].values()), 3)
            self.assertEqual(
                [],
                interactive_runtime._validate_story_graph(
                    story,
                    interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
                ),
            )

    def test_background_job_persists_progress_until_generation_finishes(self):
        from film import interactive_story_canvas as canvas

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"VIBEFILMING_CODEX_MODE": "mock"},
            ), patch.object(
                canvas,
                "start_asset_job",
                return_value={"job_id": "asset-background", "status": "queued"},
            ):
                job = interactive_runtime._start_game_job(
                    "互动短剧：雨夜医院",
                    "branching_cinema",
                    "background_job_test",
                )
                current = interactive_runtime._read_job(job["job_id"])
                for _ in range(100):
                    if current["status"] in {"succeeded", "failed"}:
                        break
                    time.sleep(0.01)
                    current = interactive_runtime._read_job(job["job_id"])

            self.assertEqual("succeeded", current["status"])
            self.assertEqual(100, current["progress"])
            self.assertEqual("passed", current["result"]["test_status"])
            self.assertIn("codex", current["stages"])


if __name__ == "__main__":
    unittest.main()
