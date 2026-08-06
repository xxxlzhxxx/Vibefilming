"""Execute one existing VibeFilming film tool for the Codex SDK bridge."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from agent_loop import BaseHandler, exhaust
from film import workspace as ws
from film.tools import build_film_schema, inject_film_tools


ROOT = Path(__file__).resolve().parent


def _sanitize_schema(value):
    if isinstance(value, dict):
        sanitized = {
            key: _sanitize_schema(item)
            for key, item in value.items()
            if not (key == "default" and item is None)
        }
        if sanitized.get("type") == "object":
            sanitized.setdefault("additionalProperties", False)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_schema(item) for item in value]
    return value


class BridgeHandler(BaseHandler):
    def __init__(self, project_id: str | None = None):
        self.parent = SimpleNamespace(
            task_dir=None,
            verbose=False,
            llmclient=SimpleNamespace(trace_path=None),
        )
        self.cwd = str(ROOT / "temp")
        self.code_stop_signal = []
        self._done_hooks = []
        self.current_turn = 1
        if project_id:
            self._film_active_project = project_id


def _list_tools() -> dict:
    return {
        "tools": [
            {
                "name": item["function"]["name"],
                "description": item["function"].get("description", ""),
                "inputSchema": _sanitize_schema(
                    item["function"].get(
                        "parameters", {"type": "object", "properties": {}}
                    )
                ),
            }
            for item in build_film_schema()
        ]
    }


def _execute(request: dict) -> dict:
    tool_name = str(request.get("tool", "")).strip()
    if not tool_name:
        raise ValueError("tool is required")
    arguments = request.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise TypeError("arguments must be an object")

    project_id = str(request.get("project_id") or "").strip() or None
    if project_id:
        ws.set_active_project(project_id)
    handler = BridgeHandler(project_id)
    inject_film_tools(handler)
    response = SimpleNamespace(content="", thinking="", tool_calls=[])

    # Keep stdout clean for the JSON protocol. Tool/SDK diagnostics remain visible on stderr.
    with contextlib.redirect_stdout(sys.stderr):
        outcome = exhaust(handler.dispatch(tool_name, arguments, response))
    data = outcome.data
    active_project = getattr(handler, "_film_active_project", None) or ws.get_active_project()
    return {
        "ok": not (isinstance(data, dict) and data.get("status") == "error"),
        "tool": tool_name,
        "data": data,
        "active_project_id": active_project,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    try:
        result = _list_tools() if args.list else _execute(json.load(sys.stdin))
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    json.dump(result, sys.stdout, ensure_ascii=False, default=str)
    sys.stdout.write("\n")
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
