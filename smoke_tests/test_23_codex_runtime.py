import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_runtime import CodexRuntime, CodexRuntimeSettings, configured_runtime
from film import usage_stats


ROOT = Path(__file__).resolve().parents[1]


class CodexRuntimeConfigTest(unittest.TestCase):
    def test_settings_reuse_ark_credentials_by_default(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "vibefilming.config.json").write_text(
                json.dumps(
                    {
                        "agent": {
                            "runtime": "codex",
                            "codex": {"reasoning_effort": "high"},
                        },
                        "ark": {
                            "api_key": "secret",
                            "api_base": "https://ark.example/api/v3",
                            "models": {"text": "ep-test"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            settings = CodexRuntimeSettings.from_project_config(root)
            self.assertEqual(settings.api_key, "secret")
            self.assertEqual(settings.base_url, "https://ark.example/api/v3")
            self.assertEqual(settings.model, "ep-test")
            self.assertEqual(settings.reasoning_effort, "high")
            self.assertEqual(configured_runtime(root), "codex")

    def test_environment_runtime_override_wins(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "vibefilming.config.json").write_text(
                '{"agent":{"runtime":"legacy"}}', encoding="utf-8"
            )
            with patch.dict(os.environ, {"VIBEFILMING_AGENT_RUNTIME": "codex"}):
                self.assertEqual(configured_runtime(root), "codex")


class CodexRuntimeEventTest(unittest.TestCase):
    def setUp(self):
        self.runtime = CodexRuntime(
            ROOT,
            CodexRuntimeSettings("key", "https://example.test/v1", "model"),
        )

    def tearDown(self):
        self.runtime.close()

    def test_agent_and_reasoning_events_render_for_studio(self):
        reasoning = self.runtime._render_event(
            {
                "type": "item.completed",
                "item": {"type": "reasoning", "text": "检查项目状态"},
            }
        )
        message = self.runtime._render_event(
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "完成"},
            }
        )
        self.assertEqual(reasoning, "<summary>检查项目状态</summary>\n")
        self.assertEqual(message, "完成\n")

    def test_turn_usage_is_visible(self):
        rendered = self.runtime._render_event(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 100,
                    "cached_input_tokens": 80,
                    "output_tokens": 20,
                },
            }
        )
        self.assertIn("input=100", rendered)
        self.assertIn("cached=80", rendered)
        self.assertIn("output=20", rendered)

    def test_film_tool_event_uses_domain_label(self):
        rendered = self.runtime._render_event(
            {
                "type": "item.completed",
                "item": {
                    "type": "film_tool_call",
                    "tool": "workflow_canvas",
                    "arguments": {},
                    "result": {},
                    "status": "completed",
                },
            }
        )
        self.assertIn("Tool: `workflow_canvas`", rendered)
        self.assertIn("[Codex film tool] completed", rendered)
        self.assertNotIn("MCP", rendered)

    def test_known_transport_fallback_is_rendered_as_warning(self):
        rendered = self.runtime._render_event(
            {
                "type": "item.completed",
                "item": {
                    "type": "error",
                    "message": "Falling back from WebSockets to HTTPS transport",
                },
            }
        )
        self.assertIn("[Codex warning]", rendered)
        self.assertNotIn("[Codex error]", rendered)


class CodexFilmToolExecutorTest(unittest.TestCase):
    def test_executor_exports_decorated_film_tools(self):
        result = subprocess.run(
            [str(ROOT / ".venv" / "bin" / "python"), "codex_film_tool_executor.py", "--list"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        tools = json.loads(result.stdout)["tools"]
        names = {tool["name"] for tool in tools}
        self.assertIn("project_create", names)
        self.assertIn("gen_image", names)
        self.assertIn("gen_video_t2v", names)
        self.assertIn("workflow_canvas", names)
        self.assertIn("model_usage_summary", names)


class ModelUsageStatsTest(unittest.TestCase):
    def test_extracts_chat_completion_usage(self):
        usage = usage_stats.extract_usage(
            {
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_tokens_details": {"cached_tokens": 70},
                }
            }
        )
        self.assertEqual(usage["input_tokens"], 100)
        self.assertEqual(usage["output_tokens"], 20)
        self.assertEqual(usage["cached_tokens"], 70)
        self.assertEqual(usage["total_tokens"], 120)

    def test_extracts_codex_cached_usage(self):
        usage = usage_stats.extract_usage(
            {
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cached_input_tokens": 60,
                }
            }
        )
        self.assertEqual(usage["input_tokens"], 100)
        self.assertEqual(usage["output_tokens"], 20)
        self.assertEqual(usage["cached_tokens"], 60)
        self.assertEqual(usage["total_tokens"], 120)

    def test_extracts_legacy_stream_usage(self):
        usage = usage_stats.extract_usage(
            {
                "raw_response": {
                    "sse_lines": [
                        'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2,"prompt_tokens_details":{"cached_tokens":4}}}',
                    ]
                }
            }
        )
        self.assertEqual(usage["input_tokens"], 10)
        self.assertEqual(usage["output_tokens"], 2)
        self.assertEqual(usage["cached_tokens"], 4)

    def test_estimates_token_cost_with_cache(self):
        cost = usage_stats.estimate_cost(
            {"model_kind": "doubao-seed-evolving"},
            {"input_tokens": 100, "cached_tokens": 70, "output_tokens": 20},
        )
        self.assertEqual(cost["billable_input_tokens"], 30)
        self.assertEqual(cost["billable_cached_tokens"], 70)
        self.assertEqual(cost["billable_output_tokens"], 20)
        self.assertAlmostEqual(cost["cost_cny"], 0.000864, places=6)

    def test_estimates_seedance_official_formula_cost(self):
        cost = usage_stats.estimate_cost(
            {
                "model_kind": "doubao-seedance-2-0-260128",
                "via_tool": "gen_video_t2v",
                "resolution": "1080p",
                "ratio": "16:9",
                "duration": 5,
            },
            {},
        )
        self.assertEqual(cost["estimated_video_tokens"], 243000)
        self.assertAlmostEqual(cost["cost_cny"], 12.393, places=3)

    def test_estimates_seedream_per_call_cost(self):
        cost = usage_stats.estimate_cost(
            {
                "model_kind": "doubao-seedream-5-0-260128",
                "via_tool": "gen_image",
            },
            {},
        )
        self.assertEqual(cost["priced_image_calls"], 1)
        self.assertEqual(cost["cost_cny"], 0.2)


if __name__ == "__main__":
    unittest.main()
