"""Python adapter that embeds the TypeScript Codex SDK in the existing Studio."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


@dataclass(frozen=True)
class CodexRuntimeSettings:
    api_key: str
    base_url: str
    model: str
    reasoning_effort: str = "medium"
    sandbox_mode: str = "workspace-write"

    @classmethod
    def from_project_config(cls, root: Path) -> "CodexRuntimeSettings":
        config_path = root / "vibefilming.config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        ark = config.get("ark") or {}
        codex = ((config.get("agent") or {}).get("codex") or {})
        api_key = (
            os.environ.get("CODEX_API_KEY")
            or codex.get("api_key")
            or ark.get("api_key")
        )
        model = (
            os.environ.get("VIBEFILMING_CODEX_MODEL")
            or codex.get("model")
            or (ark.get("models") or {}).get("text")
        )
        base_url = (
            os.environ.get("VIBEFILMING_CODEX_BASE_URL")
            or codex.get("base_url")
            or ark.get("api_base")
            or "https://api.openai.com/v1"
        )
        if not api_key:
            raise RuntimeError("Codex runtime 缺少 API key")
        if not model:
            raise RuntimeError("Codex runtime 缺少 model")
        return cls(
            api_key=str(api_key),
            base_url=str(base_url).rstrip("/"),
            model=str(model),
            reasoning_effort=str(codex.get("reasoning_effort") or "medium"),
            sandbox_mode=str(codex.get("sandbox_mode") or "workspace-write"),
        )


def configured_runtime(root: Path) -> str:
    override = os.environ.get("VIBEFILMING_AGENT_RUNTIME")
    if override:
        return override.strip().lower()
    try:
        config = json.loads((root / "vibefilming.config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "legacy"
    return str((config.get("agent") or {}).get("runtime") or "legacy").strip().lower()


class CodexRuntime:
    def __init__(self, root: Path, settings: CodexRuntimeSettings):
        self.root = root
        self.settings = settings
        self._process: subprocess.Popen[str] | None = None
        self._stderr_thread: threading.Thread | None = None
        self._active_project: str | None = None
        self._stderr_tail: list[str] = []
        self._pending_usage_events: list[dict] = []

    def _start(self, active_project: str | None) -> None:
        env = os.environ.copy()
        codex_home = self.root / "temp" / "codex_home"
        codex_home.mkdir(parents=True, exist_ok=True)
        # This runtime owns an isolated CODEX_HOME; stale project experiments must not
        # leak MCP servers, models, or approvals into the embedded SDK process.
        (codex_home / "config.toml").write_text("", encoding="utf-8")
        env.update(
            {
                "CODEX_HOME": str(codex_home),
                "VIBEFILMING_ROOT": str(self.root),
                "VIBEFILMING_PYTHON": os.environ.get(
                    "VIBEFILMING_PYTHON", str(self.root / ".venv" / "bin" / "python")
                ),
                "VIBEFILMING_CODEX_API_KEY": self.settings.api_key,
                "VIBEFILMING_CODEX_BASE_URL": self.settings.base_url,
                "VIBEFILMING_CODEX_MODEL": self.settings.model,
                "VIBEFILMING_CODEX_REASONING_EFFORT": self.settings.reasoning_effort,
                "VIBEFILMING_CODEX_SANDBOX_MODE": os.environ.get(
                    "VIBEFILMING_CODEX_SANDBOX_MODE", self.settings.sandbox_mode
                ),
                "VIBEFILMING_ACTIVE_PROJECT": active_project or "",
            }
        )
        self._process = subprocess.Popen(
            ["node", str(self.root / "codex_sdk_bridge.mjs")],
            cwd=self.root,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._active_project = active_project
        self._stderr_tail = []

        def drain_stderr() -> None:
            assert self._process and self._process.stderr
            for line in self._process.stderr:
                self._stderr_tail.append(line.rstrip())
                del self._stderr_tail[:-50]

        self._stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
        self._stderr_thread.start()

    def close(self) -> None:
        process = self._process
        self._process = None
        if not process:
            return
        if process.stdin:
            process.stdin.close()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()

    def abort(self) -> None:
        self.close()

    def _ensure_process(self, active_project: str | None) -> subprocess.Popen[str]:
        if self._process and self._process.poll() is None and active_project == self._active_project:
            return self._process
        self.close()
        self._start(active_project)
        assert self._process
        return self._process

    def _record_active_project(self, item: dict) -> None:
        result = item.get("result") or {}
        structured = (
            result.get("structured_content")
            or result.get("structuredContent")
            or {}
        )
        project_id = structured.get("active_project_id")
        if not project_id:
            return
        from film import workspace as ws

        ws.set_active_project(str(project_id))
        self._active_project = str(project_id)
        self._flush_pending_usage()

    def _log_codex_usage(self, usage: dict) -> None:
        if not usage:
            return
        record = {
            "via_tool": "__codex_runtime__",
            "model": self.settings.model,
            "api_mode": "codex_sdk",
            "usage": {
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cached_input_tokens": int(usage.get("cached_input_tokens") or 0),
                "cached_tokens": int(usage.get("cached_input_tokens") or 0),
                "total_tokens": int(
                    usage.get("total_tokens")
                    or ((usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0))
                ),
            },
        }
        from film import workspace as ws

        project_id = self._active_project or ws.get_active_project()
        if not project_id:
            self._pending_usage_events.append(record)
            return
        ws.log_model_call(
            project_id,
            self.settings.model,
            record,
            raw_response={"usage": usage},
        )

    def _flush_pending_usage(self) -> None:
        if not self._pending_usage_events or not self._active_project:
            return
        from film import workspace as ws

        for record in self._pending_usage_events:
            ws.log_model_call(
                self._active_project,
                self.settings.model,
                record,
                raw_response={"usage": record.get("usage") or {}},
            )
        self._pending_usage_events = []

    def _render_event(self, event: dict) -> str:
        event_type = event.get("type")
        if event_type != "item.completed":
            if event_type == "turn.completed":
                usage = event.get("usage") or {}
                self._log_codex_usage(usage)
                return (
                    "\n[Codex usage] "
                    f"input={usage.get('input_tokens', 0)}, "
                    f"cached={usage.get('cached_input_tokens', 0)}, "
                    f"output={usage.get('output_tokens', 0)}\n"
                )
            return ""

        item = event.get("item") or {}
        item_type = item.get("type")
        if item_type == "agent_message":
            return str(item.get("text") or "") + "\n"
        if item_type == "reasoning":
            text = str(item.get("text") or "").strip()
            return f"<summary>{text}</summary>\n" if text else ""
        if item_type == "film_tool_call":
            self._record_active_project(item)
            name = str(item.get("tool") or "unknown")
            args = json.dumps(item.get("arguments") or {}, ensure_ascii=False)
            status = item.get("status") or ""
            return f"🛠️ Tool: `{name}` 📥 args: {args}\n[Codex film tool] {status}\n"
        if item_type == "command_execution":
            command = str(item.get("command") or "")
            status = item.get("status") or ""
            return f"[Codex command] {status}: {command}\n"
        if item_type == "file_change":
            changes = ", ".join(
                f"{change.get('kind')}:{change.get('path')}"
                for change in item.get("changes") or []
            )
            return f"[Codex files] {changes}\n"
        if item_type == "error":
            message = str(item.get("message") or "")
            recoverable = (
                "Falling back from WebSockets to HTTPS transport" in message
                or "Defaulting to fallback metadata" in message
            )
            level = "warning" if recoverable else "error"
            return f"[Codex {level}] {message}\n"
        return ""

    def run(
        self,
        system_prompt: str,
        user_input: str,
        images: list[str] | None = None,
    ) -> Iterator[dict | str]:
        from film import workspace as ws

        active_project = ws.get_active_project()
        process = self._ensure_process(active_project)
        assert process.stdin and process.stdout
        request_id = uuid.uuid4().hex
        request = {
            "request_id": request_id,
            "system_prompt": system_prompt,
            "user_input": user_input,
            "images": images or [],
        }
        process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        process.stdin.flush()
        yield {"turn": 1}
        yield "\n\n**Codex SDK Running (Turn 1) ...**\n\n"

        while True:
            line = process.stdout.readline()
            if not line:
                details = "\n".join(self._stderr_tail[-10:])
                raise RuntimeError(
                    f"Codex SDK bridge exited unexpectedly ({process.poll()}): {details}"
                )
            payload = json.loads(line)
            if payload.get("request_id") != request_id:
                continue
            event = payload.get("event") or {}
            event_type = event.get("type")
            if event_type == "bridge.completed":
                return
            if event_type == "bridge.failed":
                raise RuntimeError(event.get("message") or "Codex SDK bridge failed")
            rendered = self._render_event(event)
            if rendered:
                yield rendered
