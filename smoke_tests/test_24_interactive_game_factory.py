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
                self.assertTrue((project_dir / "story_graph.json").is_file())
                self.assertTrue((project_dir / "asset_manifest.json").is_file())

                story = json.loads((project_dir / "story_graph.json").read_text(encoding="utf-8"))
                assets = json.loads((project_dir / "asset_manifest.json").read_text(encoding="utf-8"))
                manifest = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))

                self.assertEqual("vibefilming.interactive_story.v1", story["schema"])
                self.assertEqual("skipped", assets["status"])
                self.assertEqual("skipped", manifest["phases"]["game_assets"]["status"])
                self.assertGreaterEqual(len(story["nodes"]), 6)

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
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"VIBEFILMING_CODEX_MODE": "mock"},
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
