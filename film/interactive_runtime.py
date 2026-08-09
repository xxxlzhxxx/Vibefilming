"""Standalone interactive film-game runtime shell for VibeFilming."""

from __future__ import annotations

import argparse
import json
import mimetypes
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8788

_STATE: dict[str, Any] = {
    "server": None,
    "thread": None,
    "url": None,
    "graph_path": None,
    "template_path": None,
    "assets_path": None,
    "media_root": Path.cwd(),
}
_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_JOB_ROOT_NAME = ".interactive_game_jobs"
_JOB_STAGES = ("project", "template", "codex", "playtest", "canvas", "assets")


def _job_path(job_id: str) -> Path:
    from . import workspace as ws

    if (
        not job_id
        or not job_id.startswith("game_")
        or any(not (char.isalnum() or char in {"_", "-"}) for char in job_id)
    ):
        raise ValueError("无效任务 ID")
    root = ws.PROJECTS_ROOT / _JOB_ROOT_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{job_id}.json"


def _read_job(job_id: str) -> dict[str, Any]:
    path = _job_path(job_id)
    if not path.is_file():
        raise FileNotFoundError(f"任务不存在：{job_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _write_job(job: dict[str, Any]) -> None:
    job["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    path = _job_path(job["job_id"])
    temporary = path.with_name(f"{path.name}.tmp.{uuid.uuid4().hex}")
    try:
        temporary.write_text(
            json.dumps(job, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _fail_game_job(job_id: str, message: str) -> dict[str, Any]:
    with _JOB_LOCK:
        job = _read_job(job_id)
        if job.get("status") == "succeeded":
            job["status"] = "failed"
            job["error"] = message
            job.setdefault("events", []).append({
                "at": time.strftime("%H:%M:%S"),
                "stage": "canvas",
                "status": "failed",
                "message": message,
            })
            _write_job(job)
        return job


def _job_progress(job: dict[str, Any]) -> int:
    states = job.get("stages") or {}
    complete = sum(
        1 for stage in _JOB_STAGES
        if (states.get(stage) or {}).get("status") == "done"
    )
    return int((complete / len(_JOB_STAGES)) * 100)


def _ensure_game_project_shell(project_id: str, brief: str) -> Path:
    from . import workspace as ws

    project_dir = ws.project_path(project_id)
    project_dir.mkdir(parents=True, exist_ok=True)
    for subdir in ("logs", "game_framework", "assets", "game"):
        (project_dir / subdir).mkdir(parents=True, exist_ok=True)
    manifest_path = project_dir / "manifest.json"
    if not manifest_path.is_file():
        ws.write_manifest(project_id, {
            "project_id": project_id,
            "project_dir": str(project_dir),
            "brief": brief,
            "created_at": ws._now_str(),
            "phases": {"game_story": {"status": "queued"}},
            "budget": {
                "max_seedance_calls": 0,
                "seedance_used": 0,
                "max_vlm_calls": 0,
                "vlm_used": 0,
            },
            "entities": {},
        })
    return project_dir


def _start_game_job(brief: str, template_id: str | None, project_id: str | None) -> dict[str, Any]:
    from . import workspace as ws

    if not project_id:
        project_id = f"{ws._safe_id(brief)}_{uuid.uuid4().hex[:6]}"
    _ensure_game_project_shell(project_id, brief)
    job_id = f"game_{uuid.uuid4().hex}"
    job = {
        "schema": "vibefilming.interactive_game_job.v1",
        "job_id": job_id,
        "project_id": project_id,
        "brief": brief,
        "template_id": template_id or "",
        "status": "queued",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stages": {
            stage: {"status": "pending", "message": "等待开始"}
            for stage in _JOB_STAGES
        },
        "events": [],
    }
    with _JOB_LOCK:
        _write_job(job)

    def update(stage: str, message: str, status: str = "running") -> None:
        with _JOB_LOCK:
            current = _read_job(job_id)
            current["status"] = "running"
            current["stages"].setdefault(stage, {})["status"] = status
            current["stages"][stage]["message"] = message
            current["events"].append({
                "at": time.strftime("%H:%M:%S"),
                "stage": stage,
                "status": status,
                "message": message,
            })
            _write_job(current)

    def run() -> None:
        from . import interactive_game_factory

        try:
            update("project", "正在创建项目目录与任务契约")
            result = interactive_game_factory.create_agent_game_project(
                brief,
                project_id=project_id,
                template_id=template_id,
                progress_callback=update,
            )
            result = dict(result)
            if str(result.get("template_id") or "") in {"branching_cinema", "branching_cinema_v1"}:
                try:
                    from . import interactive_story_canvas

                    asset_job = interactive_story_canvas.start_asset_job(project_id, "auto_pipeline")
                    result["asset_job_id"] = asset_job["job_id"]
                    result["asset_generation"] = asset_job.get("status") or "queued"
                except Exception as exc:
                    result["asset_generation_error"] = str(exc)
            with _JOB_LOCK:
                current = _read_job(job_id)
                current["status"] = "succeeded"
                current["result"] = result
                current["progress"] = 100
                _write_job(current)
        except Exception as exc:
            with _JOB_LOCK:
                current = _read_job(job_id)
                current["status"] = "failed"
                current["error"] = str(exc)
                current["events"].append({
                    "at": time.strftime("%H:%M:%S"),
                    "stage": "playtest",
                    "status": "failed",
                    "message": str(exc),
                })
                _write_job(current)

    threading.Thread(target=run, name=f"interactive-game-{job_id}", daemon=True).start()
    encoded_job_id = quote(job_id, safe="")
    encoded_project_id = quote(project_id, safe="")
    return {
        "job_id": job_id,
        "project_id": project_id,
        "status": "queued",
        "job_url": f"/?job={encoded_job_id}",
        "canvas_url": (
            f"/project/{encoded_project_id}/story_canvas.html?job={encoded_job_id}"
        ),
    }


BRANCHING_CINEMA_TEMPLATE: dict[str, Any] = {
    "schema": "vibefilming.game_template.v1",
    "template_id": "branching_cinema_v1",
    "name": "分支影游",
    "version": "1.0.0",
    "description": "以视频节点为主体，选择、变量和条件驱动剧情跳转的轻量互动影游模板。",
    "authoring_contract": {
        "agent_steps": [
            "用户提示词 + 预置 game_template 先生成 story_graph。",
            "Codex 按 game_template 开发可填充素材的 Web game framework。",
            "素材生成链路按 story_graph 生成 asset_manifest。",
            "Web runtime 合并 story_graph 与 asset_manifest 后播放。",
        ],
        "content_scope": "story_graph 不定义新玩法，也不绑定最终素材文件；asset_manifest 才记录生成后的媒体路径。",
    },
    "variables": {
        "courage": {"label": "勇气", "initial": 0, "min": -3, "max": 3},
        "trust": {"label": "信任", "initial": 0, "min": -3, "max": 3},
        "clue": {"label": "线索", "initial": 0, "min": 0, "max": 4},
    },
    "node_slots": {
        "required": ["title", "subtitle"],
        "optional": ["duration", "mood", "ending", "ending_label", "asset_requirements"],
        "media_slot": "video",
    },
    "asset_contract": {
        "manifest_schema": "vibefilming.asset_manifest.v1",
        "node_media_slots": ["video", "poster", "keyframes"],
        "consistency_bible_required": True,
        "required_consistency_axes": ["characters", "locations", "visual_style"],
    },
    "choice_rules": {
        "min_choices": 0,
        "max_choices": 2,
        "condition_ops": ["gte", "lte", "eq"],
        "effects_must_use_declared_variables": True,
    },
    "runtime_rules": {
        "save_mode": "local",
        "allow_story_map_jump": True,
        "show_effect_preview": True,
        "show_locked_choice": True,
        "autoplay_video": True,
    },
    "ui": {
        "tone": "midnight_cinema",
        "primary_panel": "video_stage",
        "side_panels": ["template", "state", "visited", "story_map"],
    },
}


GAME_TEMPLATES: dict[str, dict[str, Any]] = {
    BRANCHING_CINEMA_TEMPLATE["template_id"]: BRANCHING_CINEMA_TEMPLATE,
}


SAMPLE_STORY_GRAPH: dict[str, Any] = {
    "schema": "vibefilming.interactive_story.v1",
    "template_id": "branching_cinema_v1",
    "title": "雨夜来电",
    "logline": "一个导演在午夜接到陌生来电，每个选择都会改变真相浮出水面的方式。",
    "start_node": "cold_open",
    "nodes": {
        "cold_open": {
            "title": "午夜剪辑室",
            "subtitle": "电话响起，监视器里出现一帧从未拍过的画面。",
            "duration": 9,
            "mood": "低频雨声 / 冷白屏幕 / 近景呼吸",
            "asset_requirements": {
                "scene": "雨夜剪辑室，冷白监视器光照亮主角侧脸。",
                "continuity_refs": ["director", "editing_room", "midnight_rain"],
            },
            "choices": [
                {
                    "id": "answer",
                    "text": "接起电话",
                    "next": "phone_call",
                    "effects": {"trust": 1},
                },
                {
                    "id": "inspect",
                    "text": "先检查画面",
                    "next": "hidden_frame",
                    "effects": {"clue": 1},
                },
            ],
        },
        "phone_call": {
            "title": "陌生人的提示",
            "subtitle": "对方只说了一句：不要相信第二条时间线。",
            "duration": 8,
            "mood": "压低人声 / 黑场闪白 / 手持镜头",
            "asset_requirements": {
                "scene": "主角接起电话，画面保持剪辑室空间和冷白屏幕光。",
                "continuity_refs": ["director", "editing_room", "phone"],
            },
            "choices": [
                {
                    "id": "follow_voice",
                    "text": "按提示删除素材",
                    "next": "deleted_reel",
                    "effects": {"trust": 1, "courage": -1},
                },
                {
                    "id": "challenge_voice",
                    "text": "追问对方身份",
                    "next": "corridor",
                    "effects": {"courage": 1},
                },
            ],
        },
        "hidden_frame": {
            "title": "不存在的关键帧",
            "subtitle": "画面角落有一串门牌号，正是楼下废弃摄影棚。",
            "duration": 10,
            "mood": "逐帧推进 / 鼠标停顿 / 暗部细节浮现",
            "asset_requirements": {
                "scene": "监视器逐帧推进，画面角落露出废弃摄影棚门牌号。",
                "continuity_refs": ["editing_room", "hidden_frame"],
            },
            "choices": [
                {
                    "id": "go_downstairs",
                    "text": "去摄影棚",
                    "next": "corridor",
                    "effects": {"courage": 1},
                },
                {
                    "id": "backup",
                    "text": "先备份所有素材",
                    "next": "archive",
                    "effects": {"clue": 1},
                },
            ],
        },
        "corridor": {
            "title": "通往摄影棚的走廊",
            "subtitle": "声控灯一盏盏亮起，尽头有人喊出了你的名字。",
            "duration": 11,
            "mood": "长焦压缩 / 灯管嗡鸣 / 远处人影",
            "asset_requirements": {
                "scene": "楼下走廊声控灯逐个亮起，远处人影与主角保持同一服装设定。",
                "continuity_refs": ["director", "corridor", "shadow_figure"],
            },
            "choices": [
                {
                    "id": "confront",
                    "text": "走向人影",
                    "next": "truth",
                    "effects": {"courage": 1},
                    "condition": {"courage": {"gte": 1}},
                },
                {
                    "id": "retreat",
                    "text": "退回剪辑室",
                    "next": "archive",
                    "effects": {"trust": -1},
                },
            ],
        },
        "archive": {
            "title": "备份里的第二结局",
            "subtitle": "备份完成时，系统自动生成了一版你没剪过的结局。",
            "duration": 8,
            "mood": "硬盘灯闪烁 / 时间码倒走 / 静默",
            "asset_requirements": {
                "scene": "剪辑软件显示两版结局并排对比，硬盘灯闪烁。",
                "continuity_refs": ["editing_room", "timeline_ui"],
            },
            "choices": [
                {
                    "id": "compare",
                    "text": "对比两版结局",
                    "next": "truth",
                    "effects": {"clue": 1},
                    "condition": {"clue": {"gte": 2}},
                },
                {
                    "id": "publish",
                    "text": "直接发布成片",
                    "next": "bad_end",
                    "effects": {"trust": -1},
                },
            ],
        },
        "deleted_reel": {
            "title": "被删除的胶片",
            "subtitle": "素材消失后，陌生人发来一句：现在你安全了。",
            "duration": 7,
            "mood": "空时间线 / 电话挂断 / 雨声突然停止",
            "asset_requirements": {
                "scene": "剪辑时间线变空，电话挂断，雨声停止。",
                "continuity_refs": ["editing_room", "phone", "empty_timeline"],
            },
            "choices": [
                {
                    "id": "restore",
                    "text": "恢复回收站",
                    "next": "archive",
                    "effects": {"clue": 1},
                },
                {
                    "id": "believe",
                    "text": "相信对方",
                    "next": "soft_end",
                    "effects": {"trust": 1},
                },
            ],
        },
        "truth": {
            "title": "真相版本",
            "subtitle": "你发现所有分支都是未来的自己留下的测试片段。",
            "duration": 12,
            "mood": "多屏同显 / 分支回放 / 主旋律进入",
            "asset_requirements": {
                "scene": "多屏同时回放所有分支，主角意识到未来的自己留下线索。",
                "continuity_refs": ["director", "multi_screen", "timeline_ui"],
            },
            "ending": "true",
            "ending_label": "真结局",
            "choices": [],
        },
        "soft_end": {
            "title": "安全版本",
            "subtitle": "影片顺利发布，但你永远不知道那一帧为什么出现。",
            "duration": 7,
            "mood": "暖色晨光 / 空镜 / 未接来电",
            "asset_requirements": {
                "scene": "清晨暖光照进剪辑室，桌面留下未接来电。",
                "continuity_refs": ["editing_room", "phone", "morning_light"],
            },
            "ending": "soft",
            "ending_label": "普通结局",
            "choices": [],
        },
        "bad_end": {
            "title": "错误版本",
            "subtitle": "成片上线后，所有观众都收到了同一通午夜来电。",
            "duration": 7,
            "mood": "弹幕停滞 / 手机震动 / 硬切黑场",
            "asset_requirements": {
                "scene": "影片上线界面中弹幕停滞，观众手机同时震动。",
                "continuity_refs": ["published_video", "phone"],
            },
            "ending": "bad",
            "ending_label": "坏结局",
            "choices": [],
        },
    },
}


SAMPLE_ASSET_MANIFEST: dict[str, Any] = {
    "schema": "vibefilming.asset_manifest.v1",
    "story_title": "雨夜来电",
    "status": "placeholder",
    "consistency_bible": {
        "visual_style": "雨夜悬疑短片，低饱和黑金色调，冷白监视器光与暖色结局形成对比。",
        "characters": {
            "director": "30岁左右剪辑师，深色外套，疲惫但专注，所有节点保持同一服装和发型。",
            "shadow_figure": "走廊尽头的模糊人影，只给剪影，不提前暴露身份。",
        },
        "locations": {
            "editing_room": "小型剪辑室，双显示器、外接硬盘、窗外雨夜。",
            "corridor": "楼下废弃摄影棚走廊，老式声控灯，墙面有潮湿痕迹。",
        },
    },
    "nodes": {
        "cold_open": {"status": "missing", "video": ""},
        "phone_call": {"status": "missing", "video": ""},
        "hidden_frame": {"status": "missing", "video": ""},
        "corridor": {"status": "missing", "video": ""},
        "archive": {"status": "missing", "video": ""},
        "deleted_reel": {"status": "missing", "video": ""},
        "truth": {"status": "missing", "video": ""},
        "soft_end": {"status": "missing", "video": ""},
        "bad_end": {"status": "missing", "video": ""},
    },
}


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def _load_json_file(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        value = json.load(f)
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return value


def _load_story_graph() -> dict[str, Any]:
    graph_path = _STATE.get("graph_path")
    if not graph_path:
        return SAMPLE_STORY_GRAPH
    graph = _load_json_file(graph_path)
    if not isinstance(graph, dict) or "nodes" not in graph or "start_node" not in graph:
        raise ValueError("story graph must include nodes and start_node")
    return graph


def _load_asset_manifest() -> dict[str, Any]:
    assets_path = _STATE.get("assets_path")
    if not assets_path:
        return SAMPLE_ASSET_MANIFEST
    manifest = _load_json_file(assets_path)
    if not isinstance(manifest, dict) or "nodes" not in manifest:
        raise ValueError("asset manifest must include nodes")
    return manifest


def _load_game_template(story_graph: dict[str, Any] | None = None) -> dict[str, Any]:
    template_path = _STATE.get("template_path")
    if template_path:
        template = _load_json_file(template_path)
    elif story_graph and isinstance(story_graph.get("game_template"), dict):
        template = story_graph["game_template"]
    else:
        template_id = str((story_graph or {}).get("template_id") or "branching_cinema_v1")
        template = GAME_TEMPLATES.get(template_id)
        if not template:
            raise ValueError(f"unknown game template: {template_id}")
    _validate_game_template(template)
    return template


def _validate_game_template(template: dict[str, Any]) -> None:
    if template.get("schema") != "vibefilming.game_template.v1":
        raise ValueError("game template schema must be vibefilming.game_template.v1")
    if not template.get("template_id"):
        raise ValueError("game template must include template_id")
    variables = template.get("variables")
    if not isinstance(variables, dict):
        raise ValueError("game template variables must be an object")
    rules = template.get("choice_rules")
    if not isinstance(rules, dict):
        raise ValueError("game template choice_rules must be an object")
    for var_name, spec in variables.items():
        if not isinstance(spec, dict):
            raise ValueError(f"variable spec must be an object: {var_name}")
        if "initial" not in spec:
            raise ValueError(f"variable missing initial value: {var_name}")


def _validate_story_graph(graph: dict[str, Any], template: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    nodes = graph.get("nodes")
    if not isinstance(nodes, dict):
        return ["story graph nodes must be an object"]
    start_node = graph.get("start_node")
    if start_node not in nodes:
        issues.append(f"start_node not found: {start_node}")

    variable_names = set((template.get("variables") or {}).keys())
    choice_rules = template.get("choice_rules") or {}
    max_choices = int(choice_rules.get("max_choices", 99))
    allowed_ops = set(choice_rules.get("condition_ops") or [])

    for node_id, node in nodes.items():
        if not isinstance(node, dict):
            issues.append(f"node must be an object: {node_id}")
            continue
        for required in (template.get("node_slots") or {}).get("required", []):
            if not node.get(required):
                issues.append(f"node missing required slot {required}: {node_id}")
        choices = node.get("choices", [])
        if not isinstance(choices, list):
            issues.append(f"choices must be a list: {node_id}")
            continue
        if len(choices) > max_choices:
            issues.append(f"too many choices in {node_id}: {len(choices)} > {max_choices}")
        for index, choice in enumerate(choices):
            if not isinstance(choice, dict):
                issues.append(f"choice must be an object: {node_id}[{index}]")
                continue
            if choice.get("next") not in nodes:
                issues.append(f"choice next node not found: {node_id}[{index}] -> {choice.get('next')}")
            for var_name in (choice.get("effects") or {}).keys():
                if choice_rules.get("effects_must_use_declared_variables") and var_name not in variable_names:
                    issues.append(f"choice effect uses undeclared variable: {node_id}[{index}].{var_name}")
            for var_name, rule in (choice.get("condition") or {}).items():
                if var_name not in variable_names:
                    issues.append(f"choice condition uses undeclared variable: {node_id}[{index}].{var_name}")
                if not isinstance(rule, dict):
                    issues.append(f"choice condition rule must be object: {node_id}[{index}].{var_name}")
                    continue
                for op in rule.keys():
                    if allowed_ops and op not in allowed_ops:
                        issues.append(f"unsupported condition op: {node_id}[{index}].{var_name}.{op}")
    return issues


def _validate_asset_manifest(assets: dict[str, Any], graph: dict[str, Any], template: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    asset_contract = template.get("asset_contract") or {}
    expected_schema = asset_contract.get("manifest_schema", "vibefilming.asset_manifest.v1")
    if assets.get("schema") != expected_schema:
        issues.append(f"asset manifest schema must be {expected_schema}")
    if asset_contract.get("consistency_bible_required") and not isinstance(assets.get("consistency_bible"), dict):
        issues.append("asset manifest must include consistency_bible")
    bible = assets.get("consistency_bible") or {}
    for axis in asset_contract.get("required_consistency_axes", []):
        if axis not in bible:
            issues.append(f"consistency_bible missing axis: {axis}")
    nodes = assets.get("nodes")
    if not isinstance(nodes, dict):
        return issues + ["asset manifest nodes must be an object"]
    story_nodes = set((graph.get("nodes") or {}).keys())
    for node_id in nodes.keys():
        if node_id not in story_nodes:
            issues.append(f"asset manifest references unknown node: {node_id}")
    return issues


def _build_playable_story(graph: dict[str, Any], assets: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    media_slot = (template.get("node_slots") or {}).get("media_slot", "video")
    playable = json.loads(json.dumps(graph, ensure_ascii=False))
    for node_id, node in (playable.get("nodes") or {}).items():
        node_assets = (assets.get("nodes") or {}).get(node_id) or {}
        media = node_assets.get(media_slot)
        if media and not node.get(media_slot):
            node[media_slot] = media
        node["asset_status"] = node_assets.get("status", "missing")
        if node_assets.get("poster"):
            node["poster"] = node_assets["poster"]
        if node_assets.get("keyframes"):
            node["keyframes"] = node_assets["keyframes"]
    return playable


def _build_runtime_package() -> dict[str, Any]:
    story = _load_story_graph()
    template = _load_game_template(story)
    assets = _load_asset_manifest()
    return _build_runtime_package_values(story, assets, template)


def _build_runtime_package_values(
    story: dict[str, Any],
    assets: dict[str, Any],
    template: dict[str, Any],
) -> dict[str, Any]:
    issues = [
        *_validate_story_graph(story, template),
        *_validate_asset_manifest(assets, story, template),
    ]
    if issues:
        raise ValueError("; ".join(issues))
    return {
        "schema": "vibefilming.interactive_runtime_package.v1",
        "template": template,
        "story": story,
        "assets": assets,
        "playable_story": _build_playable_story(story, assets, template),
    }


def _project_runtime_file(project_dir: Path, value: Any, fallback: str) -> Path:
    candidate = Path(str(value or fallback))
    if not candidate.is_absolute():
        candidate = project_dir / candidate
    resolved = candidate.resolve()
    root = project_dir.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"project runtime file is outside project: {fallback}")
    if not resolved.is_file():
        raise FileNotFoundError(f"project runtime file not found: {resolved}")
    return resolved


def _build_project_runtime_package(project_id: str) -> dict[str, Any]:
    from . import workspace as ws

    project_dir = ws.project_dir(project_id).resolve()
    manifest = ws.read_manifest(project_id)
    game = manifest.get("interactive_game")
    if not isinstance(game, dict):
        raise ValueError("项目不是互动游戏项目")
    story = _load_json_file(
        _project_runtime_file(project_dir, game.get("story_graph_path"), "story_graph.json")
    )
    assets = _load_json_file(
        _project_runtime_file(project_dir, game.get("asset_manifest_path"), "asset_manifest.json")
    )
    runtime_template = GAME_TEMPLATES.get(str(story.get("template_id") or ""))
    template = runtime_template or _load_json_file(
        _project_runtime_file(
            project_dir,
            game.get("template_path"),
            "game_template.json",
        )
    )
    _validate_game_template(template)
    package = _build_runtime_package_values(story, assets, template)
    package["project_id"] = project_id
    package["media_base_url"] = f"/project/{quote(project_id, safe='')}/"
    return package


_COVER_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def _project_cover(project_id: str) -> dict[str, str]:
    from . import workspace as ws

    empty = {"cover_url": "", "cover_source": ""}
    try:
        project_dir = ws.project_dir(project_id).resolve()
    except (FileNotFoundError, ValueError):
        return empty

    def read_object(name: str) -> dict[str, Any]:
        try:
            value = json.loads((project_dir / name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    story = read_object("story_graph.json")
    assets = read_object("asset_manifest.json")
    node_assets = assets.get("nodes") if isinstance(assets.get("nodes"), dict) else {}
    common_assets = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
    candidates: list[tuple[Any, str]] = []
    seen_nodes: set[str] = set()
    start_node = str(story.get("start_node") or "")
    if start_node and isinstance(node_assets.get(start_node), dict):
        candidates.append((node_assets[start_node].get("poster"), "start_node"))
        seen_nodes.add(start_node)
    story_nodes = story.get("nodes") if isinstance(story.get("nodes"), dict) else {}
    for node_id in [*story_nodes, *node_assets]:
        if node_id in seen_nodes:
            continue
        seen_nodes.add(node_id)
        item = node_assets.get(node_id)
        if isinstance(item, dict):
            candidates.append((item.get("poster"), "story_node"))
    for item in common_assets.values():
        if isinstance(item, dict):
            candidates.append((item.get("image"), "common_asset"))

    checked: set[Path] = set()

    def resolve_candidate(value: Any) -> Path | None:
        if not value:
            return None
        raw_path = Path(str(value))
        target = raw_path.resolve() if raw_path.is_absolute() else (project_dir / raw_path).resolve()
        if target in checked:
            return None
        checked.add(target)
        if project_dir != target and project_dir not in target.parents:
            return None
        if target.suffix.lower() not in _COVER_IMAGE_SUFFIXES or not target.is_file():
            return None
        return target

    for value, source in candidates:
        target = resolve_candidate(value)
        if target is None:
            continue
        relative = target.relative_to(project_dir).as_posix()
        return {
            "cover_url": f"/project/{quote(project_id, safe='')}/{quote(relative, safe='/')}",
            "cover_source": source,
        }

    try:
        project_images = sorted(
            path for path in project_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in _COVER_IMAGE_SUFFIXES
        )
    except OSError:
        return empty
    for path in project_images:
        target = resolve_candidate(path)
        if target is None:
            continue
        relative = target.relative_to(project_dir).as_posix()
        return {
            "cover_url": f"/project/{quote(project_id, safe='')}/{quote(relative, safe='/')}",
            "cover_source": "project_asset",
        }
    return empty


def _library_games() -> list[dict[str, Any]]:
    from . import workspace as ws

    games: list[dict[str, Any]] = []
    for item in ws.list_projects(limit=50):
        try:
            manifest = ws.read_manifest(item["project_id"])
        except Exception:
            continue
        game = manifest.get("interactive_game")
        if not isinstance(game, dict):
            continue
        games.append({
            "project_id": item["project_id"],
            "brief": item.get("brief", ""),
            "updated_at": item.get("updated_at", ""),
            "story_graph_path": game.get("story_graph_path", ""),
            "template_path": game.get("template_path", ""),
            "asset_manifest_path": game.get("asset_manifest_path", ""),
            "template_id": game.get("template_id", ""),
            "framework_entry": game.get("framework_entry", ""),
            "canvas_path": game.get("canvas_path", ""),
            "asset_generation": game.get("asset_generation", ""),
            **_project_cover(item["project_id"]),
            **InteractiveRuntimeHandler._game_urls(
                item["project_id"],
                str(game.get("template_id") or ""),
            ),
        })
    return games


def _guess_media_type(path: Path) -> str:
    content_type, _ = mimetypes.guess_type(str(path))
    return content_type or "application/octet-stream"


def render_runtime_html() -> str:
    return RUNTIME_HTML


class InteractiveRuntimeHandler(BaseHTTPRequestHandler):
    def _send_json(self, value: Any, status: int = 200):
        body = _json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("request body must be a JSON object")
        return value

    def _send_html(self, html: str):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel_path: str):
        media_root = Path(_STATE["media_root"]).resolve()
        target = (media_root / rel_path).resolve()
        if media_root != target and media_root not in target.parents:
            self._send_json({"error": "media path is outside media root"}, 403)
            return
        if not target.exists() or not target.is_file():
            self._send_json({"error": f"media not found: {rel_path}"}, 404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _guess_media_type(target))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_project_file(self, project_id: str, rel_path: str):
        from . import workspace as ws

        try:
            project_root = ws.project_dir(project_id).resolve()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, 400)
            return
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, 404)
            return
        target = (project_root / rel_path).resolve()
        if project_root != target and project_root not in target.parents:
            self._send_json({"error": "project path is outside project root"}, 403)
            return
        if not target.exists() or not target.is_file():
            self._send_json({"error": f"project file not found: {rel_path}"}, 404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _guess_media_type(target))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _game_urls(project_id: str, template_id: str = "") -> dict[str, str]:
        encoded = quote(project_id, safe="")
        is_drama = template_id in {"branching_cinema", "branching_cinema_v1"}
        workflow_canvas_url = f"/project/{encoded}/game_canvas.html"
        return {
            "canvas_url": f"/project/{encoded}/story_canvas.html" if is_drama else workflow_canvas_url,
            "workflow_canvas_url": workflow_canvas_url,
            "framework_url": f"/project/{encoded}/game_framework/index.html",
        }

    def do_GET(self):
        parsed = urlsplit(self.path)
        route = parsed.path
        if route in ("", "/"):
            self._send_html(render_runtime_html())
            return
        if route == "/api/story":
            try:
                self._send_json(_load_story_graph())
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route == "/api/assets":
            try:
                self._send_json(_load_asset_manifest())
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route == "/api/templates":
            self._send_json({
                "templates": [
                    {
                        "template_id": template["template_id"],
                        "name": template.get("name", template["template_id"]),
                        "version": template.get("version", ""),
                        "description": template.get("description", ""),
                    }
                    for template in GAME_TEMPLATES.values()
                ]
            })
            return
        if route == "/api/template":
            try:
                story = _load_story_graph()
                self._send_json(_load_game_template(story))
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route == "/api/runtime":
            try:
                self._send_json(_build_runtime_package())
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route == "/api/library":
            try:
                self._send_json({"games": _library_games()})
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route.startswith("/api/jobs/"):
            try:
                job_id = route.removeprefix("/api/jobs/")
                if not job_id or "/" in job_id:
                    self._send_json({"error": "无效任务 ID"}, 400)
                    return
                job = _read_job(job_id)
                job["progress"] = job.get("progress", _job_progress(job))
                if job.get("result"):
                    result_template = str(
                        job["result"].get("template_id")
                        or job.get("template_id")
                        or ""
                    )
                    job["result"] = {
                        **job["result"],
                        **self._game_urls(job["project_id"], result_template),
                    }
                self._send_json(job)
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, 404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        if route.startswith("/api/projects/"):
            parts = route[len("/api/projects/"):].split("/")
            try:
                project_id = unquote(parts[0]) if parts else ""
                if len(parts) == 2 and parts[1] == "story-canvas":
                    from . import interactive_story_canvas
                    from . import workspace as ws

                    self._send_json(
                        interactive_story_canvas.build_canvas_payload(
                            ws.project_dir(project_id),
                            project_id=project_id,
                        )
                    )
                    return
                if len(parts) == 2 and parts[1] == "runtime":
                    self._send_json(_build_project_runtime_package(project_id))
                    return
                if len(parts) == 3 and parts[1] == "asset-jobs":
                    from . import interactive_story_canvas

                    self._send_json(interactive_story_canvas.read_asset_job(project_id, unquote(parts[2])))
                    return
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, 404)
                return
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
                return
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
                return
        if route.startswith("/project/"):
            parts = route[len("/project/"):].split("/", 1)
            if len(parts) != 2:
                self._send_json({"error": "project file route must include project id and path"}, 404)
                return
            if unquote(parts[1]) == "story_canvas.html":
                try:
                    from . import interactive_story_canvas

                    project_id = unquote(parts[0])
                    job_id = (parse_qs(parsed.query).get("job") or [""])[0]
                    if job_id:
                        job = _read_job(job_id)
                        if job.get("project_id") != project_id:
                            self._send_json({"error": "任务与项目不匹配"}, 400)
                            return
                        if job.get("status") == "succeeded" and not interactive_story_canvas.story_canvas_ready(project_id):
                            job = _fail_game_job(
                                job_id,
                                "任务已结束，但剧情画布文件不完整。请返回首页重新生成。",
                            )
                        self._send_html(
                            interactive_story_canvas.render_story_canvas_loading(
                                project_id,
                                job_id,
                                job,
                            )
                        )
                        return
                    self._send_html(interactive_story_canvas.render_story_canvas(project_id))
                except FileNotFoundError as exc:
                    self._send_json({"error": str(exc)}, 404)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, 400)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 500)
                return
            self._send_project_file(unquote(parts[0]), unquote(parts[1]))
            return
        if route.startswith("/media/"):
            self._send_file(unquote(route[len("/media/"):]))
            return
        self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        route = urlsplit(self.path).path
        if route.startswith("/api/projects/"):
            parts = route[len("/api/projects/"):].split("/")
            if len(parts) == 2 and parts[1] == "asset-jobs":
                try:
                    from . import interactive_story_canvas

                    payload = self._read_json()
                    job = interactive_story_canvas.start_asset_job(
                        unquote(parts[0]),
                        action=str(payload.get("action") or ""),
                        node_id=str(payload.get("node_id") or "").strip() or None,
                        common_asset_id=str(payload.get("common_asset_id") or "").strip() or None,
                    )
                    self._send_json(job, 202)
                except FileNotFoundError as exc:
                    self._send_json({"error": str(exc)}, 404)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, 400)
                except RuntimeError as exc:
                    self._send_json({"error": str(exc)}, 409)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 500)
                return
        if route == "/api/games":
            try:
                payload = self._read_json()
                brief = str(payload.get("brief", "")).strip()
                if not brief:
                    self._send_json({"error": "brief 不能为空"}, 400)
                    return
                job = _start_game_job(
                    brief,
                    project_id=str(payload.get("project_id") or "").strip() or None,
                    template_id=str(payload.get("template_id") or "").strip() or None,
                )
                self._send_json(job, 202)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return

        if route == "/api/games/open":
            try:
                payload = self._read_json()
                project_id = str(payload.get("project_id", "")).strip()
                if not project_id:
                    self._send_json({"error": "project_id 不能为空"}, 400)
                    return
                from . import workspace as ws

                manifest = ws.read_manifest(project_id)
                game = manifest.get("interactive_game")
                if not isinstance(game, dict):
                    self._send_json({"error": "项目不是互动游戏项目"}, 400)
                    return
                runtime = _build_project_runtime_package(project_id)
                self._send_json({
                    "project_id": project_id,
                    "game": {
                        **game,
                        **self._game_urls(project_id, str(game.get("template_id") or "")),
                    },
                    "runtime": runtime,
                })
            except FileNotFoundError as exc:
                self._send_json({"error": str(exc)}, 404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return
        self._send_json({"error": "Not found"}, 404)

    def do_PATCH(self):
        route = urlsplit(self.path).path
        if route.startswith("/api/projects/"):
            parts = route[len("/api/projects/"):].split("/")
            if len(parts) == 4 and parts[1:3] == ["story-canvas", "nodes"]:
                try:
                    from . import interactive_story_canvas
                    from . import workspace as ws

                    payload = self._read_json()
                    allowed = {"image_prompt", "video_prompt", "reference_assets"}
                    unknown = sorted(set(payload) - allowed)
                    if unknown:
                        raise ValueError("unknown fields: " + ", ".join(unknown))
                    missing = sorted(allowed - set(payload))
                    if missing:
                        raise ValueError("missing fields: " + ", ".join(missing))
                    project_id = unquote(parts[0])
                    node_id = unquote(parts[3])
                    interactive_story_canvas.update_node_configuration(
                        ws.project_dir(project_id),
                        node_id,
                        image_prompt=payload["image_prompt"],
                        video_prompt=payload["video_prompt"],
                        reference_assets=payload["reference_assets"],
                    )
                    refreshed = interactive_story_canvas.build_canvas_payload(
                        ws.project_dir(project_id),
                        project_id=project_id,
                    )
                    node = next(item for item in refreshed["nodes"] if item["id"] == node_id)
                    self._send_json(node)
                except FileNotFoundError as exc:
                    self._send_json({"error": str(exc)}, 404)
                except (ValueError, KeyError, StopIteration) as exc:
                    self._send_json({"error": str(exc)}, 400)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 500)
                return
        self._send_json({"error": "Not found"}, 404)

    def log_message(self, *args, **kwargs):
        pass


def start_interactive_runtime_server(
    graph_path: str | None = None,
    template_path: str | None = None,
    assets_path: str | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> dict[str, Any] | None:
    """Start one daemon server for the interactive runtime shell."""
    with _LOCK:
        if graph_path:
            graph_file = Path(graph_path).expanduser().resolve()
            _STATE["graph_path"] = graph_file
            _STATE["media_root"] = graph_file.parent
        else:
            _STATE["graph_path"] = None
            _STATE["media_root"] = Path.cwd()
        _STATE["template_path"] = Path(template_path).expanduser().resolve() if template_path else None
        if assets_path:
            assets_file = Path(assets_path).expanduser().resolve()
            _STATE["assets_path"] = assets_file
            _STATE["media_root"] = assets_file.parent
        else:
            _STATE["assets_path"] = None

        if _STATE.get("server") is not None:
            return {"url": _STATE["url"], "port": _STATE["server"].server_port}

        server = None
        for candidate in range(port, port + 20):
            try:
                server = ThreadingHTTPServer((host, candidate), InteractiveRuntimeHandler)
                break
            except OSError:
                continue
        if server is None:
            return None

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        actual_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
        url = f"http://{actual_host}:{server.server_port}/"
        _STATE.update({"server": server, "thread": thread, "url": url})
        return {"url": url, "port": server.server_port}


RUNTIME_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>VibeFilming Interactive Runtime</title>
  <style>
    :root {
      --bg: #090807;
      --panel: rgba(23, 21, 18, .84);
      --panel-solid: #171512;
      --line: rgba(255, 239, 211, .16);
      --text: #f8efe0;
      --muted: #b9aa94;
      --dim: #766b5d;
      --gold: #d8a94f;
      --gold-2: #fff0bb;
      --red: #b9483f;
      --green: #83bf86;
      --shadow: 0 30px 90px rgba(0, 0, 0, .45);
      --radius: 18px;
      font-family: "Songti SC", "Noto Serif CJK SC", "STSong", Georgia, serif;
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      color: var(--text);
      min-height: 100vh;
      background:
        radial-gradient(circle at 18% 8%, rgba(216, 169, 79, .18), transparent 28%),
        radial-gradient(circle at 88% 22%, rgba(185, 72, 63, .14), transparent 30%),
        linear-gradient(135deg, #060504 0%, #12100d 48%, #050505 100%);
      overflow-x: hidden;
    }

    body.launch-mode {
      color: #22201d;
      background:
        radial-gradient(circle at 66% 18%, rgba(230, 108, 61, .13), transparent 24%),
        radial-gradient(circle at 45% 5%, rgba(248, 196, 116, .16), transparent 26%),
        linear-gradient(135deg, #f7f6f2 0%, #fbfaf7 50%, #f2eee7 100%);
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }

    body::before {
      content: "";
      position: fixed;
      inset: 0;
      pointer-events: none;
      opacity: .2;
      background-image:
        linear-gradient(rgba(255,255,255,.05) 1px, transparent 1px),
        linear-gradient(90deg, rgba(255,255,255,.04) 1px, transparent 1px);
      background-size: 44px 44px;
      mask-image: radial-gradient(circle at center, black, transparent 74%);
    }

    body.launch-mode::before {
      opacity: .55;
      background-image:
        linear-gradient(rgba(28,25,23,.035) 1px, transparent 1px),
        linear-gradient(90deg, rgba(28,25,23,.03) 1px, transparent 1px);
      mask-image: radial-gradient(circle at 62% 20%, black, transparent 68%);
    }

    .launcher { display: none; }
    .player { display: none; }
    body.launch-mode .launcher { display: block; }
    body.play-mode .player { display: block; }

    .launcher-shell {
      min-height: 100vh;
      display: grid;
      grid-template-columns: 220px minmax(0, 1fr);
    }

    .launcher-sidebar {
      border-right: 1px solid rgba(28,25,23,.08);
      background: rgba(255,255,255,.5);
      backdrop-filter: blur(20px);
      padding: 18px 14px;
    }

    .launcher-logo {
      display: flex;
      align-items: center;
      gap: 8px;
      color: #37322b;
      font-weight: 800;
      letter-spacing: -.02em;
    }

    .launcher-logo span {
      width: 24px;
      height: 24px;
      display: grid;
      place-items: center;
      border-radius: 8px;
      background: #ef7f45;
      color: #fff;
      box-shadow: 0 8px 18px rgba(239,127,69,.25);
    }

    .launcher-nav {
      display: grid;
      gap: 8px;
      margin-top: 28px;
    }

    .launcher-nav button {
      width: 100%;
      min-height: 38px;
      padding: 0 12px;
      border-radius: 12px;
      text-align: left;
      background: rgba(28,25,23,.06);
      color: #37322b;
    }

    .launcher-sidebar h3 {
      margin: 26px 0 12px;
      color: #9a9288;
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .sidebar-games {
      display: grid;
      gap: 8px;
    }

    .sidebar-game {
      padding: 10px;
      border: 1px solid rgba(28,25,23,.08);
      border-radius: 12px;
      background: rgba(255,255,255,.56);
      color: #554f46;
      font: 12px/1.35 ui-sans-serif, system-ui, sans-serif;
      cursor: pointer;
    }

    .launcher-main {
      position: relative;
      padding: 7vh 6vw 48px;
    }

    .app-mode-switch {
      display: inline-flex;
      align-items: center;
      gap: 2px;
      padding: 3px;
      border: 1px solid rgba(28,25,23,.1);
      border-radius: 8px;
      background: rgba(255,255,255,.82);
      box-shadow: 0 10px 28px rgba(55,47,36,.08);
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .launcher-main > .app-mode-switch {
      position: absolute;
      top: 18px;
      right: 24px;
    }

    .app-mode-switch a {
      min-height: 30px;
      display: inline-flex;
      align-items: center;
      padding: 0 11px;
      border-radius: 5px;
      color: #777067;
      text-decoration: none;
    }

    .app-mode-switch a:hover { color: #28241f; background: rgba(28,25,23,.06); }
    .app-mode-switch a[aria-current="page"] { color: #fff; background: #e87842; }

    body.play-mode .app-mode-switch {
      border-color: var(--line);
      background: rgba(255,255,255,.04);
      box-shadow: none;
    }

    body.play-mode .app-mode-switch a { color: var(--muted); }
    body.play-mode .app-mode-switch a:hover { color: var(--text); background: rgba(255,255,255,.06); }
    body.play-mode .app-mode-switch a[aria-current="page"] { color: #17120a; background: var(--gold); }

    .hero {
      width: min(760px, 100%);
      margin: 0 auto;
      text-align: center;
      padding-top: 28px;
    }

    .hero h1 {
      color: #25211d;
      font-size: clamp(34px, 5.5vw, 66px);
      line-height: .98;
      letter-spacing: -.055em;
      font-weight: 850;
    }

    .hero h1 .warm {
      color: #e87842;
      text-shadow: 0 10px 28px rgba(232,120,66,.16);
    }

    .hero-subtitle {
      margin: 14px auto 0;
      max-width: 560px;
      color: #7b736a;
      font: 15px/1.65 ui-sans-serif, system-ui, sans-serif;
    }

    .prompt-card {
      margin-top: 28px;
      border: 1px solid rgba(28,25,23,.08);
      border-radius: 24px;
      background: rgba(255,255,255,.82);
      box-shadow: 0 30px 90px rgba(55,47,36,.13);
      overflow: hidden;
      text-align: left;
    }

    .prompt-input {
      width: 100%;
      min-height: 128px;
      padding: 20px 22px;
      border: 0;
      outline: 0;
      resize: vertical;
      background: transparent;
      color: #27231f;
      font: 16px/1.65 ui-sans-serif, system-ui, sans-serif;
    }

    .prompt-input::placeholder { color: #c5bdb2; }

    .prompt-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 14px 14px;
      border-top: 1px solid rgba(28,25,23,.06);
    }

    .tool-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .tool-pills span, .idea-chip {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      min-height: 32px;
      padding: 0 12px;
      border: 1px solid rgba(28,25,23,.09);
      border-radius: 999px;
      background: rgba(255,255,255,.78);
      color: #5f574e;
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .template-select {
      min-height: 32px;
      padding: 0 10px;
      border: 1px solid rgba(28,25,23,.09);
      border-radius: 999px;
      background: rgba(255,255,255,.78);
      color: #5f574e;
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .generate-btn {
      width: 42px;
      height: 42px;
      display: grid;
      place-items: center;
      border-radius: 50%;
      background: #7b7771;
      color: #fff;
      box-shadow: 0 10px 30px rgba(35,31,27,.18);
      transition: transform .18s ease, background .18s ease;
    }

    .generate-btn:hover { transform: translateY(-1px); background: #ef7f45; }
    .generate-btn[disabled] { opacity: .5; cursor: wait; }

    .idea-row {
      display: flex;
      flex-wrap: wrap;
      justify-content: center;
      gap: 10px;
      margin-top: 18px;
    }

    .idea-chip {
      min-height: 38px;
      border-color: rgba(28,25,23,.08);
      box-shadow: 0 10px 30px rgba(55,47,36,.07);
      cursor: pointer;
    }

    .library {
      width: min(980px, 100%);
      margin: 68px auto 0;
    }

    .library-head {
      display: flex;
      justify-content: space-between;
      align-items: end;
      margin-bottom: 16px;
    }

    .library h2 {
      color: #25211d;
      font: 850 18px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .library-status {
      color: #9a9288;
      font: 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .game-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
    }

    .game-card {
      position: relative;
      min-width: 0;
      aspect-ratio: 4 / 3;
      display: block;
      padding: 0;
      border: 1px solid rgba(28,25,23,.08);
      border-radius: 8px;
      color: #fff;
      cursor: pointer;
      overflow: hidden;
      background: #2c3236;
      box-shadow: 0 18px 50px rgba(55,47,36,.12);
      text-align: left;
      transition: transform .16s ease, box-shadow .16s ease;
    }

    .game-card:hover { transform: translateY(-2px); box-shadow: 0 22px 54px rgba(55,47,36,.18); }
    .game-cover { position: absolute; inset: 0; overflow: hidden; background: #343a3e; }
    .game-cover-image { width: 100%; height: 100%; display: block; object-fit: cover; }
    .game-cover-fallback { position: absolute; inset: 0; display: grid; place-items: center; overflow: hidden; background: #363d41; color: rgba(255,255,255,.82); }
    .game-cover-fallback::before, .game-cover-fallback::after { content: ""; position: absolute; border: 1px solid rgba(255,255,255,.18); background: rgba(255,255,255,.05); }
    .game-cover-fallback::before { width: 58%; height: 44%; left: 10%; top: 14%; transform: rotate(-7deg); }
    .game-cover-fallback::after { width: 48%; height: 38%; right: 9%; bottom: 16%; transform: rotate(8deg); }
    .game-cover-fallback span { position: relative; z-index: 1; width: 42px; height: 42px; display: grid; place-items: center; border: 1px solid rgba(255,255,255,.38); border-radius: 50%; font: 800 13px/1 ui-sans-serif, system-ui, sans-serif; }
    .game-cover.cover-missing .game-cover-image { display: none; }
    .game-card-copy { position: absolute; z-index: 2; left: 0; right: 0; bottom: 0; display: grid; gap: 5px; padding: 38px 12px 11px; background: linear-gradient(180deg, transparent, rgba(12,14,15,.88) 48%); }
    .game-card-copy strong { min-width: 0; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; font: 800 14px/1.3 ui-sans-serif, system-ui, sans-serif; }
    .game-card-meta { display: flex; align-items: center; justify-content: space-between; gap: 8px; color: rgba(255,255,255,.78); font: 10px/1.3 ui-sans-serif, system-ui, sans-serif; }
    .game-card-meta span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

    .status-line {
      min-height: 20px;
      margin-top: 12px;
      color: #8b8175;
      font: 13px/1.5 ui-sans-serif, system-ui, sans-serif;
      text-align: center;
    }

    .pipeline-preview {
      display: none;
      width: min(1120px, 100%);
      margin: 34px auto 0;
      border: 1px solid rgba(28,25,23,.1);
      border-radius: 24px;
      background: rgba(255,255,255,.74);
      box-shadow: 0 30px 90px rgba(55,47,36,.12);
      overflow: hidden;
    }

    .pipeline-preview.active { display: block; }

    .pipeline-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 16px;
      border-bottom: 1px solid rgba(28,25,23,.08);
    }

    .pipeline-toolbar strong { color: #25211d; }

    .pipeline-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .pipeline-actions a, .pipeline-actions button {
      min-height: 34px;
      padding: 0 12px;
      display: inline-flex;
      align-items: center;
      border-radius: 999px;
      background: #25211d;
      color: #fff;
      text-decoration: none;
      font: 800 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .pipeline-actions button.secondary, .pipeline-actions a.secondary {
      background: rgba(28,25,23,.08);
      color: #37322b;
    }

    .pipeline-preview iframe {
      width: 100%;
      height: 430px;
      display: block;
      border: 0;
      background: #08090a;
    }

    .app {
      width: min(1440px, calc(100vw - 36px));
      margin: 0 auto;
      padding: 28px 0 36px;
    }

    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 18px;
      margin-bottom: 18px;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 14px;
      min-width: 0;
    }

    .mark {
      width: 42px;
      height: 42px;
      display: grid;
      place-items: center;
      border: 1px solid var(--line);
      border-radius: 50%;
      color: var(--gold-2);
      background: radial-gradient(circle, rgba(216,169,79,.26), rgba(216,169,79,.03));
      box-shadow: 0 0 40px rgba(216,169,79,.14);
      font: 700 18px/1 "Times New Roman", serif;
      letter-spacing: -.08em;
    }

    h1, h2, h3, p { margin: 0; }

    h1 {
      font-size: clamp(22px, 3vw, 38px);
      line-height: 1.05;
      letter-spacing: .02em;
      font-weight: 600;
    }

    .tagline {
      margin-top: 5px;
      color: var(--muted);
      font: 13px/1.5 ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
    }

    .actions {
      display: flex;
      flex-wrap: wrap;
      justify-content: flex-end;
      gap: 10px;
    }

    button {
      appearance: none;
      border: 0;
      cursor: pointer;
      color: inherit;
      font: 600 14px/1 ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
    }

    .ghost {
      min-height: 38px;
      padding: 0 14px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: rgba(255,255,255,.04);
      color: var(--muted);
    }

    .layout {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 360px;
      gap: 18px;
      align-items: stretch;
    }

    .stage-card, .side-card {
      border: 1px solid var(--line);
      border-radius: var(--radius);
      background: var(--panel);
      box-shadow: var(--shadow);
      backdrop-filter: blur(18px);
    }

    .stage-card {
      padding: 18px;
      min-width: 0;
    }

    .screen {
      position: relative;
      aspect-ratio: 16 / 9;
      overflow: hidden;
      border-radius: 14px;
      background: #0d0c0b;
      border: 1px solid rgba(255, 239, 211, .14);
      box-shadow: inset 0 0 0 1px rgba(0,0,0,.45);
    }

    video {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: none;
      background: #000;
    }

    .film-frame {
      position: absolute;
      inset: 0;
      display: grid;
      place-items: center;
      padding: 34px;
      background:
        linear-gradient(90deg, rgba(0,0,0,.46), transparent 20%, transparent 80%, rgba(0,0,0,.5)),
        radial-gradient(circle at 55% 35%, rgba(216,169,79,.22), transparent 22%),
        linear-gradient(135deg, #1a1712, #090807 62%, #261712);
    }

    .film-frame::before,
    .film-frame::after {
      content: "";
      position: absolute;
      left: 0;
      right: 0;
      height: 28px;
      background-image: repeating-linear-gradient(90deg, transparent 0 24px, rgba(255,255,255,.14) 24px 34px, transparent 34px 58px);
      opacity: .35;
    }

    .film-frame::before { top: 0; }
    .film-frame::after { bottom: 0; }

    .frame-copy {
      position: relative;
      width: min(640px, 84%);
      padding: clamp(22px, 4vw, 46px);
      border: 1px solid rgba(255, 239, 211, .18);
      background: rgba(10, 9, 7, .46);
      text-align: center;
      box-shadow: 0 24px 80px rgba(0,0,0,.36);
    }

    .frame-kicker {
      color: var(--gold);
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
      letter-spacing: .28em;
      text-transform: uppercase;
      margin-bottom: 15px;
    }

    .frame-title {
      font-size: clamp(30px, 6vw, 70px);
      line-height: .98;
      letter-spacing: .04em;
      text-shadow: 0 10px 40px rgba(0,0,0,.5);
    }

    .frame-subtitle {
      max-width: 580px;
      margin: 16px auto 0;
      color: var(--muted);
      font-size: clamp(14px, 1.8vw, 20px);
      line-height: 1.65;
    }

    .progress {
      position: absolute;
      left: 22px;
      right: 22px;
      bottom: 18px;
      height: 3px;
      border-radius: 999px;
      background: rgba(255,255,255,.16);
      overflow: hidden;
    }

    .progress span {
      display: block;
      height: 100%;
      width: 0;
      background: linear-gradient(90deg, var(--gold), var(--gold-2));
    }

    .caption {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 16px;
      align-items: end;
      padding: 16px 4px 0;
    }

    .caption h2 {
      font-size: clamp(21px, 2.2vw, 30px);
      line-height: 1.15;
      font-weight: 600;
    }

    .caption p {
      color: var(--muted);
      margin-top: 8px;
      line-height: 1.7;
    }

    .node-id {
      color: var(--dim);
      font: 12px/1.2 ui-monospace, SFMono-Regular, Menlo, monospace;
      text-align: right;
    }

    .choices {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
      margin-top: 18px;
    }

    .choice {
      position: relative;
      min-height: 78px;
      padding: 16px 16px 14px;
      border: 1px solid rgba(216,169,79,.28);
      border-radius: 14px;
      text-align: left;
      background: linear-gradient(135deg, rgba(216,169,79,.13), rgba(255,255,255,.035));
      overflow: hidden;
      transition: transform .16s ease, border-color .16s ease, background .16s ease;
    }

    .choice:hover {
      transform: translateY(-2px);
      border-color: rgba(255,240,187,.56);
      background: linear-gradient(135deg, rgba(216,169,79,.22), rgba(255,255,255,.055));
    }

    .choice small {
      display: block;
      margin-top: 9px;
      color: var(--muted);
      font-weight: 500;
    }

    .choice[disabled] {
      cursor: not-allowed;
      color: var(--dim);
      border-color: rgba(255,255,255,.08);
      background: rgba(255,255,255,.035);
      transform: none;
    }

    .ending {
      display: none;
      margin-top: 18px;
      padding: 18px;
      border: 1px solid rgba(216,169,79,.38);
      border-radius: 14px;
      background: rgba(216,169,79,.1);
    }

    .ending strong {
      color: var(--gold-2);
      font-size: 18px;
    }

    .side-card {
      padding: 18px;
      display: flex;
      flex-direction: column;
      gap: 18px;
      min-height: 100%;
    }

    .side-section h3 {
      font: 700 12px/1 ui-sans-serif, system-ui, sans-serif;
      letter-spacing: .2em;
      color: var(--gold);
      text-transform: uppercase;
      margin-bottom: 12px;
    }

    .template-card {
      padding: 12px;
      border: 1px solid rgba(216,169,79,.22);
      border-radius: 14px;
      background: rgba(216,169,79,.07);
    }

    .template-name {
      color: var(--gold-2);
      font: 700 15px/1.25 ui-sans-serif, system-ui, sans-serif;
    }

    .template-desc {
      margin-top: 7px;
      color: var(--muted);
      font: 12px/1.55 ui-sans-serif, system-ui, sans-serif;
    }

    .template-pills {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
      margin-top: 11px;
    }

    .template-pills span {
      padding: 6px 8px;
      border: 1px solid var(--line);
      border-radius: 999px;
      color: var(--muted);
      background: rgba(255,255,255,.035);
      font: 12px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .vars {
      display: grid;
      gap: 10px;
    }

    .var-row {
      display: grid;
      grid-template-columns: 76px 1fr 30px;
      gap: 10px;
      align-items: center;
      color: var(--muted);
      font: 13px/1 ui-sans-serif, system-ui, sans-serif;
    }

    .bar {
      height: 7px;
      border-radius: 999px;
      background: rgba(255,255,255,.08);
      overflow: hidden;
    }

    .bar span {
      display: block;
      height: 100%;
      width: 50%;
      background: linear-gradient(90deg, var(--red), var(--gold), var(--green));
    }

    .history {
      display: grid;
      gap: 9px;
    }

    .history-item {
      padding: 10px 12px;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: rgba(255,255,255,.035);
      color: var(--muted);
      font: 13px/1.45 ui-sans-serif, system-ui, sans-serif;
    }

    .map {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }

    .map button {
      padding: 8px 10px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: rgba(255,255,255,.035);
      color: var(--muted);
      font-size: 12px;
    }

    .map button.active {
      color: #120f09;
      background: var(--gold);
      border-color: var(--gold);
    }

    .schema {
      margin-top: auto;
      padding-top: 16px;
      border-top: 1px solid var(--line);
      color: var(--dim);
      font: 12px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace;
    }

    @media (max-width: 980px) {
      .launcher-shell { grid-template-columns: 1fr; }
      .launcher-sidebar { display: none; }
      .game-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .layout { grid-template-columns: 1fr; }
      .side-card { min-height: 0; }
    }

    @media (max-width: 680px) {
      .launcher-main { padding: 72px 14px 36px; }
      .launcher-main > .app-mode-switch { top: 14px; right: 14px; }
      .app-mode-switch a { min-height: 28px; padding: 0 9px; font-size: 11px; }
      .prompt-toolbar { align-items: stretch; flex-direction: column; }
      .generate-btn { width: 100%; border-radius: 14px; }
      .game-grid { grid-template-columns: 1fr; }
      .app { width: min(100vw - 20px, 1440px); padding-top: 16px; }
      .topbar, .caption { align-items: stretch; flex-direction: column; display: flex; }
      .actions { justify-content: flex-start; }
      .choices { grid-template-columns: 1fr; }
      .stage-card, .side-card { padding: 12px; }
      .screen { aspect-ratio: 4 / 5; }
    }
  </style>
</head>
<body class="launch-mode">
  <section id="launcher" class="launcher">
    <div class="launcher-shell">
      <aside class="launcher-sidebar">
        <div class="launcher-logo"><span>VF</span> Story Lab</div>
        <div class="launcher-nav">
          <button id="new-game">New Game</button>
        </div>
        <h3>Games</h3>
        <div id="sidebar-games" class="sidebar-games"></div>
      </aside>

      <main class="launcher-main">
        <nav class="app-mode-switch" aria-label="创作模式">
          <a href="http://127.0.0.1:8764/">短剧模式</a>
          <a href="http://127.0.0.1:8790/" aria-current="page">互动剧模式</a>
        </nav>
        <section class="hero">
          <h1>Hi, I'm <span class="warm">Vibe Story</span></h1>
          <p class="hero-subtitle">输入一个故事想法，我会生成树状分支剧本并直接带你进入制作画布，再从公共设定开始逐段生成图片和视频。</p>

          <div class="prompt-card">
            <textarea id="game-brief" class="prompt-input" placeholder="输入你的互动剧想法，比如：赛博茶馆里调查一封会自己改写的信..."></textarea>
            <div class="prompt-toolbar">
              <div class="tool-pills">
                <span>Auto</span>
                <span>Plan</span>
                <span>Codex SDK Agent</span>
                <select id="template-select" class="template-select">
                  <option value="">Auto Template</option>
                  <option value="tower_defense">塔防</option>
                  <option value="card_battle">卡牌</option>
                  <option value="branching_cinema" selected>互动影游</option>
                </select>
              </div>
              <button id="generate-game" class="generate-btn" title="生成游戏">✦</button>
            </div>
          </div>

          <div class="idea-row">
            <button class="idea-chip" data-idea="街角便利店在午夜售卖未来记忆">🏪 Midnight Store</button>
            <button class="idea-chip" data-idea="猫侦探破解一栋公寓里的循环星期三">🐈 Loop Apartment</button>
            <button class="idea-chip" data-idea="赛博茶馆里调查一封会自己改写的信">🍵 Cyber Teahouse</button>
            <button class="idea-chip" data-idea="失物招领处每件物品都通往一个分支结局">🧳 Lost & Found</button>
          </div>
          <div id="generation-status" class="status-line"></div>
        </section>

        <section id="pipeline-preview" class="pipeline-preview">
          <div class="pipeline-toolbar">
            <strong id="pipeline-title">Game Workflow Canvas</strong>
            <div class="pipeline-actions">
              <a id="open-framework" target="_blank" rel="noreferrer">打开玩法框架</a>
              <button id="open-runtime-preview" class="secondary">预览剧情占位</button>
              <button id="start-assets" class="secondary">开始生成素材</button>
            </div>
          </div>
          <iframe id="pipeline-frame" title="Game Workflow Canvas"></iframe>
        </section>

        <section class="library">
          <div class="library-head">
            <h2>Game Library</h2>
            <div id="library-status" class="library-status">Loading...</div>
          </div>
          <div id="game-grid" class="game-grid"></div>
        </section>
      </main>
    </div>
  </section>

  <main id="player" class="app player">
    <header class="topbar">
      <div class="brand">
        <div class="mark">VF</div>
        <div>
          <h1 id="story-title">Interactive Runtime</h1>
          <p id="story-logline" class="tagline">加载互动剧情图谱中...</p>
        </div>
      </div>
      <div class="actions">
        <nav class="app-mode-switch" aria-label="创作模式">
          <a href="http://127.0.0.1:8764/">短剧模式</a>
          <a href="http://127.0.0.1:8790/" aria-current="page">互动剧模式</a>
        </nav>
        <button id="back-launcher" class="ghost">返回首页</button>
        <button id="restart" class="ghost">重新开始</button>
        <button id="toggle-autoplay" class="ghost">自动推进：开</button>
      </div>
    </header>

    <section class="layout">
      <article class="stage-card">
        <div class="screen">
          <video id="video" playsinline controls></video>
          <div id="film-frame" class="film-frame">
            <div class="frame-copy">
              <div id="frame-kicker" class="frame-kicker">Scene</div>
              <div id="frame-title" class="frame-title">...</div>
              <p id="frame-subtitle" class="frame-subtitle"></p>
            </div>
          </div>
          <div class="progress"><span id="progress"></span></div>
        </div>

        <div class="caption">
          <div>
            <h2 id="node-title"></h2>
            <p id="node-subtitle"></p>
          </div>
          <div id="node-id" class="node-id"></div>
        </div>

        <div id="choices" class="choices"></div>
        <div id="ending" class="ending"></div>
      </article>

      <aside class="side-card">
        <section class="side-section">
          <h3>Template</h3>
          <div id="template-panel" class="template-card"></div>
        </section>

        <section class="side-section">
          <h3>State</h3>
          <div id="vars" class="vars"></div>
        </section>

        <section class="side-section">
          <h3>Visited</h3>
          <div id="history" class="history"></div>
        </section>

        <section class="side-section">
          <h3>Story map</h3>
          <div id="map" class="map"></div>
        </section>

        <div id="schema" class="schema"></div>
      </aside>
    </section>
  </main>

  <script>
    const STORE_KEY = "vibefilming.interactive_runtime.state";
    let runtime = null;
    let template = null;
    let graph = null;
    let state = null;
    let timer = null;
    let autoplay = true;
    let currentGame = null;

    const $ = (id) => document.getElementById(id);

    function defaultState() {
      const variables = {};
      Object.entries(template.variables || {}).forEach(([key, spec]) => {
        variables[key] = Number(spec.initial || 0);
      });
      return {
        template_id: template.template_id,
        current: graph.start_node,
        variables,
        history: [],
      };
    }

    function saveState() {
      localStorage.setItem(STORE_KEY, JSON.stringify(state));
    }

    function restoreState() {
      try {
        const parsed = JSON.parse(localStorage.getItem(STORE_KEY) || "null");
        if (parsed && parsed.template_id === template.template_id && graph.nodes[parsed.current]) {
          state = parsed;
          return;
        }
      } catch (_) {}
      state = defaultState();
    }

    function mediaUrl(src) {
      if (!src) return "";
      if (/^(https?:)?\/\//.test(src) || src.startsWith("data:")) return src;
      const mediaBase = runtime?.media_base_url || "/media/";
      return mediaBase + src.split("/").map(encodeURIComponent).join("/");
    }

    function conditionText(condition) {
      if (!condition) return "";
      return Object.entries(condition).map(([key, rule]) => {
        if (rule.gte !== undefined) return `${key} >= ${rule.gte}`;
        if (rule.lte !== undefined) return `${key} <= ${rule.lte}`;
        if (rule.eq !== undefined) return `${key} = ${rule.eq}`;
        return key;
      }).join(", ");
    }

    function canChoose(choice) {
      if (!choice.condition) return true;
      return Object.entries(choice.condition).every(([key, rule]) => {
        const value = Number(state.variables[key] || 0);
        if (rule.gte !== undefined && value < Number(rule.gte)) return false;
        if (rule.lte !== undefined && value > Number(rule.lte)) return false;
        if (rule.eq !== undefined && value !== Number(rule.eq)) return false;
        return true;
      });
    }

    function applyEffects(effects) {
      Object.entries(effects || {}).forEach(([key, value]) => {
        const spec = (template.variables || {})[key] || {};
        const next = Number(state.variables[key] || 0) + Number(value || 0);
        const min = Number.isFinite(Number(spec.min)) ? Number(spec.min) : -999;
        const max = Number.isFinite(Number(spec.max)) ? Number(spec.max) : 999;
        state.variables[key] = Math.max(min, Math.min(max, next));
      });
    }

    function choose(choice) {
      if (!canChoose(choice)) return;
      const node = graph.nodes[state.current];
      state.history.push({
        from: state.current,
        title: node.title,
        choice: choice.text,
        to: choice.next,
      });
      applyEffects(choice.effects);
      state.current = choice.next;
      saveState();
      render();
    }

    function renderVariables() {
      $("vars").innerHTML = Object.entries(template.variables || {}).map(([key, spec]) => {
        const value = Number(state.variables[key] || 0);
        const min = Number.isFinite(Number(spec.min)) ? Number(spec.min) : -3;
        const max = Number.isFinite(Number(spec.max)) ? Number(spec.max) : 3;
        const pct = Math.max(0, Math.min(100, ((value - min) / Math.max(1, max - min)) * 100));
        return `
          <div class="var-row">
            <span>${spec.label || key}</span>
            <div class="bar"><span style="width:${pct}%"></span></div>
            <span>${value}</span>
          </div>
        `;
      }).join("");
    }

    function renderTemplate() {
      const rules = template.runtime_rules || {};
      const panels = (template.ui && template.ui.side_panels) || [];
      $("template-panel").innerHTML = `
        <div class="template-name">${template.name || template.template_id}</div>
        <div class="template-desc">${template.description || "游戏模板已锁定，内容图谱按此契约生成。"}</div>
        <div class="template-pills">
          <span>${template.template_id}</span>
          <span>${template.version || "dev"}</span>
          <span>${Object.keys(template.variables || {}).length} vars</span>
          <span>${rules.save_mode || "local"} save</span>
          <span>${panels.length} panels</span>
        </div>
      `;
    }

    function renderHistory() {
      if (!state.history.length) {
        $("history").innerHTML = `<div class="history-item">还没有选择。第一段播放结束后，从下方选项开始分支。</div>`;
        return;
      }
      $("history").innerHTML = state.history.slice(-6).reverse().map((item) => `
        <div class="history-item">
          <strong>${item.title}</strong><br>${item.choice}
        </div>
      `).join("");
    }

    function renderMap() {
      $("map").innerHTML = Object.entries(graph.nodes).map(([id, node]) => {
        const active = id === state.current ? "active" : "";
        return `<button class="${active}" data-node="${id}">${node.ending_label || node.title}</button>`;
      }).join("");
      $("map").querySelectorAll("button").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.current = btn.dataset.node;
          saveState();
          render();
        });
      });
    }

    function renderChoices(node) {
      $("ending").style.display = node.ending ? "block" : "none";
      $("ending").innerHTML = node.ending
        ? `<strong>${node.ending_label || "结局"}</strong><p style="margin-top:8px;color:var(--muted);line-height:1.7;">本轮路径已结束。可以重新开始，或者从右侧 Story map 跳到任一节点测试分支。</p>`
        : "";

      if (!node.choices || !node.choices.length) {
        $("choices").innerHTML = "";
        return;
      }

      $("choices").innerHTML = node.choices.map((choice, index) => {
        const allowed = canChoose(choice);
        const condition = conditionText(choice.condition);
        const effect = Object.entries(choice.effects || {}).map(([k, v]) => `${k}${v >= 0 ? "+" : ""}${v}`).join(" / ");
        const meta = allowed ? (effect || "进入下一节点") : `条件不足：${condition}`;
        return `
          <button class="choice" data-choice="${index}" ${allowed ? "" : "disabled"}>
            ${choice.text}
            <small>${meta}</small>
          </button>
        `;
      }).join("");

      $("choices").querySelectorAll(".choice").forEach((btn) => {
        btn.addEventListener("click", () => choose(node.choices[Number(btn.dataset.choice)]));
      });
    }

    function playProgress(duration) {
      clearInterval(timer);
      const bar = $("progress");
      bar.style.width = "0%";
      const start = performance.now();
      timer = setInterval(() => {
        const elapsed = (performance.now() - start) / 1000;
        const pct = Math.min(100, (elapsed / Math.max(1, duration)) * 100);
        bar.style.width = pct + "%";
        if (pct >= 100) clearInterval(timer);
      }, 80);
    }

    function renderStage(node) {
      const status = node.asset_status ? `asset: ${node.asset_status}` : "Interactive scene";
      $("frame-kicker").textContent = node.ending ? (node.ending_label || "Ending") : status;
      $("frame-title").textContent = node.title || state.current;
      $("frame-subtitle").textContent = node.mood || node.subtitle || "";
      $("node-title").textContent = node.title || state.current;
      $("node-subtitle").textContent = node.subtitle || "";
      $("node-id").textContent = state.current;

      const video = $("video");
      const frame = $("film-frame");
      if (node.video) {
        video.src = mediaUrl(node.video);
        video.style.display = "block";
        frame.style.display = "none";
        if (autoplay) video.play().catch(() => {});
      } else {
        video.removeAttribute("src");
        video.style.display = "none";
        frame.style.display = "grid";
      }
      playProgress(Number(node.duration || 8));
    }

    function render() {
      const node = graph.nodes[state.current] || graph.nodes[graph.start_node];
      renderStage(node);
      renderChoices(node);
      renderTemplate();
      renderVariables();
      renderHistory();
      renderMap();
      $("schema").textContent = `${runtime.schema} / ${graph.schema} / ${Object.keys(graph.nodes).length} nodes`;
    }

    function enterPlayer(packageData) {
      runtime = packageData;
      template = runtime.template;
      graph = runtime.playable_story || runtime.story;
      autoplay = Boolean((template.runtime_rules || {}).autoplay_video);
      $("toggle-autoplay").textContent = `自动推进：${autoplay ? "开" : "关"}`;
      $("story-title").textContent = graph.title || "Untitled interactive story";
      $("story-logline").textContent = graph.logline || "互动剧情运行时测试外壳";
      state = defaultState();
      saveState();
      document.body.className = "play-mode";
      render();
    }

    function showPipeline(game, packageData) {
      currentGame = game || {};
      runtime = packageData || runtime;
      const preview = $("pipeline-preview");
      preview.classList.add("active");
      $("pipeline-title").textContent = `${currentGame.template_id || "game"} / ${currentGame.project_id || ""}`;
      $("pipeline-frame").src = currentGame.canvas_url || "";
      $("open-framework").href = currentGame.framework_url || "#";
      $("open-runtime-preview").disabled = !runtime;
      preview.scrollIntoView({behavior: "smooth", block: "start"});
    }

      function escapeHtml(value) {
        return String(value || "").replace(/[&<>"']/g, (char) => ({
          "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
        }[char]));
      }

      function renderJobProgress(job) {
        const preview = $("pipeline-preview");
        preview.classList.add("active");
        const stages = ["project", "template", "codex", "playtest", "canvas", "assets"];
        const labels = {
          project: "创建项目", template: "锁定模板", codex: "Codex 编剧与实现",
          playtest: "运行时合同与 Playtest", canvas: "生成工作流画布", assets: "素材等待确认"
        };
        const cards = stages.map((stage) => {
          const state = (job.stages || {})[stage] || {};
          return `<li><strong>${escapeHtml(labels[stage])}</strong><span>${escapeHtml(state.status || "pending")}</span><p>${escapeHtml(state.message || "等待开始")}</p></li>`;
        }).join("");
        const events = (job.events || []).slice(-8).reverse().map((event) =>
          `<li>${escapeHtml(event.at)} · ${escapeHtml(event.message)}</li>`
        ).join("") || "<li>任务已入队，正在启动。</li>";
        $("pipeline-title").textContent = `生成进度 / ${job.project_id}`;
        $("pipeline-frame").removeAttribute("src");
        $("pipeline-frame").srcdoc = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
          body{margin:0;padding:28px;background:#0d1015;color:#eee5d8;font:14px ui-sans-serif,system-ui}
          h1{margin:0 0 8px;font-size:24px}.meta{color:#aaa093}.bar{height:8px;background:#27303a;border-radius:99px;overflow:hidden;margin:20px 0}.bar i{display:block;height:100%;background:#d9a75d;width:${Number(job.progress || 0)}%}
          ul{list-style:none;padding:0;margin:16px 0;display:grid;gap:10px}li{padding:12px 14px;border:1px solid #29323c;border-radius:12px;background:#151a21}strong{margin-right:10px}span{color:#e6b867;text-transform:uppercase;font-size:11px}p{margin:8px 0 0;color:#bdb4a8}.error{color:#ff9a91}
        </style></head><body><h1>${escapeHtml(job.status === "failed" ? "生成失败" : "正在生成互动短剧")}</h1><div class="meta">${escapeHtml(job.brief)} · ${Number(job.progress || 0)}%</div><div class="bar"><i></i></div>
          ${job.error ? `<p class="error">${escapeHtml(job.error)}</p>` : ""}<ul>${cards}</ul><h2>任务日志</h2><ul>${events}</ul></body></html>`;
        $("open-framework").href = job.result && job.result.framework_url || "#";
        $("open-framework").style.pointerEvents = job.status === "succeeded" ? "auto" : "none";
        $("open-runtime-preview").disabled = true;
        preview.scrollIntoView({behavior: "smooth", block: "start"});
      }

      async function trackJob(jobId) {
        const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {cache: "no-store"});
        const job = await res.json();
        if (job.error && !job.status) throw new Error(job.error);
        renderJobProgress(job);
        $("generation-status").textContent = job.status === "failed"
          ? "生成失败。运行时合同错误已保留在项目日志中，素材阶段不会启动。"
          : `生成任务 ${job.status}，当前进度 ${Number(job.progress || 0)}%。`;
        if (job.status === "succeeded") {
          await loadLibrary();
          showPipeline(job.result, null);
          return;
        }
        if (job.status === "failed") return;
        window.setTimeout(() => trackJob(jobId).catch((err) => {
          $("generation-status").textContent = err.message || String(err);
        }), 1200);
      }

    async function loadLibrary() {
      const res = await fetch("/api/library", { cache: "no-store" });
      const data = await res.json();
      if (data.error) throw new Error(data.error);
      const games = data.games || [];
      $("library-status").textContent = games.length ? `${games.length} games` : "No games yet";
      const cards = games.map((game) => `
        <button class="game-card" data-project="${escapeHtml(game.project_id)}">
          <div class="game-cover">
            <div class="game-cover-fallback" aria-hidden="true"><span>VF</span></div>
            ${game.cover_url ? `<img class="game-cover-image" data-cover-image src="${escapeHtml(game.cover_url)}" alt="" loading="lazy">` : ""}
          </div>
          <span class="game-card-copy">
            <strong>${escapeHtml(game.brief || game.project_id)}</strong>
            <span class="game-card-meta"><span>${escapeHtml(game.updated_at || game.project_id)}</span><span>${escapeHtml(game.asset_generation || "pending")}</span></span>
          </span>
        </button>
      `).join("");
      $("game-grid").innerHTML = cards || `<div class="sidebar-game">输入一个想法，生成第一个游戏。</div>`;
      $("sidebar-games").innerHTML = games.slice(0, 8).map((game) => `
        <div class="sidebar-game" data-project="${game.project_id}">${game.brief || game.project_id}</div>
      `).join("") || `<div class="sidebar-game">No games</div>`;
      document.querySelectorAll("[data-project]").forEach((el) => {
        el.addEventListener("click", () => openGame(el.dataset.project));
      });
      document.querySelectorAll("[data-cover-image]").forEach((image) => {
        image.onerror = () => image.closest(".game-cover")?.classList.add("cover-missing");
      });
    }

    async function generateGame() {
      const brief = $("game-brief").value.trim();
      if (!brief) {
        $("generation-status").textContent = "先输入一个游戏想法。";
        $("game-brief").focus();
        return;
      }
      const btn = $("generate-game");
      btn.disabled = true;
      $("generation-status").textContent = "正在生成游戏框架和剧情图谱...";
      try {
        const res = await fetch("/api/games", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({brief, template_id: $("template-select").value}),
        });
        const data = await res.json();
        if (data.error) throw new Error(data.error);
        window.location.assign(data.canvas_url || data.job_url);
      } catch (err) {
        $("generation-status").textContent = err.message || String(err);
      } finally {
        btn.disabled = false;
      }
    }

    async function openGame(projectId) {
      if (!projectId) return;
      $("generation-status").textContent = "正在打开游戏...";
      const res = await fetch("/api/games/open", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({project_id: projectId}),
      });
      const data = await res.json();
      if (data.error) {
        $("generation-status").textContent = data.error;
        return;
      }
      showPipeline(data.game, data.runtime);
    }

    async function init() {
      const params = new URLSearchParams(window.location.search);
      if (params.get("play") === "1") {
        const projectId = params.get("project");
        const runtimeUrl = projectId
          ? `/api/projects/${encodeURIComponent(projectId)}/runtime`
          : "/api/runtime";
        const response = await fetch(runtimeUrl, {cache: "no-store"});
        const packageData = await response.json();
        if (!response.ok || packageData.error) throw new Error(packageData.error || "无法加载试玩数据");
        enterPlayer(packageData);
        return;
      }
      document.body.className = "launch-mode";
      await loadLibrary();
      const jobId = params.get("job");
      if (jobId) await trackJob(jobId);
    }

    $("restart").addEventListener("click", () => {
      state = defaultState();
      state.template_id = template.template_id;
      saveState();
      render();
    });

    $("toggle-autoplay").addEventListener("click", () => {
      autoplay = !autoplay;
      $("toggle-autoplay").textContent = `自动推进：${autoplay ? "开" : "关"}`;
      render();
    });

    $("generate-game").addEventListener("click", generateGame);
    $("game-brief").addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") generateGame();
    });
    $("new-game").addEventListener("click", () => {
      document.body.className = "launch-mode";
      $("game-brief").focus();
    });
    $("back-launcher").addEventListener("click", async () => {
      document.body.className = "launch-mode";
      await loadLibrary();
    });
    $("open-runtime-preview").addEventListener("click", () => {
      if (runtime) enterPlayer(runtime);
    });
    $("start-assets").addEventListener("click", () => {
      $("generation-status").textContent = "素材生成阶段已排队：下一步会接角色/场景一致性参考和视频生成任务。";
      document.body.className = "launch-mode";
    });
    document.querySelectorAll(".idea-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("game-brief").value = chip.dataset.idea || chip.textContent.trim();
        $("game-brief").focus();
      });
    });

    init().catch((err) => {
      $("generation-status").textContent = err.message || String(err);
    });
  </script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the VibeFilming interactive runtime shell.")
    parser.add_argument("--graph", help="Path to a story_graph.json file.")
    parser.add_argument("--template", help="Path to a game_template.json file.")
    parser.add_argument("--assets", help="Path to an asset_manifest.json file.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open", action="store_true", help="Open the runtime in the default browser.")
    args = parser.parse_args(argv)

    runtime = start_interactive_runtime_server(
        args.graph,
        args.template,
        args.assets,
        host=args.host,
        port=args.port,
    )
    if not runtime:
        print("Interactive runtime failed to start.")
        return 1
    print(f"Interactive runtime: {runtime['url']}")
    if args.open:
        webbrowser.open(runtime["url"])
    try:
        while True:
            threading.Event().wait(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
