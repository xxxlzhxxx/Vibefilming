import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from film import interactive_runtime
from film import workspace as ws


class InteractiveRuntimeTest(unittest.TestCase):
    def _write_cover_project(self, root: Path, project_id: str = "cover_project") -> Path:
        project_dir = root / project_id
        (project_dir / "shots").mkdir(parents=True)
        (project_dir / "common").mkdir()
        manifest = {
            "project_id": project_id,
            "brief": "雨夜车站的分支谜案",
            "interactive_game": {
                "template_id": "branching_cinema_v1",
                "asset_generation": "done",
            },
        }
        story = {
            "start_node": "opening",
            "nodes": {"opening": {}, "ending": {}},
        }
        assets = {
            "nodes": {
                "opening": {"poster": "shots/opening.png"},
                "ending": {"poster": "shots/ending.png"},
            },
            "common_assets": {
                "style:visual": {"image": "common/style.png"},
            },
        }
        for name, payload in (
            ("manifest.json", manifest),
            ("story_graph.json", story),
            ("asset_manifest.json", assets),
        ):
            (project_dir / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        (project_dir / "shots" / "opening.png").write_bytes(b"opening")
        (project_dir / "shots" / "ending.png").write_bytes(b"ending")
        (project_dir / "common" / "style.png").write_bytes(b"style")
        return project_dir

    def test_project_cover_prefers_start_node_poster(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_cover_project(root)
            with patch.object(ws, "PROJECTS_ROOT", root):
                cover = interactive_runtime._project_cover("cover_project")
                games = interactive_runtime._library_games()

        self.assertEqual("/project/cover_project/shots/opening.png", cover["cover_url"])
        self.assertEqual("start_node", cover["cover_source"])
        self.assertEqual(cover, {key: games[0][key] for key in cover})

    def test_project_cover_falls_back_to_common_asset(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_cover_project(root)
            assets_path = project_dir / "asset_manifest.json"
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            for node in assets["nodes"].values():
                node["poster"] = ""
            assets_path.write_text(json.dumps(assets), encoding="utf-8")
            with patch.object(ws, "PROJECTS_ROOT", root):
                cover = interactive_runtime._project_cover("cover_project")

        self.assertEqual("/project/cover_project/common/style.png", cover["cover_url"])
        self.assertEqual("common_asset", cover["cover_source"])

    def test_project_cover_rejects_invalid_or_missing_media(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_dir = self._write_cover_project(root)
            outside = root / "outside.png"
            outside.write_bytes(b"outside")
            story_path = project_dir / "story_graph.json"
            assets_path = project_dir / "asset_manifest.json"
            story = json.loads(story_path.read_text(encoding="utf-8"))
            story["start_node"] = "opening"
            story_path.write_text(json.dumps(story), encoding="utf-8")
            for image in project_dir.rglob("*.png"):
                image.unlink()

            invalid_values = ("../outside.png", str(outside), "shots/missing.png", "shots/not-image.txt")
            for value in invalid_values:
                assets = {
                    "nodes": {"opening": {"poster": value}},
                    "common_assets": {},
                }
                assets_path.write_text(json.dumps(assets), encoding="utf-8")
                with self.subTest(value=value), patch.object(ws, "PROJECTS_ROOT", root):
                    self.assertEqual(
                        {"cover_url": "", "cover_source": ""},
                        interactive_runtime._project_cover("cover_project"),
                    )

            assets_path.write_text("{broken", encoding="utf-8")
            with patch.object(ws, "PROJECTS_ROOT", root):
                self.assertEqual(
                    {"cover_url": "", "cover_source": ""},
                    interactive_runtime._project_cover("cover_project"),
                )

    def test_runtime_library_renders_visual_covers(self):
        html = interactive_runtime.render_runtime_html()

        self.assertIn('class="game-cover"', html)
        self.assertIn('class="game-cover-image"', html)
        self.assertIn('loading="lazy"', html)
        self.assertIn("image.onerror", html)
        self.assertIn("aspect-ratio", html)
        self.assertNotIn("radial-gradient(circle at ${30 +", html)

    def test_game_job_creates_project_shell_before_returning(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.object(
                interactive_runtime.threading.Thread,
                "start",
                lambda self: None,
            ):
                result = interactive_runtime._start_game_job(
                    "午夜电梯每层都通往不同结局",
                    "branching_cinema",
                    "progress_shell",
                )
                manifest = ws.read_manifest("progress_shell")

        self.assertEqual("progress_shell", result["project_id"])
        self.assertEqual("progress_shell", manifest["project_id"])
        self.assertEqual("午夜电梯每层都通往不同结局", manifest["brief"])
        self.assertEqual("queued", manifest["phases"]["game_story"]["status"])

    def test_project_dir_rejects_paths_outside_projects_root(self):
        with TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            projects_root = temp_root / "projects"
            projects_root.mkdir()
            (temp_root / "outside").mkdir()

            with patch.object(ws, "PROJECTS_ROOT", projects_root):
                with self.assertRaisesRegex(ValueError, "project_id"):
                    ws.project_dir("../outside")

    def test_branching_projects_open_production_canvas(self):
        branching = interactive_runtime.InteractiveRuntimeHandler._game_urls(
            "drama_demo",
            "branching_cinema",
        )
        card = interactive_runtime.InteractiveRuntimeHandler._game_urls(
            "card_demo",
            "card_battle",
        )

        self.assertEqual("/project/drama_demo/story_canvas.html", branching["canvas_url"])
        self.assertEqual("/project/drama_demo/game_canvas.html", branching["workflow_canvas_url"])
        self.assertEqual("/project/card_demo/game_canvas.html", card["canvas_url"])

    def test_runtime_html_contains_shell_mount_points(self):
        html = interactive_runtime.render_runtime_html()
        self.assertIn('id="story-title"', html)
        self.assertIn('id="choices"', html)
        self.assertIn('id="vars"', html)
        self.assertIn('id="template-panel"', html)
        self.assertIn('id="game-brief"', html)
        self.assertIn("/api/games", html)
        self.assertIn("/api/jobs/", html)
        self.assertIn("/api/library", html)
        self.assertIn("window.location.assign(data.canvas_url || data.job_url)", html)
        self.assertIn('<option value="branching_cinema" selected>', html)
        self.assertNotIn("window.location.assign(data.job_url)", html)
        self.assertIn('params.get("play") === "1"', html)
        self.assertIn('params.get("project")', html)
        self.assertIn('/api/projects/${encodeURIComponent(projectId)}/runtime', html)
        self.assertIn("localStorage", html)

    def test_runtime_html_switches_between_short_and_interactive_modes(self):
        html = interactive_runtime.render_runtime_html()

        self.assertEqual(2, html.count('class="app-mode-switch"'))
        self.assertEqual(2, html.count('href="http://127.0.0.1:8764/"'))
        self.assertEqual(2, html.count('href="http://127.0.0.1:8790/"'))
        self.assertEqual(2, html.count('aria-current="page">互动剧模式</a>'))
        self.assertIn('>短剧模式</a>', html)

    def test_project_runtime_package_does_not_mutate_global_runtime_state(self):
        from film import interactive_game_factory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root):
                interactive_game_factory.create_plain_game_project(
                    "雨夜车站的两难选择",
                    project_id="isolated_runtime",
                )
                before = dict(interactive_runtime._STATE)
                package = interactive_runtime._build_project_runtime_package(
                    "isolated_runtime"
                )

        self.assertEqual(before, interactive_runtime._STATE)
        self.assertEqual("vibefilming.interactive_runtime_package.v1", package["schema"])
        self.assertEqual("/project/isolated_runtime/", package["media_base_url"])

    def test_agent_drama_project_uses_runtime_template_for_playback(self):
        import os
        from film import interactive_game_factory

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(ws, "PROJECTS_ROOT", root), patch.dict(
                os.environ,
                {"VIBEFILMING_CODEX_MODE": "mock"},
            ):
                interactive_game_factory.create_agent_game_project(
                    "互动短剧：深夜站台",
                    project_id="agent_runtime",
                    template_id="branching_cinema",
                )
                package = interactive_runtime._build_project_runtime_package(
                    "agent_runtime"
                )

        self.assertEqual("branching_cinema_v1", package["template"]["template_id"])
        self.assertEqual("vibefilming.game_template.v1", package["template"]["schema"])

    def test_builtin_game_template_defines_runtime_contract(self):
        template = interactive_runtime.BRANCHING_CINEMA_TEMPLATE
        self.assertEqual("vibefilming.game_template.v1", template["schema"])
        self.assertEqual("branching_cinema_v1", template["template_id"])
        self.assertIn("variables", template)
        self.assertIn("choice_rules", template)
        self.assertIn("runtime_rules", template)
        self.assertIn("asset_contract", template)
        interactive_runtime._validate_game_template(template)

    def test_sample_story_graph_is_playable(self):
        graph = interactive_runtime.SAMPLE_STORY_GRAPH
        self.assertEqual("vibefilming.interactive_story.v1", graph["schema"])
        self.assertEqual("branching_cinema_v1", graph["template_id"])
        self.assertNotIn("variables", graph)
        self.assertIn(graph["start_node"], graph["nodes"])
        self.assertGreaterEqual(len(graph["nodes"]), 6)

        endings = [node for node in graph["nodes"].values() if node.get("ending")]
        self.assertGreaterEqual(len(endings), 3)

        for node_id, node in graph["nodes"].items():
            self.assertNotIn("video", node, node_id)
            self.assertIn("asset_requirements", node, node_id)
            for choice in node.get("choices", []):
                self.assertIn("text", choice, node_id)
                self.assertIn(choice["next"], graph["nodes"], node_id)

    def test_sample_asset_manifest_defines_consistency_bible(self):
        assets = interactive_runtime.SAMPLE_ASSET_MANIFEST
        self.assertEqual("vibefilming.asset_manifest.v1", assets["schema"])
        self.assertIn("consistency_bible", assets)
        self.assertIn("characters", assets["consistency_bible"])
        self.assertIn("locations", assets["consistency_bible"])
        issues = interactive_runtime._validate_asset_manifest(
            assets,
            interactive_runtime.SAMPLE_STORY_GRAPH,
            interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
        )
        self.assertEqual([], issues)

    def test_sample_story_has_conditioned_choice(self):
        graph = interactive_runtime.SAMPLE_STORY_GRAPH
        choices = [
            choice
            for node in graph["nodes"].values()
            for choice in node.get("choices", [])
            if choice.get("condition")
        ]
        self.assertTrue(choices)
        self.assertIn("gte", next(iter(choices[0]["condition"].values())))

    def test_runtime_package_combines_template_and_story(self):
        package = interactive_runtime._build_runtime_package()
        self.assertEqual("vibefilming.interactive_runtime_package.v1", package["schema"])
        self.assertEqual("branching_cinema_v1", package["template"]["template_id"])
        self.assertEqual("雨夜来电", package["story"]["title"])
        self.assertIn("assets", package)
        self.assertIn("playable_story", package)
        self.assertIn("asset_status", package["playable_story"]["nodes"]["cold_open"])

    def test_story_validation_rejects_undeclared_variable(self):
        graph = {
            "schema": "vibefilming.interactive_story.v1",
            "template_id": "branching_cinema_v1",
            "start_node": "start",
            "nodes": {
                "start": {
                    "title": "Start",
                    "subtitle": "Bad effect",
                    "choices": [{"text": "Go", "next": "end", "effects": {"unknown": 1}}],
                },
                "end": {"title": "End", "subtitle": "Done", "choices": []},
            },
        }
        issues = interactive_runtime._validate_story_graph(
            graph,
            interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
        )
        self.assertTrue(any("undeclared variable" in issue for issue in issues))

    def test_story_validation_rejects_more_than_two_choices(self):
        graph = {
            "schema": "vibefilming.interactive_story.v1",
            "template_id": "branching_cinema_v1",
            "start_node": "start",
            "nodes": {
                "start": {
                    "title": "Start",
                    "subtitle": "Too many branches",
                    "choices": [
                        {"text": "A", "next": "end"},
                        {"text": "B", "next": "end"},
                        {"text": "C", "next": "end"},
                    ],
                },
                "end": {"title": "End", "subtitle": "Done", "choices": []},
            },
        }
        issues = interactive_runtime._validate_story_graph(
            graph,
            interactive_runtime.BRANCHING_CINEMA_TEMPLATE,
        )
        self.assertIn("too many choices in start: 3 > 2", issues)


if __name__ == "__main__":
    unittest.main()
