"""Interactive-drama production canvas and asset generation jobs."""

from __future__ import annotations

import json
import hashlib
import inspect
import math
import re
import threading
import time
import uuid
from collections import Counter, deque
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import film_sdk
from . import workspace as ws


ASSET_MANIFEST_SCHEMA = "vibefilming.asset_manifest.v1"
CANVAS_SCHEMA = "vibefilming.interactive_story_canvas.v1"
ASSET_ACTIONS = {
    "auto_pipeline",
    "common",
    "node_image",
    "node_video",
    "node_video_resubmit",
    "batch_images",
    "batch_videos",
}
_JOB_LOCK = threading.RLock()
_MANIFEST_LOCK = threading.RLock()
_RUNNING_JOBS: dict[tuple[str, str, str, str], str] = {}


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return data


def _asset_file(project_dir: Path, value: Any) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = project_dir / path
    try:
        path.resolve().relative_to(project_dir.resolve())
    except ValueError:
        return None
    return path if path.is_file() else None


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp.{uuid.uuid4().hex}")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _sync_project_asset_phase(project_dir: Path, assets: dict[str, Any]) -> None:
    manifest_path = project_dir / "manifest.json"
    if not manifest_path.is_file():
        return
    manifest = _read_json(manifest_path)
    phases = manifest.get("phases") if isinstance(manifest.get("phases"), dict) else {}
    previous = phases.get("game_assets") if isinstance(phases.get("game_assets"), dict) else {}
    common = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
    nodes = assets.get("nodes") if isinstance(assets.get("nodes"), dict) else {}
    common_done = sum(
        item.get("status") == "done" and _asset_file(project_dir, item.get("image")) is not None
        for item in common.values()
        if isinstance(item, dict)
    )
    posters_done = sum(
        _asset_file(project_dir, item.get("poster")) is not None
        and (item.get("image_job") or {}).get("status") != "failed"
        for item in nodes.values()
        if isinstance(item, dict)
    )
    videos_done = sum(
        item.get("status") == "done"
        and _asset_file(project_dir, item.get("video")) is not None
        and (item.get("video_job") or {}).get("status") in {None, "", "done"}
        for item in nodes.values()
        if isinstance(item, dict)
    )
    running = any(
        str(item.get("status") or "") in {"running", "image_running", "video_running"}
        for item in [*common.values(), *nodes.values()]
        if isinstance(item, dict)
    )
    previous_status = str(previous.get("status") or "pending")
    if running:
        status = "running"
    elif nodes and videos_done == len(nodes):
        status = "done"
    elif previous_status in {"blocked", "failed"}:
        status = previous_status
    else:
        status = "pending"
    phases["game_assets"] = {
        **previous,
        "status": status,
        "common_done": common_done,
        "common_total": len(common),
        "posters_done": posters_done,
        "videos_done": videos_done,
        "nodes_total": len(nodes),
    }
    manifest["phases"] = phases
    _write_json_atomic(manifest_path, manifest)


def _assert_asset_generation_allowed(project_dir: Path) -> None:
    manifest = _read_json(project_dir / "manifest.json")
    phases = manifest.get("phases") if isinstance(manifest.get("phases"), dict) else {}
    phase = phases.get("game_assets") if isinstance(phases.get("game_assets"), dict) else {}
    if phase.get("status") == "blocked":
        reason = str(phase.get("reason") or "project contract did not pass")
        raise RuntimeError(f"game_assets is blocked: {reason}")


def _description(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("description", "profile", "appearance", "setting", "prompt"):
            if value.get(key):
                return str(value[key]).strip()
        return json.dumps(value, ensure_ascii=False)
    return str(value or "").strip()


def _clean_media_placeholders(value: Any) -> str:
    text = _description(value)
    text = re.sub(
        r"(?i)(?:[；;,，、/]\s*)?scene_(?:video|poster)"
        r"(?:\s*(?:与|和|、|/)\s*scene_(?:video|poster))*\s*(?:占位|placeholder)?",
        "",
        text,
    )
    text = re.sub(r"(?i)\bscene_(?:video|poster)\b", "", text)
    text = re.sub(r"\s*(?:与|和)\s*(?=$|[；;,，。])", " ", text)
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"(?:[；;,，、/]\s*)+$", "", text).strip()


def _migrate_media_prompt(previous: Any, generated: str) -> str:
    existing = str(previous or "").strip()
    if not existing:
        return generated
    if not re.search(r"(?i)\bscene_(?:video|poster)\b", existing):
        return existing
    cleaned = _clean_media_placeholders(existing)
    no_text = "画面内不要出现字幕、标签、品牌标志、界面文字或其他可读文字。"
    return cleaned if no_text in cleaned else f"{cleaned.rstrip('。')}。{no_text}"


def _named_entries(value: Any) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [(str(key), _description(item)) for key, item in value.items()]
    if isinstance(value, list):
        entries: list[tuple[str, str]] = []
        for index, item in enumerate(value, start=1):
            if isinstance(item, dict):
                key = str(item.get("id") or item.get("name") or index)
            else:
                key = str(index)
            entries.append((key, _description(item)))
        return entries
    return []


def _reference_matches(reference: Any, asset_key: Any) -> bool:
    return _reference_match_score(reference, asset_key) > 0


def _reference_match_score(reference: Any, asset_key: Any) -> int:
    reference_text = str(reference or "").strip().lower()
    asset_text = str(asset_key or "").strip().lower()
    if not reference_text or not asset_text:
        return 0
    if reference_text == asset_text:
        return 3
    if len(asset_text) >= 2 and asset_text in reference_text:
        return 2
    if len(reference_text) >= 2 and reference_text in asset_text:
        return 1
    return 0


def _public_bible_sections(
    bible: dict[str, Any],
    story: dict[str, Any] | None = None,
) -> dict[str, dict[str, str]]:
    aliases = {
        "characters": ("characters", "character_bible"),
        "locations": ("locations", "location_bible"),
        "props": ("props", "prop_bible"),
    }
    sections: dict[str, dict[str, str]] = {}
    for section, keys in aliases.items():
        value = next((bible.get(key) for key in keys if bible.get(key)), {})
        sections[section] = dict(_named_entries(value))

    if story:
        known_keys = [
            *sections["characters"],
            *sections["locations"],
            *sections["props"],
        ]
        reference_counts = Counter(
            str(reference).strip()
            for node in (story.get("nodes") or {}).values()
            if isinstance(node, dict)
            for reference in ((node.get("asset_requirements") or {}).get("continuity_refs") or [])
            if str(reference).strip()
        )
        for reference, count in reference_counts.items():
            if count < 2 or any(_reference_matches(reference, key) for key in known_keys):
                continue
            sections["props"].setdefault(reference, f"剧情中重复出现的连续性道具：{reference}")
            known_keys.append(reference)
    return sections


def _common_asset_specs(
    bible: dict[str, Any],
    story: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    style = _description(bible.get("visual_style")) or "写实电影感，统一角色造型、空间方向和色彩。"
    sections = _public_bible_sections(bible, story)
    specs: list[dict[str, str]] = []
    labels = {
        "characters": ("character", "角色"),
        "locations": ("location", "场景"),
        "props": ("prop", "道具"),
    }
    for section, (kind, label) in labels.items():
        for key, description in sections[section].items():
            prompt_prefix = {
                "character": "角色设定参考图，完整展示稳定的身份、脸、体型、服装和配饰",
                "location": "场景设定参考图，清楚展示空间结构、入口、光源和关键陈设",
                "prop": "关键道具设定参考图，清楚展示轮廓、材质、颜色和可识别细节",
            }[kind]
            specs.append({
                "id": f"{kind}:{key}",
                "kind": kind,
                "title": key,
                "description": description,
                "prompt": f"{prompt_prefix}。{label}：{key}。设定：{description}。统一视觉风格：{style}",
            })
    specs.append({
        "id": "style:visual_style",
        "kind": "style",
        "title": "视觉风格",
        "description": style,
        "prompt": f"互动短剧视觉风格参考板，展示统一的光线、色彩、镜头质感与材质基准。{style}",
    })
    return specs


def _node_prompts(node_id: str, node: dict[str, Any], bible: dict[str, Any]) -> tuple[str, str]:
    requirements = node.get("asset_requirements") if isinstance(node.get("asset_requirements"), dict) else {}
    scene = _clean_media_placeholders(requirements.get("scene")) or node.get("subtitle") or node.get("title") or node_id
    style = _description(bible.get("visual_style"))
    dialogue = _description(node.get("dialogue"))
    image_prompt = (
        f"互动短剧场景关键帧。节点：{node.get('title') or node_id}。"
        f"剧情：{node.get('subtitle') or ''}。画面：{scene}。情绪：{node.get('mood') or ''}。"
        f"保持公共角色、场景和道具设定一致。视觉风格：{style}。"
        "画面内不要出现字幕、标签、品牌标志、界面文字或其他可读文字。"
    )
    video_prompt = (
        f"基于节点场景图生成一段完整互动短剧场景。节点：{node.get('title') or node_id}。"
        f"剧情：{node.get('subtitle') or ''}。动作与环境：{scene}。情绪：{node.get('mood') or ''}。"
        f"对白：{dialogue or '无对白，仅保留符合场景的环境音和动作声。'}"
        "保持人物身份、服装、道具、空间方向和光线连续，不改变公共设定。"
        "画面内不要出现字幕、标签、品牌标志、界面文字或其他可读文字。"
    )
    return image_prompt, video_prompt


def _safe_duration(value: Any, default: int = 8) -> int:
    if isinstance(value, bool):
        return default
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(duration) or duration <= 0:
        return default
    return max(1, min(3600, int(round(duration))))


def ensure_asset_manifest(project_dir: Path) -> dict[str, Any]:
    with _MANIFEST_LOCK:
        return _ensure_asset_manifest_unlocked(project_dir)


def _ensure_asset_manifest_unlocked(project_dir: Path) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    story = _read_json(project_dir / "story_graph.json")
    bible = _read_json(project_dir / "drama_bible.json")
    path = project_dir / "asset_manifest.json"
    manifest = _read_json(path) if path.exists() else {
        "schema": ASSET_MANIFEST_SCHEMA,
        "status": "pending",
        "consistency_bible": {},
        "nodes": {},
    }
    if manifest.get("schema") != ASSET_MANIFEST_SCHEMA:
        raise ValueError(f"asset manifest schema must be {ASSET_MANIFEST_SCHEMA}")

    existing_common = manifest.get("common_assets") if isinstance(manifest.get("common_assets"), dict) else {}
    normalized_common: dict[str, dict[str, Any]] = {}
    for spec in _common_asset_specs(bible, story):
        previous = existing_common.get(spec["id"]) if isinstance(existing_common.get(spec["id"]), dict) else {}
        image = str(previous.get("image") or "")
        if image and _asset_file(project_dir, image) is None:
            image = ""
        status = str(previous.get("status") or ("done" if image else "pending"))
        if not image and status == "done":
            status = "pending"
        normalized_common[spec["id"]] = {
            **spec,
            **previous,
            "status": status,
            "image": image,
            "error": str(previous.get("error") or ""),
        }
    manifest["common_assets"] = normalized_common

    common_ids = list(normalized_common)
    existing_nodes = manifest.get("nodes") if isinstance(manifest.get("nodes"), dict) else {}
    normalized_nodes: dict[str, dict[str, Any]] = {}
    for node_id, raw_node in (story.get("nodes") or {}).items():
        node = raw_node if isinstance(raw_node, dict) else {}
        previous = existing_nodes.get(node_id) if isinstance(existing_nodes.get(node_id), dict) else {}
        poster = str(previous.get("poster") or "")
        video = str(previous.get("video") or "")
        if poster and _asset_file(project_dir, poster) is None:
            poster = ""
        if video and _asset_file(project_dir, video) is None:
            video = ""
        status = str(previous.get("status") or "pending")
        image_job = previous.get("image_job") if isinstance(previous.get("image_job"), dict) else {}
        video_job = previous.get("video_job") if isinstance(previous.get("video_job"), dict) else {}
        image_job_status = str(image_job.get("status") or "")
        video_job_status = str(video_job.get("status") or "")
        if image_job_status in {"queued", "running", "submitting"}:
            status = "image_running"
        elif video_job_status in {"queued", "running", "submitting"}:
            status = "video_running"
        elif status == "failed" or image_job_status == "failed" or video_job_status == "failed":
            status = "failed"
        elif video_job_status in {"submission_unknown", "blocked", "interrupted"}:
            status = "image_ready" if poster else "failed"
        elif video:
            status = "done"
        elif poster:
            status = "image_ready"
        elif status in {"skipped", "missing", "unknown", "image_ready", "done"}:
            status = "pending"
        refs = (node.get("asset_requirements") or {}).get("continuity_refs") or []
        selected = []
        unresolved = []
        for ref in refs:
            candidates = []
            for index, common_id in enumerate(common_ids):
                asset_key = common_id.split(":", 1)[-1]
                score = _reference_match_score(ref, asset_key)
                if score:
                    candidates.append((score, len(asset_key), -index, common_id))
            if candidates:
                best_id = max(candidates)[-1]
                if best_id not in selected:
                    selected.append(best_id)
            else:
                unresolved.append(str(ref))
        if "style:visual_style" in common_ids and "style:visual_style" not in selected:
            selected.append("style:visual_style")
        previous_selected = previous.get("reference_assets")
        if (
            isinstance(previous_selected, list)
            and all(isinstance(item, str) and item in normalized_common for item in previous_selected)
        ):
            selected = list(dict.fromkeys(previous_selected))
        references_customized = bool(previous.get("references_customized"))
        if references_customized:
            unresolved = []
        image_prompt, video_prompt = _node_prompts(node_id, node, bible)
        normalized_nodes[node_id] = {
            **previous,
            "status": status,
            "poster": poster,
            "video": video,
            "image_prompt": _migrate_media_prompt(previous.get("image_prompt"), image_prompt),
            "video_prompt": _migrate_media_prompt(previous.get("video_prompt"), video_prompt),
            "reference_assets": selected,
            "references_customized": references_customized,
            "unresolved_references": unresolved,
            "image_job": image_job,
            "video_job": video_job,
            "error": str(previous.get("error") or ""),
        }
    manifest["nodes"] = normalized_nodes
    manifest["status"] = "done" if normalized_nodes and all(item.get("video") for item in normalized_nodes.values()) else "pending"
    manifest["story_title"] = story.get("title") or bible.get("title") or manifest.get("story_title") or "互动短剧"
    _write_json_atomic(path, manifest)
    _sync_project_asset_phase(project_dir, manifest)
    return manifest


def _story_depths(story: dict[str, Any]) -> dict[str, int]:
    nodes = story.get("nodes") if isinstance(story.get("nodes"), dict) else {}
    start = story.get("start_node")
    depths: dict[str, int] = {start: 0} if start in nodes else {}
    queue: deque[str] = deque([start] if start in nodes else [])
    while queue:
        node_id = queue.popleft()
        for choice in nodes.get(node_id, {}).get("choices") or []:
            target = choice.get("next") if isinstance(choice, dict) else None
            candidate = depths[node_id] + 1
            if target in nodes and (target not in depths or candidate < depths[target]):
                depths[target] = candidate
                queue.append(target)
    fallback = max(depths.values(), default=-1) + 1
    for node_id in nodes:
        depths.setdefault(node_id, fallback)
    return depths


def _project_media_url(project_id: str, project_dir: Path, value: Any) -> str:
    if not value:
        return ""
    path = Path(str(value))
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(project_dir.resolve())
        except ValueError:
            return ""
    rel = path.as_posix().lstrip("/")
    return f"/project/{quote(project_id, safe='')}/{quote(rel, safe='/')}"


def _active_asset_jobs(project_dir: Path, project_id: str) -> list[dict[str, Any]]:
    jobs_dir = project_dir / "logs" / "interactive_asset_jobs"
    if not jobs_dir.is_dir():
        return []
    with _JOB_LOCK:
        try:
            if ws.project_path(project_id).resolve() == project_dir.resolve():
                _reconcile_asset_jobs(project_id)
        except (FileNotFoundError, ValueError):
            pass
        live_ids = set(_RUNNING_JOBS.values())
        active = []
        for path in jobs_dir.glob("*.json"):
            try:
                job = _read_json(path)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if job.get("status") in {"queued", "running"} and job.get("job_id") in live_ids:
                active.append(job)
    return sorted(active, key=lambda item: float(item.get("created_at") or 0))


def _node_asset_display_state(asset: dict[str, Any]) -> dict[str, Any]:
    image_job = asset.get("image_job") if isinstance(asset.get("image_job"), dict) else {}
    video_job = asset.get("video_job") if isinstance(asset.get("video_job"), dict) else {}
    status = str(asset.get("status") or "pending")
    image_status = str(image_job.get("status") or "")
    video_status = str(video_job.get("status") or "")
    active = {"queued", "running", "submitting"}

    if video_status == "submission_unknown":
        return {"key": "submission_unknown", "label": "待核对提交", "busy": False, "retry_action": ""}
    if status == "failed" or image_status == "failed" or video_status == "failed":
        retry_action = "node_video" if asset.get("poster") else "node_image"
        return {"key": "failed", "label": "生成失败", "busy": False, "retry_action": retry_action}
    if video_status in {"blocked", "interrupted"}:
        return {"key": "failed", "label": "视频待继续", "busy": False, "retry_action": "node_video"}
    if status == "video_running" or video_status in active:
        return {"key": "video_running", "label": "视频生成中", "busy": True, "retry_action": ""}
    if status == "image_running" or image_status in active:
        return {"key": "image_running", "label": "场景图生成中", "busy": True, "retry_action": ""}
    if asset.get("video") and status == "done":
        return {"key": "done", "label": "已完成", "busy": False, "retry_action": ""}
    if asset.get("poster"):
        return {"key": "awaiting_video", "label": "等待生成视频", "busy": False, "retry_action": ""}
    return {"key": "waiting", "label": "等待生成", "busy": False, "retry_action": ""}


def _common_asset_display_state(asset: dict[str, Any]) -> dict[str, Any]:
    status = str(asset.get("status") or "pending")
    if status in {"queued", "running", "submitting"}:
        return {"key": "running", "label": "生成中", "busy": True, "retry_action": ""}
    if status == "failed":
        return {"key": "failed", "label": "生成失败", "busy": False, "retry_action": "common"}
    if status == "done" and asset.get("image"):
        return {"key": "done", "label": "已完成", "busy": False, "retry_action": ""}
    return {"key": "waiting", "label": "等待生成", "busy": False, "retry_action": "common"}


def build_canvas_payload(project_dir: Path, project_id: str | None = None) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    manifest = _read_json(project_dir / "manifest.json")
    story = _read_json(project_dir / "story_graph.json")
    bible = _read_json(project_dir / "drama_bible.json")
    assets = ensure_asset_manifest(project_dir)
    project_id = project_id or str(manifest.get("project_id") or project_dir.name)
    depths = _story_depths(story)
    public_sections = _public_bible_sections(bible, story)

    projected_nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for order, (node_id, raw_node) in enumerate((story.get("nodes") or {}).items()):
        node = raw_node if isinstance(raw_node, dict) else {}
        asset = dict((assets.get("nodes") or {}).get(node_id) or {})
        asset["missing_reference_assets"] = _missing_common_asset_ids(project_dir, assets, asset)
        asset["poster_url"] = _project_media_url(project_id, project_dir, asset.get("poster"))
        asset["video_url"] = _project_media_url(project_id, project_dir, asset.get("video"))
        asset["display_state"] = _node_asset_display_state(asset)
        projected_nodes.append({
            "id": node_id,
            "depth": depths[node_id],
            "order": order,
            "title": node.get("title") or node_id,
            "subtitle": node.get("subtitle") or "",
            "dialogue": node.get("dialogue") or "",
            "duration": _safe_duration(node.get("duration")),
            "mood": node.get("mood") or "",
            "ending": node.get("ending"),
            "choices": node.get("choices") or [],
            "asset_requirements": node.get("asset_requirements") or {},
            "asset": asset,
        })
        for choice in node.get("choices") or []:
            if not isinstance(choice, dict) or choice.get("next") not in (story.get("nodes") or {}):
                continue
            edges.append({
                "id": str(choice.get("id") or f"{node_id}:{choice.get('next')}"),
                "source": node_id,
                "target": choice["next"],
                "label": str(choice.get("text") or "继续"),
                "condition": choice.get("condition") or {},
                "effects": choice.get("effects") or {},
            })

    common_assets = []
    for item in (assets.get("common_assets") or {}).values():
        projected = dict(item)
        projected["image_url"] = _project_media_url(project_id, project_dir, projected.get("image"))
        projected["display_state"] = _common_asset_display_state(projected)
        common_assets.append(projected)
    node_assets = list((assets.get("nodes") or {}).values())
    public_ready = bool(common_assets) and all(item.get("image") for item in common_assets)
    return {
        "schema": CANVAS_SCHEMA,
        "project": {
            "project_id": project_id,
            "brief": manifest.get("brief") or "",
            "title": story.get("title") or bible.get("title") or project_id,
            "template_id": story.get("template_id") or (manifest.get("interactive_game") or {}).get("template_id") or "",
            "phases": manifest.get("phases") or {},
        },
        "public_settings": {
            "logline": bible.get("logline") or story.get("logline") or "",
            "theme": bible.get("theme") or "",
            "visual_style": bible.get("visual_style") or "",
            "characters": public_sections["characters"],
            "locations": public_sections["locations"],
            "props": public_sections["props"],
            "variables": bible.get("variables") or bible.get("narrative_variables") or {},
            "ending_intent": bible.get("ending_intent") or {},
        },
        "common_assets": common_assets,
        "nodes": projected_nodes,
        "edges": edges,
        "active_jobs": _active_asset_jobs(project_dir, project_id),
        "readiness": {
            "public_ready": public_ready,
            "common_total": len(common_assets),
            "common_done": sum(bool(item.get("image")) for item in common_assets),
            "posters_done": sum(bool(item.get("poster")) for item in node_assets),
            "videos_done": sum(bool(item.get("video")) for item in node_assets),
            "nodes_total": len(projected_nodes),
        },
    }


def update_node_configuration(
    project_dir: Path,
    node_id: str,
    *,
    image_prompt: str,
    video_prompt: str,
    reference_assets: list[str],
) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    if not isinstance(image_prompt, str) or not image_prompt.strip():
        raise ValueError("image_prompt must be a non-empty string")
    if not isinstance(video_prompt, str) or not video_prompt.strip():
        raise ValueError("video_prompt must be a non-empty string")
    if not isinstance(reference_assets, list) or any(
        not isinstance(asset_id, str) for asset_id in reference_assets
    ):
        raise ValueError("reference_assets must be a list of strings")
    with _MANIFEST_LOCK:
        assets = ensure_asset_manifest(project_dir)
        node = (assets.get("nodes") or {}).get(node_id)
        if not isinstance(node, dict):
            raise ValueError(f"unknown story node: {node_id}")
        common = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
        selected = list(dict.fromkeys(asset_id.strip() for asset_id in reference_assets))
        unknown = [asset_id for asset_id in selected if asset_id not in common]
        if unknown:
            raise ValueError("unknown reference assets: " + ", ".join(unknown))
        node.update({
            "image_prompt": image_prompt.strip(),
            "video_prompt": video_prompt.strip(),
            "reference_assets": selected,
            "references_customized": True,
            "unresolved_references": [],
        })
        _write_json_atomic(project_dir / "asset_manifest.json", assets)
        _sync_project_asset_phase(project_dir, assets)
        return dict(node)


def _asset_pipeline_complete(project_dir: Path, assets: dict[str, Any]) -> bool:
    common = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
    nodes = assets.get("nodes") if isinstance(assets.get("nodes"), dict) else {}
    return bool(common) and bool(nodes) and all(
        isinstance(item, dict)
        and item.get("status") == "done"
        and _asset_file(project_dir, item.get("image")) is not None
        for item in common.values()
    ) and all(
        isinstance(item, dict)
        and item.get("status") == "done"
        and str((item.get("video_job") or {}).get("status") or "") not in {
            "queued",
            "running",
            "submitting",
            "submission_unknown",
            "blocked",
            "interrupted",
            "failed",
        }
        and _asset_file(project_dir, item.get("poster")) is not None
        and _asset_file(project_dir, item.get("video")) is not None
        for item in nodes.values()
    )


def _safe_name(value: str) -> str:
    raw = str(value)
    text = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", raw).strip("_") or "asset"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    return f"{text[:89]}_{digest}"


def _relative_path(project_dir: Path, path: Path | str) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(project_dir.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(f"generated asset is outside project root: {resolved}") from exc


def _missing_common_asset_ids(
    project_dir: Path,
    assets: dict[str, Any],
    node_asset: dict[str, Any],
) -> list[str]:
    common = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
    selected = node_asset.get("reference_assets")
    if not isinstance(selected, list):
        selected = list(common.keys())
    missing = [f"未定义:{ref}" for ref in node_asset.get("unresolved_references") or []]
    for asset_id in selected:
        item = common.get(asset_id) if isinstance(common.get(asset_id), dict) else {}
        image = item.get("image")
        if item.get("status") != "done" or not image:
            missing.append(str(asset_id))
            continue
        if _asset_file(project_dir, image) is None:
            missing.append(str(asset_id))
    return missing


def _selected_common_paths(
    project_dir: Path,
    assets: dict[str, Any],
    node_asset: dict[str, Any],
) -> list[str]:
    common = assets.get("common_assets") if isinstance(assets.get("common_assets"), dict) else {}
    selected = node_asset.get("reference_assets")
    if not isinstance(selected, list):
        selected = list(common.keys())
    paths: list[str] = []
    missing = _missing_common_asset_ids(project_dir, assets, node_asset)
    if missing:
        raise ValueError("请先生成公共设定素材：" + "、".join(missing))
    for asset_id in selected:
        item = common.get(asset_id) if isinstance(common.get(asset_id), dict) else {}
        image = item.get("image")
        if not image:
            continue
        path = Path(str(image))
        if not path.is_absolute():
            path = project_dir / path
        paths.append(str(path.resolve()))
    if not paths:
        raise ValueError("请先生成至少一个公共设定素材")
    return paths


def _set_common_state(
    project_dir: Path,
    asset_id: str,
    invalidate_dependents: bool = False,
    **changes: Any,
) -> dict[str, Any]:
    with _MANIFEST_LOCK:
        assets = ensure_asset_manifest(project_dir)
        item = (assets.get("common_assets") or {}).get(asset_id)
        if not isinstance(item, dict):
            raise ValueError(f"unknown common asset: {asset_id}")
        item.update(changes)
        if invalidate_dependents:
            for node in (assets.get("nodes") or {}).values():
                if not isinstance(node, dict) or asset_id not in (node.get("reference_assets") or []):
                    continue
                node.update({
                    "status": "pending",
                    "poster": "",
                    "video": "",
                    "image_job": {},
                    "video_job": {},
                    "error": "",
                })
            assets["status"] = "pending"
        _write_json_atomic(project_dir / "asset_manifest.json", assets)
        _sync_project_asset_phase(project_dir, assets)
        return assets


def _set_node_state(
    project_dir: Path,
    node_id: str,
    **changes: Any,
) -> dict[str, Any]:
    with _MANIFEST_LOCK:
        assets = ensure_asset_manifest(project_dir)
        item = (assets.get("nodes") or {}).get(node_id)
        if not isinstance(item, dict):
            raise ValueError(f"unknown story node: {node_id}")
        item.update(changes)
        assets["status"] = "done" if all(node.get("video") for node in assets["nodes"].values()) else "pending"
        _write_json_atomic(project_dir / "asset_manifest.json", assets)
        _sync_project_asset_phase(project_dir, assets)
        return assets


def _generate_common_asset(
    project_dir: Path,
    asset_id: str,
    image_generator: Any,
) -> str:
    assets = ensure_asset_manifest(project_dir)
    item = (assets.get("common_assets") or {}).get(asset_id)
    if not isinstance(item, dict):
        raise ValueError(f"unknown common asset: {asset_id}")
    output = project_dir / "entities" / "interactive_common" / f"{_safe_name(asset_id)}.png"
    _set_common_state(project_dir, asset_id, status="running", error="")
    try:
        result = image_generator(
            item["prompt"],
            output,
            reference_images=None,
            size="2560x1440",
            watermark=True,
        )
        generated = Path(str(result.get("path") or output))
        if not generated.is_file():
            raise RuntimeError(f"image generator did not write output: {generated}")
        rel = _relative_path(project_dir, generated)
        _set_common_state(
            project_dir,
            asset_id,
            invalidate_dependents=True,
            status="done",
            image=rel,
            error="",
        )
        return rel
    except Exception as exc:
        _set_common_state(project_dir, asset_id, status="failed", error=str(exc))
        raise


def _generate_node_image(
    project_dir: Path,
    node_id: str,
    image_generator: Any,
) -> str:
    assets = ensure_asset_manifest(project_dir)
    node_asset = (assets.get("nodes") or {}).get(node_id)
    if not isinstance(node_asset, dict):
        raise ValueError(f"unknown story node: {node_id}")
    references = _selected_common_paths(project_dir, assets, node_asset)[:14]
    output = project_dir / "shots" / "interactive" / f"{_safe_name(node_id)}_poster.png"
    _set_node_state(
        project_dir,
        node_id,
        status="image_running",
        video="",
        error="",
        image_job={"status": "running", "started_at": time.time()},
        video_job={},
    )
    try:
        result = image_generator(
            node_asset["image_prompt"],
            output,
            reference_images=references,
            size="2560x1440",
            watermark=True,
        )
        generated = Path(str(result.get("path") or output))
        if not generated.is_file():
            raise RuntimeError(f"image generator did not write output: {generated}")
        rel = _relative_path(project_dir, generated)
        _set_node_state(
            project_dir,
            node_id,
            status="image_ready",
            poster=rel,
            error="",
            image_job={"status": "done", "finished_at": time.time()},
        )
        return rel
    except Exception as exc:
        _set_node_state(
            project_dir,
            node_id,
            status="failed",
            error=str(exc),
            image_job={"status": "failed", "finished_at": time.time(), "error": str(exc)},
        )
        raise


def _generate_node_video(
    project_dir: Path,
    node_id: str,
    video_submitter: Any,
    video_waiter: Any,
    progress_callback: Any | None = None,
) -> str:
    story = _read_json(project_dir / "story_graph.json")
    assets = ensure_asset_manifest(project_dir)
    node_asset = (assets.get("nodes") or {}).get(node_id)
    node = (story.get("nodes") or {}).get(node_id)
    if not isinstance(node_asset, dict) or not isinstance(node, dict):
        raise ValueError(f"unknown story node: {node_id}")
    poster = node_asset.get("poster")
    if not poster:
        raise ValueError(f"节点 {node_id} 还没有场景图，请先生成场景图")
    poster_path = Path(str(poster))
    if not poster_path.is_absolute():
        poster_path = project_dir / poster_path
    if not poster_path.is_file():
        raise ValueError(f"节点 {node_id} 的场景图文件不存在，请重新生成场景图")
    _selected_common_paths(project_dir, assets, node_asset)
    references = [str(poster_path.resolve())]
    duration = max(4, min(15, _safe_duration(node.get("duration"))))
    output = project_dir / "shots" / "interactive" / f"{_safe_name(node_id)}.mp4"
    previous_video_job = (
        dict(node_asset.get("video_job"))
        if isinstance(node_asset.get("video_job"), dict)
        else {}
    )
    previous_status = str(previous_video_job.get("status") or "")
    task_id = str(previous_video_job.get("task_id") or "")
    if previous_status == "submission_unknown":
        raise RuntimeError(
            "上次视频提交结果未知，为避免重复计费已阻止自动重投；请先在方舟任务列表核对。"
        )
    if previous_status == "blocked" and not task_id:
        raise RuntimeError(
            "现有视频任务无法可靠查询，为避免重复计费已阻止自动重投；请检查模型权限或任务状态。"
        )
    resumable = bool(task_id and previous_status in {"interrupted", "blocked"})
    submission_attempt_id = str(previous_video_job.get("submission_attempt_id") or uuid.uuid4().hex)
    _set_node_state(
        project_dir,
        node_id,
        status="video_running",
        error="",
        video_job={
            "status": "running" if resumable else "submitting",
            "task_id": task_id if resumable else "",
            "submission_attempt_id": submission_attempt_id,
            "started_at": time.time(),
            "resumed": resumable,
        },
    )
    try:
        if not resumable:
            if progress_callback:
                progress_callback(0.12, "正在提交视频生成任务")
            submitted = video_submitter(
                node_asset["video_prompt"],
                reference_images=references,
                duration=duration,
                generate_audio=True,
                resolution="720p",
                ratio="16:9",
            )
            task_id = str(submitted.get("task_id") or "")
            if not task_id:
                raise film_sdk.VideoTaskSubmissionUnknown(
                    "video generator returned without task_id; automatic resubmission is unsafe"
                )
            _set_node_state(
                project_dir,
                node_id,
                status="video_running",
                video_job={
                    "status": "running",
                    "task_id": task_id,
                    "submission_attempt_id": submission_attempt_id,
                    "started_at": time.time(),
                },
            )
        elif progress_callback:
            progress_callback(0.2, "继续等待已提交的视频任务")

        def report_wait(wait_state: dict[str, Any]) -> None:
            if not progress_callback:
                return
            elapsed = float(wait_state.get("elapsed") or 0)
            timeout = max(1.0, float(wait_state.get("timeout") or 900))
            fraction = min(0.9, 0.25 + 0.6 * elapsed / timeout)
            wait_status = str(wait_state.get("status") or "running")
            message = "视频生成中"
            if wait_status == "poll_error":
                message = "视频仍在云端生成，正在重试状态查询"
            elif wait_status == "succeeded":
                message = "视频生成完成，正在下载"
                fraction = 0.94
            progress_callback(fraction, message)

        waiter_kwargs = {"timeout": 900, "poll_interval": 5}
        try:
            waiter_parameters = inspect.signature(video_waiter).parameters.values()
            supports_progress = any(
                parameter.name == "progress_callback"
                or parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in waiter_parameters
            )
        except (TypeError, ValueError):
            supports_progress = video_waiter is film_sdk.wait_video_task
        if supports_progress:
            waiter_kwargs["progress_callback"] = report_wait
        result = video_waiter(task_id, output, **waiter_kwargs)
        generated = Path(str(result.get("path") or output))
        if not generated.is_file():
            raise RuntimeError(f"video generator did not write output: {generated}")
        rel = _relative_path(project_dir, generated)
        _set_node_state(
            project_dir,
            node_id,
            status="done",
            video=rel,
            error="",
            video_job={"status": "done", "task_id": task_id, "finished_at": time.time()},
        )
        return rel
    except Exception as exc:
        current = ensure_asset_manifest(project_dir)["nodes"][node_id].get("video_job") or {}
        message = str(exc)
        has_task_id = bool(current.get("task_id"))
        terminal = isinstance(exc, film_sdk.VideoTaskTerminalError)
        query_blocked = isinstance(exc, film_sdk.VideoTaskQueryError) and not exc.retryable
        submission_unknown = bool(
            not has_task_id
            and current.get("submission_attempt_id")
            and isinstance(
                exc,
                (film_sdk.VideoTaskSubmissionUnknown, TimeoutError, OSError, ConnectionError),
            )
        )
        interrupted = bool(has_task_id and not terminal and not query_blocked)
        state = (
            "submission_unknown"
            if submission_unknown
            else "blocked"
            if query_blocked
            else "interrupted"
            if interrupted
            else "failed"
        )
        error = (
            "视频提交结果未知，已阻止自动重投：" + message
            if submission_unknown
            else "视频任务查询被阻断，已阻止自动重投：" + message
            if query_blocked
            else "视频任务已保留，重试可继续轮询：" + message
            if interrupted
            else message
        )
        _set_node_state(
            project_dir,
            node_id,
            status="image_ready" if state in {"submission_unknown", "blocked", "interrupted"} else "failed",
            error=error,
            video_job={
                **current,
                "status": state,
                "finished_at": time.time(),
                "error": message,
            },
        )
        raise


def run_asset_action(
    project_dir: Path,
    action: str,
    node_id: str | None = None,
    common_asset_id: str | None = None,
    image_generator: Any | None = None,
    video_submitter: Any | None = None,
    video_waiter: Any | None = None,
    progress_callback: Any | None = None,
) -> dict[str, Any]:
    project_dir = Path(project_dir).resolve()
    if action not in ASSET_ACTIONS:
        raise ValueError(f"unknown asset action: {action}")
    _assert_asset_generation_allowed(project_dir)
    image_generator = image_generator or film_sdk.gen_image
    video_submitter = video_submitter or film_sdk.submit_video_task
    video_waiter = video_waiter or film_sdk.wait_video_task
    assets = ensure_asset_manifest(project_dir)

    if action == "auto_pipeline":
        stages: dict[str, dict[str, Any]] = {
            name: {"status": "pending", "completed": [], "failed": {}, "skipped": {}}
            for name in ("common", "posters", "videos")
        }
        stage_actions = (
            ("common", "common"),
            ("posters", "batch_images"),
            ("videos", "batch_videos"),
        )
        all_completed: list[str] = []
        all_failed: dict[str, str] = {}
        all_skipped: dict[str, str] = {}

        for stage_index, (stage_name, child_action) in enumerate(stage_actions):
            stages[stage_name]["status"] = "running"

            def child_progress(
                event: dict[str, Any],
                index: int = stage_index,
                name: str = stage_name,
            ) -> None:
                if not progress_callback:
                    return
                child_percent = max(0, min(100, int(event.get("progress") or 0)))
                progress_callback({
                    **event,
                    "progress": round(100 * (index + child_percent / 100) / len(stage_actions)),
                    "message": f"{name}: {event.get('message') or '处理中'}",
                    "stage": name,
                    "stages": {key: dict(value) for key, value in stages.items()},
                })

            child = run_asset_action(
                project_dir,
                child_action,
                image_generator=image_generator,
                video_submitter=video_submitter,
                video_waiter=video_waiter,
                progress_callback=child_progress,
            )
            dependency_skips = {
                item_id: reason
                for item_id, reason in child.get("skipped", {}).items()
                if "already exists" not in reason and "已有" not in reason
            }
            stage_status = "partial" if child.get("failed") or dependency_skips else "succeeded"
            stages[stage_name] = {
                "status": stage_status,
                "completed": list(child.get("completed") or []),
                "failed": dict(child.get("failed") or {}),
                "skipped": dict(child.get("skipped") or {}),
            }
            all_completed.extend(f"{stage_name}:{item_id}" for item_id in child.get("completed") or [])
            all_failed.update(
                {f"{stage_name}:{item_id}": reason for item_id, reason in (child.get("failed") or {}).items()}
            )
            all_skipped.update(
                {f"{stage_name}:{item_id}": reason for item_id, reason in (child.get("skipped") or {}).items()}
            )
            if progress_callback:
                progress_callback({
                    "progress": round(100 * (stage_index + 1) / len(stage_actions)),
                    "message": f"{stage_name} 阶段完成",
                    "current_item": "",
                    "completed_items": stage_index + 1,
                    "total_items": len(stage_actions),
                    "stage": stage_name,
                    "stages": {key: dict(value) for key, value in stages.items()},
                })

        status = "partial" if any(stage["status"] == "partial" for stage in stages.values()) else "succeeded"
        return {
            "action": action,
            "node_id": "",
            "common_asset_id": "",
            "status": status,
            "stages": stages,
            "completed": all_completed,
            "failed": all_failed,
            "skipped": all_skipped,
        }

    completed: list[str] = []
    failed: dict[str, str] = {}
    skipped: dict[str, str] = {}
    last_item = ""

    def emit(
        current_item: str,
        completed_items: int,
        total_items: int,
        message: str,
        item_fraction: float = 0.0,
        final: bool = False,
    ) -> None:
        nonlocal last_item
        if current_item:
            last_item = current_item
        if not progress_callback:
            return
        total = max(1, total_items)
        progress = 100 if final else round(5 + 90 * (completed_items + item_fraction) / total)
        progress_callback({
            "progress": max(1, min(100, progress)),
            "message": message,
            "current_item": current_item,
            "completed_items": completed_items,
            "total_items": total_items,
        })

    if action == "common":
        targets = [common_asset_id] if common_asset_id else list((assets.get("common_assets") or {}).keys())
        targets = [asset_id for asset_id in targets if asset_id]
        for index, asset_id in enumerate(targets):
            if not asset_id:
                continue
            existing = (assets.get("common_assets") or {}).get(asset_id) or {}
            if (
                not common_asset_id
                and existing.get("status") == "done"
                and _asset_file(project_dir, existing.get("image")) is not None
            ):
                skipped[asset_id] = "common asset already exists"
                emit(asset_id, index + 1, len(targets), "公共设定素材已存在，已跳过")
                continue
            emit(asset_id, index, len(targets), "正在生成公共设定素材")
            try:
                _generate_common_asset(project_dir, asset_id, image_generator)
                completed.append(asset_id)
            except Exception as exc:
                failed[asset_id] = str(exc)
            emit(asset_id, index + 1, len(targets), "公共设定素材处理完成")
    elif action == "node_image":
        if not node_id:
            raise ValueError("node_image requires node_id")
        emit(node_id, 0, 1, "正在生成节点场景图")
        _generate_node_image(project_dir, node_id, image_generator)
        completed.append(node_id)
        emit(node_id, 1, 1, "节点场景图生成完成")
    elif action in {"node_video", "node_video_resubmit"}:
        if not node_id:
            raise ValueError(f"{action} requires node_id")
        if action == "node_video_resubmit":
            current = ensure_asset_manifest(project_dir)["nodes"][node_id]
            stage = current.get("video_job") if isinstance(current.get("video_job"), dict) else {}
            if stage.get("status") != "submission_unknown":
                raise ValueError("node_video_resubmit requires submission_unknown state")
            _set_node_state(
                project_dir,
                node_id,
                status="image_ready",
                error="",
                video_job={},
            )
        emit(node_id, 0, 1, "正在准备节点视频")
        _generate_node_video(
            project_dir,
            node_id,
            video_submitter,
            video_waiter,
            progress_callback=lambda fraction, message: emit(
                node_id,
                0,
                1,
                message,
                item_fraction=fraction,
            ),
        )
        completed.append(node_id)
        emit(node_id, 1, 1, "节点视频生成完成")
    elif action == "batch_images":
        targets = list((assets.get("nodes") or {}).items())
        for index, (current_id, item) in enumerate(targets):
            emit(current_id, index, len(targets), "正在处理节点场景图")
            if item.get("poster"):
                skipped[current_id] = "poster already exists"
                emit(current_id, index + 1, len(targets), "节点已有场景图，已跳过")
                continue
            missing = _missing_common_asset_ids(project_dir, assets, item)
            if missing:
                skipped[current_id] = "请先生成公共设定素材：" + "、".join(missing)
                emit(current_id, index + 1, len(targets), "节点缺少公共设定，已跳过")
                continue
            try:
                _generate_node_image(project_dir, current_id, image_generator)
                completed.append(current_id)
            except Exception as exc:
                failed[current_id] = str(exc)
            emit(current_id, index + 1, len(targets), "节点场景图处理完成")
    elif action == "batch_videos":
        targets = list((assets.get("nodes") or {}).items())
        for index, (current_id, item) in enumerate(targets):
            emit(current_id, index, len(targets), "正在处理节点视频")
            video_job = item.get("video_job") if isinstance(item.get("video_job"), dict) else {}
            video_job_incomplete = str(video_job.get("status") or "") in {
                "queued",
                "running",
                "submitting",
                "submission_unknown",
                "blocked",
                "interrupted",
                "failed",
            }
            if item.get("video") and not video_job_incomplete:
                skipped[current_id] = "video already exists"
                emit(current_id, index + 1, len(targets), "节点已有视频，已跳过")
                continue
            if not item.get("poster"):
                skipped[current_id] = "poster is required"
                emit(current_id, index + 1, len(targets), "节点缺少场景图，已跳过")
                continue
            try:
                _generate_node_video(
                    project_dir,
                    current_id,
                    video_submitter,
                    video_waiter,
                    progress_callback=lambda fraction, message, item_id=current_id, done=index: emit(
                        item_id,
                        done,
                        len(targets),
                        message,
                        item_fraction=fraction,
                    ),
                )
                completed.append(current_id)
            except Exception as exc:
                failed[current_id] = str(exc)
            emit(current_id, index + 1, len(targets), "节点视频处理完成")
    current_item = last_item or node_id or common_asset_id or ""
    emit(
        str(current_item),
        len(completed) + len(failed) + len(skipped),
        len(completed) + len(failed) + len(skipped),
        "素材任务完成，部分项目失败" if failed else "素材任务完成",
        final=True,
    )
    return {
        "action": action,
        "node_id": node_id or "",
        "common_asset_id": common_asset_id or "",
        "status": "partial" if failed else "succeeded",
        "completed": completed,
        "failed": failed,
        "skipped": skipped,
    }


def _job_path(project_id: str, job_id: str) -> Path:
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,100}", str(job_id or "")):
        raise ValueError("job_id contains invalid characters")
    return ws.project_dir(project_id) / "logs" / "interactive_asset_jobs" / f"{job_id}.json"


def _write_job(job: dict[str, Any]) -> None:
    _write_json_atomic(_job_path(job["project_id"], job["job_id"]), job)


def read_asset_job(project_id: str, job_id: str) -> dict[str, Any]:
    path = _job_path(project_id, job_id)
    if not path.is_file():
        raise FileNotFoundError(f"asset job not found: {job_id}")
    with _JOB_LOCK:
        job = _read_json(path)
        if job.get("status") in {"queued", "running"} and job_id not in _RUNNING_JOBS.values():
            message = "服务重启后无法恢复该素材任务，请重新提交。"
            job.update({
                "status": "failed",
                "progress": 100,
                "error": message,
                "finished_at": time.time(),
            })
            _write_json_atomic(path, job)
            _fail_asset_state_for_job(project_id, job, message)
    return job


def _job_scope(action: str, node_id: str | None, common_asset_id: str | None) -> tuple[str, str]:
    if action == "auto_pipeline":
        return "project", "*"
    if action == "common":
        return "common", common_asset_id or "*"
    return "node", node_id or "*"


def _jobs_overlap(
    existing: dict[str, Any],
    action: str,
    node_id: str | None,
    common_asset_id: str | None,
) -> bool:
    existing_scope = _job_scope(
        str(existing.get("action") or ""),
        str(existing.get("node_id") or "") or None,
        str(existing.get("common_asset_id") or "") or None,
    )
    requested_scope = _job_scope(action, node_id, common_asset_id)
    if "project" in {existing_scope[0], requested_scope[0]}:
        return True
    if existing_scope[0] != requested_scope[0]:
        return "common" in {existing_scope[0], requested_scope[0]}
    return (
        existing_scope[1] == "*"
        or requested_scope[1] == "*"
        or existing_scope[1] == requested_scope[1]
    )


def _fail_asset_state_for_job(project_id: str, job: dict[str, Any], message: str) -> None:
    project_dir = ws.project_dir(project_id)
    action = str(job.get("action") or "")
    node_id = str(job.get("node_id") or "")
    common_asset_id = str(job.get("common_asset_id") or "")
    if action == "auto_pipeline":
        for child_action in ("common", "batch_images", "batch_videos"):
            _fail_asset_state_for_job(
                project_id,
                {**job, "action": child_action, "node_id": "", "common_asset_id": ""},
                message,
            )
        return
    with _MANIFEST_LOCK:
        assets = ensure_asset_manifest(project_dir)
        if action == "common":
            common = assets.get("common_assets") or {}
            targets = [common_asset_id] if common_asset_id else list(common)
            for asset_id in targets:
                item = common.get(asset_id)
                if isinstance(item, dict) and item.get("status") == "running":
                    item.update({"status": "failed", "error": message})
        else:
            nodes = assets.get("nodes") or {}
            is_image = action in {"node_image", "batch_images"}
            field = "image_job" if is_image else "video_job"
            running_status = "image_running" if is_image else "video_running"
            targets = [node_id] if node_id else list(nodes)
            for current_id in targets:
                item = nodes.get(current_id)
                if not isinstance(item, dict):
                    continue
                stage = item.get(field) if isinstance(item.get(field), dict) else {}
                if item.get("status") == running_status or stage.get("status") in {"queued", "running", "submitting"}:
                    video_can_resume = bool(not is_image and stage.get("task_id") and item.get("poster"))
                    submission_unknown = bool(
                        not is_image
                        and not stage.get("task_id")
                        and stage.get("status") == "submitting"
                        and stage.get("submission_attempt_id")
                        and item.get("poster")
                    )
                    item.update({
                        "status": "image_ready" if video_can_resume or submission_unknown else "failed",
                        "error": (
                            message + " 已提交的视频任务会在重试时继续轮询。"
                            if video_can_resume
                            else message + " 视频提交结果未知，已阻止自动重投。"
                            if submission_unknown
                            else message
                        ),
                        field: {
                            **stage,
                            "status": (
                                "interrupted"
                                if video_can_resume
                                else "submission_unknown"
                                if submission_unknown
                                else "failed"
                            ),
                            "error": message,
                            "finished_at": time.time(),
                        },
                    })
        _write_json_atomic(project_dir / "asset_manifest.json", assets)
        _sync_project_asset_phase(project_dir, assets)


def _reconcile_asset_jobs(project_id: str) -> None:
    jobs_dir = ws.project_dir(project_id) / "logs" / "interactive_asset_jobs"
    if not jobs_dir.is_dir():
        return
    live_ids = set(_RUNNING_JOBS.values())
    for path in jobs_dir.glob("*.json"):
        try:
            job = _read_json(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if job.get("status") not in {"queued", "running"} or job.get("job_id") in live_ids:
            continue
        message = "服务重启后无法恢复该素材任务，请重新提交。"
        job.update({
            "status": "failed",
            "progress": 100,
            "error": message,
            "finished_at": time.time(),
        })
        _write_json_atomic(path, job)
        _fail_asset_state_for_job(project_id, job, message)


def start_asset_job(
    project_id: str,
    action: str,
    node_id: str | None = None,
    common_asset_id: str | None = None,
) -> dict[str, Any]:
    if action not in ASSET_ACTIONS:
        raise ValueError(f"unknown asset action: {action}")
    project_dir = ws.project_dir(project_id)
    if not project_dir.is_dir():
        raise FileNotFoundError(f"project not found: {project_id}")
    _assert_asset_generation_allowed(project_dir)
    if action in {"node_image", "node_video", "node_video_resubmit"} and not node_id:
        raise ValueError(f"{action} requires node_id")
    assets = ensure_asset_manifest(project_dir)
    if node_id and node_id not in (assets.get("nodes") or {}):
        raise ValueError(f"unknown story node: {node_id}")
    if common_asset_id and common_asset_id not in (assets.get("common_assets") or {}):
        raise ValueError(f"unknown common asset: {common_asset_id}")
    key = (project_id, action, node_id or "", common_asset_id or "")
    with _JOB_LOCK:
        _reconcile_asset_jobs(project_id)
        for running_key, running_id in list(_RUNNING_JOBS.items()):
            if running_key[0] != project_id:
                continue
            try:
                running = read_asset_job(project_id, running_id)
            except FileNotFoundError:
                _RUNNING_JOBS.pop(running_key, None)
                continue
            if running.get("status") not in {"queued", "running"}:
                _RUNNING_JOBS.pop(running_key, None)
                continue
            if action == "auto_pipeline" and running.get("action") == "auto_pipeline":
                return dict(running)
            if _jobs_overlap(running, action, node_id, common_asset_id):
                raise RuntimeError(f"asset job already running: {running_id}")
        if action == "auto_pipeline" and _asset_pipeline_complete(project_dir, assets):
            finished_at = time.time()
            job = {
                "schema": "vibefilming.interactive_asset_job.v1",
                "job_id": uuid.uuid4().hex,
                "project_id": project_id,
                "action": action,
                "node_id": "",
                "common_asset_id": "",
                "status": "succeeded",
                "progress": 100,
                "message": "全部素材已完成，无需重复生成",
                "current_item": "",
                "completed_items": 3,
                "total_items": 3,
                "created_at": finished_at,
                "finished_at": finished_at,
                "stages": {
                    name: {"status": "succeeded", "completed": [], "failed": {}, "skipped": {}}
                    for name in ("common", "posters", "videos")
                },
                "result": {"action": action, "status": "succeeded", "no_op": True},
                "error": "",
            }
            _write_job(job)
            return dict(job)
        job = {
            "schema": "vibefilming.interactive_asset_job.v1",
            "job_id": uuid.uuid4().hex,
            "project_id": project_id,
            "action": action,
            "node_id": node_id or "",
            "common_asset_id": common_asset_id or "",
            "status": "queued",
            "progress": 0,
            "message": "素材任务已排队",
            "current_item": "",
            "completed_items": 0,
            "total_items": 0,
            "stages": {},
            "created_at": time.time(),
            "result": None,
            "error": "",
        }
        _RUNNING_JOBS[key] = job["job_id"]
        _write_job(job)

    def worker() -> None:
        def persist_progress(event: dict[str, Any]) -> None:
            with _JOB_LOCK:
                if job.get("status") not in {"queued", "running"}:
                    return
                job.update({
                    "progress": int(event.get("progress") or job.get("progress") or 0),
                    "message": str(event.get("message") or job.get("message") or ""),
                    "current_item": str(event.get("current_item") or ""),
                    "completed_items": int(event.get("completed_items") or 0),
                    "total_items": int(event.get("total_items") or 0),
                })
                if isinstance(event.get("stages"), dict):
                    job["stages"] = event["stages"]
                _write_job(job)

        try:
            with _JOB_LOCK:
                job.update({
                    "status": "running",
                    "progress": 5,
                    "message": "素材任务开始执行",
                    "started_at": time.time(),
                })
                _write_job(job)
            result = run_asset_action(
                project_dir,
                action,
                node_id=node_id,
                common_asset_id=common_asset_id,
                progress_callback=persist_progress,
            )
            result_status = str(result.get("status") or "")
            persisted_status = (
                result_status
                if result_status in {"succeeded", "partial", "failed"}
                else "partial"
                if result.get("failed")
                else "succeeded"
            )
            job.update({
                "status": persisted_status,
                "progress": 100,
                "message": "素材任务完成，部分项目失败" if persisted_status == "partial" else "素材任务完成",
                "result": result,
                "finished_at": time.time(),
            })
        except Exception as exc:
            job.update({
                "status": "failed",
                "progress": 100,
                "message": "素材任务失败",
                "error": str(exc),
                "finished_at": time.time(),
            })
        finally:
            with _JOB_LOCK:
                _write_job(job)
                _RUNNING_JOBS.pop(key, None)

    threading.Thread(target=worker, daemon=True, name=f"asset-{job['job_id'][:8]}").start()
    return dict(job)


def story_canvas_ready(project_id: str) -> bool:
    project_dir = ws.project_path(project_id)
    required_files = (
        "manifest.json",
        "drama_bible.json",
        "story_graph.json",
        "asset_manifest.json",
    )
    if not project_dir.is_dir() or not all(
        (project_dir / filename).is_file() for filename in required_files
    ):
        return False
    try:
        _read_json(project_dir / "manifest.json")
        bible = _read_json(project_dir / "drama_bible.json")
        story = _read_json(project_dir / "story_graph.json")
        _read_json(project_dir / "asset_manifest.json")
        sections = _public_bible_sections(bible, story)
        nodes = story.get("nodes")
        if not isinstance(nodes, dict) or not nodes or story.get("start_node") not in nodes:
            return False
        if not sections["characters"] or not sections["locations"] or not _description(bible.get("visual_style")):
            return False
        return all(
            isinstance(node, dict) and _safe_duration(node.get("duration"), 0) > 0
            for node in nodes.values()
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def render_story_canvas_loading(
    project_id: str,
    job_id: str,
    job: dict[str, Any],
) -> str:
    encoded_job_id = quote(job_id, safe="")
    encoded_project_id = quote(project_id, safe="")
    expected_project_json = json.dumps(project_id, ensure_ascii=False).replace("</", "<\\/")
    initial_job_json = json.dumps(job, ensure_ascii=False).replace("</", "<\\/")
    template = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>正在生成剧情画布</title>
  <style>
    :root {
      --bg: #f4f5f6;
      --surface: #ffffff;
      --soft: #f8f9fa;
      --line: #dfe3e7;
      --line-strong: #c8ced5;
      --text: #202326;
      --muted: #747b83;
      --cyan: #1699b8;
      --orange: #e96f3d;
      --green: #16865b;
      --red: #bc3e3e;
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; }
    body { background: var(--bg); color: var(--text); font-family: ui-sans-serif, system-ui, "PingFang SC", sans-serif; letter-spacing: 0; }
    button { font: inherit; letter-spacing: 0; cursor: pointer; }
    .topbar {
      height: 58px; display: flex; align-items: center; gap: 18px; padding: 0 16px;
      border-bottom: 1px solid var(--line); background: var(--surface);
    }
    .brand { min-width: 224px; }
    .brand strong { display: block; font-size: 14px; }
    .brand span { display: block; margin-top: 2px; color: var(--muted); font-size: 11px; }
    .progress-copy { flex: 1; min-width: 180px; }
    .progress-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; font-size: 12px; }
    .progress-row span { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .progress-meta { flex: none; display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 11px; }
    .progress-track { position: relative; height: 5px; margin-top: 7px; border-radius: 3px; overflow: hidden; background: #e8ebee; }
    .progress-bar { width: 0; height: 100%; background: var(--cyan); transition: width .28s ease; }
    .progress-track.stage-active::after { content: ""; position: absolute; top: 0; bottom: 0; width: 18%; background: rgba(255,255,255,.58); animation: activity 1.25s ease-in-out infinite; }
    .status-pill { flex: none; min-width: 72px; padding: 6px 9px; border: 1px solid var(--line); border-radius: 6px; color: #087a94; background: #eff9fb; text-align: center; font-size: 11px; font-weight: 750; }
    .workspace { height: calc(100vh - 58px); display: grid; grid-template-columns: 258px minmax(0, 1fr) 286px; }
    .sidebar, .activity { min-width: 0; overflow: auto; background: var(--surface); }
    .sidebar { border-right: 1px solid var(--line); }
    .activity { border-left: 1px solid var(--line); }
    .side-section { padding: 15px 14px; border-bottom: 1px solid var(--line); }
    .section-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 11px; }
    .section-head h2 { margin: 0; font-size: 13px; }
    .section-head span { color: var(--muted); font-size: 11px; }
    .setting-row { display: grid; grid-template-columns: 38px minmax(0, 1fr); gap: 9px; padding: 9px 0; border-top: 1px solid #edf0f2; }
    .setting-row:first-of-type { border-top: 0; }
    .setting-preview { width: 38px; height: 38px; border: 1px solid var(--line); border-radius: 5px; background: #edf0f2; animation: pulse 1.4s ease-in-out infinite; }
    .setting-copy b { display: block; font-size: 12px; }
    .setting-copy small { display: block; margin-top: 5px; color: var(--muted); font-size: 10px; line-height: 1.35; }
    .canvas { position: relative; overflow: auto; background-color: #f6f7f8; background-image: radial-gradient(#cfd5da 1px, transparent 1px); background-size: 18px 18px; }
    .canvas-head { position: sticky; top: 12px; z-index: 5; width: max-content; margin: 12px auto 0; padding: 8px 11px; border: 1px solid var(--line); border-radius: 6px; background: rgba(255,255,255,.94); color: var(--muted); font-size: 11px; }
    .tree { position: relative; width: 1050px; height: 650px; margin: 0 auto; }
    .tree svg { position: absolute; inset: 0; width: 100%; height: 100%; }
    .tree path { fill: none; stroke: #a9cfd8; stroke-width: 2; stroke-dasharray: 5 5; }
    .node { position: absolute; width: 216px; height: 154px; padding: 10px; border: 1px solid var(--line); border-radius: 7px; background: var(--surface); box-shadow: 0 7px 20px rgba(32,35,38,.06); }
    .node.opening { left: 70px; top: 230px; }
    .node.branch-a { left: 410px; top: 105px; }
    .node.branch-b { left: 410px; top: 360px; }
    .node.end-a { left: 760px; top: 72px; }
    .node.end-b { left: 760px; top: 393px; }
    .node-title { display: flex; justify-content: space-between; gap: 8px; font-size: 11px; font-weight: 750; }
    .node-title span:last-child { color: var(--muted); font-weight: 500; }
    .node-media { height: 82px; margin-top: 8px; border: 1px solid #e5e8eb; border-radius: 4px; background: #edf0f2; animation: pulse 1.4s ease-in-out infinite; }
    .node-status { margin-top: 8px; color: var(--muted); font-size: 10px; }
    .activity h2 { margin: 0; font-size: 13px; }
    .stage-list, .event-list { list-style: none; margin: 0; padding: 0; }
    .stage-item { display: grid; grid-template-columns: 8px minmax(0, 1fr); gap: 9px; padding: 10px 0; border-top: 1px solid #edf0f2; }
    .stage-item:first-child { border-top: 0; }
    .stage-dot { width: 8px; height: 8px; margin-top: 4px; border-radius: 50%; background: #cfd5da; }
    .stage-item.running .stage-dot { background: var(--cyan); animation: pulse .9s ease-in-out infinite; }
    .stage-item.done .stage-dot { background: var(--green); }
    .stage-item.failed .stage-dot { background: var(--red); }
    .stage-item b { display: block; font-size: 11px; }
    .stage-item small { display: block; margin-top: 4px; color: var(--muted); font-size: 10px; line-height: 1.4; }
    .event { padding: 7px 0; border-top: 1px solid #edf0f2; color: var(--muted); font-size: 10px; line-height: 1.45; }
    .event:first-child { border-top: 0; }
    .error-box { display: none; margin: 14px; padding: 12px; border: 1px solid #e9b7b7; border-radius: 6px; background: #fff6f6; color: #8f2e2e; font-size: 11px; line-height: 1.55; }
    .error-box.visible { display: block; }
    .error-actions { display: flex; gap: 7px; margin-top: 10px; }
    .error-actions button, .error-actions a { min-height: 30px; display: inline-flex; align-items: center; padding: 0 9px; border: 1px solid #d7a2a2; border-radius: 5px; background: #fff; color: #7e2929; text-decoration: none; font-size: 10px; font-weight: 700; }
    @keyframes pulse { 0%, 100% { opacity: .48; } 50% { opacity: 1; } }
    @keyframes activity { from { left: -20%; } to { left: 102%; } }
    @media (prefers-reduced-motion: reduce) {
      .progress-track.stage-active::after, .setting-preview, .node-media, .stage-item.running .stage-dot { animation: none; }
    }
    @media (max-width: 980px) {
      .workspace { grid-template-columns: 220px minmax(0, 1fr); }
      .activity { display: none; }
    }
    @media (max-width: 680px) {
      .topbar { height: auto; min-height: 72px; flex-wrap: wrap; padding: 10px 12px; }
      .brand { min-width: 160px; }
      .progress-copy { order: 3; flex-basis: 100%; }
      .workspace { height: calc(100vh - 102px); grid-template-columns: minmax(0, 1fr); }
      .sidebar { display: none; }
      .tree { margin-left: 0; }
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <strong>正在生成剧情画布</strong>
      <span id="project-label">__PROJECT_LABEL__</span>
    </div>
    <div class="progress-copy">
      <div class="progress-row"><span id="message">正在理解你的创作意图</span><div class="progress-meta"><span id="elapsed">已用时 00:00</span><b id="percent">0%</b></div></div>
      <div id="progress-track" class="progress-track"><div id="progress" class="progress-bar"></div></div>
    </div>
    <div id="status" class="status-pill">排队中</div>
  </header>
  <main class="workspace">
    <aside class="sidebar">
      <section class="side-section">
        <div class="section-head"><h2>公共设定</h2><span>生成剧本后确认</span></div>
        <div class="setting-row"><div class="setting-preview"></div><div class="setting-copy"><b>角色设定</b><small>身份、造型与服装连续性</small></div></div>
        <div class="setting-row"><div class="setting-preview"></div><div class="setting-copy"><b>场景设定</b><small>空间、光线与关键陈设</small></div></div>
        <div class="setting-row"><div class="setting-preview"></div><div class="setting-copy"><b>关键道具</b><small>轮廓、材质与识别细节</small></div></div>
        <div class="setting-row"><div class="setting-preview"></div><div class="setting-copy"><b>视觉风格</b><small>统一色彩和镜头质感</small></div></div>
      </section>
      <section class="side-section">
        <div class="section-head"><h2>生成顺序</h2><span>保持连续性</span></div>
        <div class="setting-copy"><small>先完成公共素材设定，再为每个剧情节点分别生成场景图与视频。</small></div>
      </section>
    </aside>
    <section class="canvas" aria-label="剧情树加载中">
      <div class="canvas-head">剧情节点和分支正在生成，完成后可在画布中逐段制作素材</div>
      <div class="tree">
        <svg viewBox="0 0 1050 650" aria-hidden="true">
          <path d="M286 307 C350 307 345 182 410 182"></path>
          <path d="M286 307 C350 307 345 437 410 437"></path>
          <path d="M626 182 C690 182 695 149 760 149"></path>
          <path d="M626 437 C690 437 695 470 760 470"></path>
        </svg>
        <article class="node opening"><div class="node-title"><span>开场节点</span><span>生成中</span></div><div class="node-media"></div><div class="node-status">理解人物、冲突与目标</div></article>
        <article class="node branch-a"><div class="node-title"><span>剧情分支 A</span><span>等待</span></div><div class="node-media"></div><div class="node-status">选择将连接到下一段剧情</div></article>
        <article class="node branch-b"><div class="node-title"><span>剧情分支 B</span><span>等待</span></div><div class="node-media"></div><div class="node-status">选择将改变变量与结局</div></article>
        <article class="node end-a"><div class="node-title"><span>结局节点</span><span>等待</span></div><div class="node-media"></div><div class="node-status">检查路径完整性</div></article>
        <article class="node end-b"><div class="node-title"><span>结局节点</span><span>等待</span></div><div class="node-media"></div><div class="node-status">检查分支可达性</div></article>
      </div>
    </section>
    <aside class="activity">
      <section class="side-section"><div class="section-head"><h2>生成阶段</h2><span id="stage-count">0 / 6</span></div><ul id="stages" class="stage-list"></ul></section>
      <section class="side-section"><div class="section-head"><h2>任务日志</h2><span>自动更新</span></div><ul id="events" class="event-list"></ul></section>
      <div id="error" class="error-box"><strong>画布生成未完成</strong><div id="error-message"></div><div class="error-actions"><button id="retry" type="button">重新检查</button><a href="/">返回创作首页</a></div></div>
    </aside>
  </main>
  <script>
    const expectedProjectId = __EXPECTED_PROJECT_ID__;
    const initialJob = __INITIAL_JOB__;
    const jobUrl = "/api/jobs/__JOB_ID__";
    const fullCanvasUrl = "/project/__PROJECT_ID__/story_canvas.html";
    const stageOrder = ["project", "template", "codex", "playtest", "canvas", "assets"];
    const stageLabels = {
      project: "创建项目", template: "锁定互动剧模板", codex: "生成树状分支剧本",
      playtest: "检查分支与结局", canvas: "组装剧情画布", assets: "准备素材工作流"
    };
    let pollTimer = 0;
    let networkFailures = 0;
    let currentJob = initialJob;
    let activeStageKey = "";
    let activeStageStartedAt = Date.now();

    function updateElapsedTime() {
      const nextStage = stageOrder.find(key => currentJob.stages?.[key]?.status === "running") || "";
      if (nextStage !== activeStageKey) {
        activeStageKey = nextStage;
        activeStageStartedAt = Date.now();
      }
      const elapsedSeconds = Math.max(0, Math.floor((Date.now() - activeStageStartedAt) / 1000));
      const minutes = String(Math.floor(elapsedSeconds / 60)).padStart(2, "0");
      const seconds = String(elapsedSeconds % 60).padStart(2, "0");
      const prefix = activeStageKey ? stageLabels[activeStageKey] : "已用时";
      document.getElementById("elapsed").textContent = `${prefix} ${minutes}:${seconds}`;
    }
    const elapsedTimer = window.setInterval(updateElapsedTime, 1000);

    function stageProgress(job) {
      if (Number.isFinite(Number(job.progress))) return Math.max(0, Math.min(100, Number(job.progress)));
      const done = stageOrder.filter(key => job.stages?.[key]?.status === "done").length;
      return Math.round(done / stageOrder.length * 100);
    }
    function latestMessage(job) {
      const latestEvent = (job.events || []).at(-1);
      if (latestEvent?.message) return latestEvent.message;
      const active = stageOrder.map(key => job.stages?.[key]).find(stage => stage?.status === "running");
      return active?.message || (job.status === "queued" ? "任务已排队，正在启动" : "正在生成剧情结构");
    }
    function setFailure(message) {
      window.clearInterval(elapsedTimer);
      document.getElementById("status").textContent = "需要处理";
      document.getElementById("status").style.color = "var(--red)";
      document.getElementById("error-message").textContent = message || "生成失败，请检查任务日志后重试。";
      document.getElementById("error").classList.add("visible");
    }
    function renderJob(job) {
      if (job.project_id && job.project_id !== expectedProjectId) {
        setFailure("任务与当前项目不匹配，已停止读取任务状态。");
        return false;
      }
      currentJob = job;
      updateElapsedTime();
      const progress = stageProgress(job);
      document.getElementById("percent").textContent = `${progress}%`;
      document.getElementById("progress").style.width = `${progress}%`;
      document.getElementById("progress-track").classList.toggle("stage-active", job.status === "running");
      document.getElementById("message").textContent = latestMessage(job);
      const statusLabels = {queued: "排队中", running: "生成中", succeeded: "已完成", failed: "生成失败"};
      document.getElementById("status").textContent = statusLabels[job.status] || job.status || "生成中";
      const done = stageOrder.filter(key => job.stages?.[key]?.status === "done").length;
      document.getElementById("stage-count").textContent = `${done} / ${stageOrder.length}`;
      document.getElementById("stages").replaceChildren(...stageOrder.map(key => {
        const state = job.stages?.[key] || {};
        const item = document.createElement("li");
        item.className = `stage-item ${state.status || "pending"}`;
        const dot = document.createElement("span"); dot.className = "stage-dot";
        const copy = document.createElement("div");
        const title = document.createElement("b"); title.textContent = stageLabels[key];
        const detail = document.createElement("small"); detail.textContent = state.message || "等待开始";
        copy.append(title, detail); item.append(dot, copy); return item;
      }));
      const events = (job.events || []).slice(-8).reverse();
      document.getElementById("events").replaceChildren(...(events.length ? events : [{at: "", message: "任务已创建"}]).map(event => {
        const item = document.createElement("li"); item.className = "event";
        item.textContent = [event.at, event.message].filter(Boolean).join(" · "); return item;
      }));
      if (job.status === "failed") {
        setFailure(job.error);
        return false;
      }
      if (job.status === "succeeded") {
        window.clearInterval(elapsedTimer);
        window.location.replace(fullCanvasUrl);
        return false;
      }
      return true;
    }
    async function poll() {
      window.clearTimeout(pollTimer);
      try {
        const response = await fetch(`${jobUrl}?ts=${Date.now()}`, {cache: "no-store"});
        const job = await response.json();
        if (!response.ok) throw new Error(job.error || "无法读取生成任务");
        networkFailures = 0;
        if (renderJob(job)) pollTimer = window.setTimeout(poll, 1200);
      } catch (error) {
        networkFailures += 1;
        if (networkFailures <= 3) {
          document.getElementById("status").textContent = "重试中";
          document.getElementById("message").textContent = `连接暂时中断，正在第 ${networkFailures} 次重试`;
          pollTimer = window.setTimeout(poll, networkFailures * 1200);
          return;
        }
        setFailure(error.message || String(error));
      }
    }
    document.getElementById("retry").addEventListener("click", () => {
      document.getElementById("error").classList.remove("visible");
      poll();
    });
    if (renderJob(initialJob)) pollTimer = window.setTimeout(poll, 500);
  </script>
</body>
</html>"""
    return (
        template.replace("__PROJECT_LABEL__", escape(project_id))
        .replace("__EXPECTED_PROJECT_ID__", expected_project_json)
        .replace("__INITIAL_JOB__", initial_job_json)
        .replace("__JOB_ID__", encoded_job_id)
        .replace("__PROJECT_ID__", encoded_project_id)
    )


def render_story_canvas(project_id: str) -> str:
    project_dir = ws.project_dir(project_id)
    if not project_dir.is_dir():
        raise FileNotFoundError(f"project not found: {project_id}")
    payload = build_canvas_payload(project_dir, project_id=project_id)
    payload_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    encoded_project = quote(project_id, safe="")
    project_id_json = json.dumps(project_id, ensure_ascii=False).replace("</", "<\\/")
    title = escape(str(payload["project"]["title"]))
    template = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>__TITLE__ · 剧情制作画布</title>
  <style>
    :root {
      --bg: #f4f5f6;
      --surface: #ffffff;
      --surface-soft: #f8f9fa;
      --line: #dfe3e7;
      --line-strong: #c8ced5;
      --text: #202326;
      --muted: #747b83;
      --cyan: #19a7c8;
      --orange: #ed7543;
      --green: #16865b;
      --red: #c74343;
      --yellow: #9a6a08;
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; }
    body { background: var(--bg); color: var(--text); font-family: ui-sans-serif, system-ui, "PingFang SC", sans-serif; }
    button, input, textarea { font: inherit; letter-spacing: 0; }
    button { cursor: pointer; }
    .topbar {
      height: 58px;
      display: flex;
      align-items: center;
      gap: 16px;
      padding: 0 16px;
      border-bottom: 1px solid var(--line);
      background: var(--surface);
      position: relative;
      z-index: 20;
    }
    .brand { min-width: 220px; }
    .brand strong { display: block; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 14px; }
    .brand span { color: var(--muted); font-size: 11px; }
    .summary { display: flex; align-items: center; gap: 12px; color: var(--muted); font-size: 12px; white-space: nowrap; }
    .summary b { color: var(--text); font-weight: 700; }
    .toolbar { margin-left: auto; display: flex; gap: 8px; align-items: center; }
    .command {
      min-height: 34px;
      padding: 0 11px;
      border: 1px solid var(--line-strong);
      border-radius: 6px;
      background: var(--surface);
      color: var(--text);
      font-size: 12px;
      font-weight: 650;
    }
    .command:hover { border-color: var(--cyan); color: #087a94; }
    .command.primary { border-color: #22272b; background: #22272b; color: #fff; }
    .command:disabled { cursor: wait; opacity: .5; }
    .workspace { height: calc(100vh - 58px); display: grid; grid-template-columns: 258px minmax(0, 1fr); }
    .sidebar { min-width: 0; overflow: auto; border-right: 1px solid var(--line); background: var(--surface); }
    .side-section { padding: 15px 14px; border-bottom: 1px solid var(--line); }
    .section-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; }
    .section-head h2 { margin: 0; font-size: 13px; }
    .section-head span { color: var(--muted); font-size: 11px; }
    .setting { padding: 8px 0; border-top: 1px solid #edf0f2; }
    .setting:first-of-type { border-top: 0; }
    .setting label { display: block; color: var(--muted); font-size: 10px; font-weight: 700; margin-bottom: 4px; }
    .setting p { margin: 0; font-size: 12px; line-height: 1.45; max-height: 56px; overflow: hidden; }
    .asset-row { display: grid; grid-template-columns: 38px minmax(0, 1fr) 28px; gap: 8px; align-items: center; padding: 7px 0; border-top: 1px solid #edf0f2; }
    .asset-thumb { width: 38px; height: 38px; object-fit: cover; border: 1px solid var(--line); border-radius: 4px; background: #eef1f3; }
    .asset-meta { min-width: 0; }
    .asset-meta strong { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11px; }
    .asset-meta span { color: var(--muted); font-size: 10px; }
    .mini-action { width: 28px; height: 28px; border: 1px solid var(--line); border-radius: 4px; background: #fff; font-weight: 800; }
    .asset-row-spinner { width: 28px; height: 28px; display: grid; place-items: center; }
    .outline { display: grid; gap: 2px; }
    .outline button { display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; gap: 6px; align-items: center; width: 100%; min-height: 31px; border: 0; background: transparent; border-radius: 4px; text-align: left; color: var(--text); font-size: 11px; }
    .outline button:hover, .outline button.active { background: #eef6f8; }
    .outline .index { color: var(--muted); text-align: right; }
    .outline .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .viewport { position: relative; overflow: hidden; cursor: grab; background-color: #f7f8f9; background-image: radial-gradient(#d6dbe0 1px, transparent 1px); background-size: 20px 20px; }
    .viewport.dragging { cursor: grabbing; user-select: none; }
    .stage { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
    #edges { position: absolute; left: 0; top: 0; overflow: visible; pointer-events: none; z-index: 1; }
    #nodes { position: absolute; left: 0; top: 0; z-index: 2; }
    .story-node { position: absolute; width: 264px; height: 238px; display: grid; grid-template-rows: 28px 136px 1fr; border: 1px solid var(--line-strong); border-radius: 7px; background: var(--surface); box-shadow: 0 5px 16px rgba(30,40,50,.08); overflow: hidden; transition: border-color .15s, box-shadow .15s; }
    .story-node:hover, .story-node.active { border-color: var(--orange); box-shadow: 0 7px 22px rgba(30,40,50,.13); }
    .node-head { display: flex; align-items: center; gap: 6px; padding: 0 9px; border-bottom: 1px solid #edf0f2; font-size: 11px; font-weight: 750; }
    .node-head strong { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .node-head .node-index { color: var(--muted); }
    .node-head .status { margin-left: auto; }
    .node-media { position: relative; overflow: hidden; background: #edf0f2; }
    .node-media img, .node-media video { width: 100%; height: 100%; display: block; object-fit: cover; }
    .placeholder { width: 100%; height: 100%; display: grid; place-items: center; color: #9aa1a8; font-size: 11px; }
    .asset-state-overlay { position: absolute; left: 8px; right: 8px; bottom: 8px; min-height: 30px; display: flex; align-items: center; justify-content: center; gap: 7px; padding: 5px 8px; border: 1px solid rgba(255,255,255,.3); border-radius: 5px; background: rgba(28,33,37,.78); color: #fff; font-size: 10px; font-weight: 700; }
    .asset-state-overlay.waiting:not(.has-preview), .asset-state-overlay.image_running:not(.has-preview) { inset: 0; border: 0; border-radius: 0; background: rgba(238,241,243,.92); color: #626a72; }
    .asset-state-overlay.failed { background: rgba(137,38,38,.9); }
    .asset-state-overlay.submission_unknown { background: rgba(122,82,8,.91); }
    .asset-state-spinner { width: 14px; height: 14px; flex: 0 0 14px; border: 2px solid currentColor; border-right-color: transparent; border-radius: 50%; animation: spin .8s linear infinite; }
    .asset-state-retry { min-height: 23px; margin-left: auto; padding: 0 7px; border: 1px solid rgba(255,255,255,.65); border-radius: 4px; background: transparent; color: #fff; font-size: 9px; font-weight: 750; }
    .asset-state-retry:disabled { cursor: not-allowed; opacity: .55; }
    .node-body { padding: 8px 9px; min-width: 0; }
    .node-body p { margin: 0; color: var(--muted); font-size: 10px; line-height: 1.4; max-height: 29px; overflow: hidden; }
    .node-foot { display: flex; align-items: center; justify-content: space-between; margin-top: 6px; font-size: 10px; color: var(--muted); }
    .status { display: inline-flex; align-items: center; gap: 4px; font-size: 9px; color: var(--muted); }
    .status::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: #9aa1a8; }
    .status.done::before, .status.image_ready::before, .status.awaiting_video::before { background: var(--green); }
    .status.running::before, .status.image_running::before, .status.video_running::before { background: var(--cyan); }
    .status.interrupted::before, .status.submission_unknown::before { background: var(--yellow); }
    .status.failed::before { background: var(--red); }
    .edge { fill: none; stroke: var(--cyan); stroke-width: 1.6; }
    .edge-label { fill: #4f6970; font-size: 10px; paint-order: stroke; stroke: #f7f8f9; stroke-width: 5px; stroke-linejoin: round; }
    .zoom-controls { position: absolute; right: 14px; bottom: 14px; z-index: 8; display: grid; grid-template-columns: repeat(3, 34px); border: 1px solid var(--line); border-radius: 6px; overflow: hidden; box-shadow: 0 4px 14px rgba(30,40,50,.1); }
    .zoom-controls button { width: 34px; height: 32px; border: 0; border-right: 1px solid var(--line); background: #fff; font-size: 17px; }
    .zoom-controls button:last-child { border-right: 0; }
    .job-banner { position: absolute; left: 14px; bottom: 14px; z-index: 8; max-width: min(520px, calc(100% - 160px)); min-height: 34px; display: none; align-items: center; padding: 8px 11px; border: 1px solid var(--line); border-radius: 6px; background: #fff; box-shadow: 0 4px 14px rgba(30,40,50,.1); color: var(--muted); font-size: 11px; }
    .job-banner.visible { display: flex; }
    .drawer { position: fixed; top: 58px; right: 0; bottom: 0; width: min(390px, 100vw); z-index: 30; display: grid; grid-template-rows: auto minmax(0, 1fr); border-left: 1px solid var(--line); background: var(--surface); box-shadow: -14px 0 38px rgba(30,40,50,.13); transform: translateX(101%); transition: transform .2s ease; }
    .drawer.open { transform: translateX(0); }
    .drawer-head { display: grid; grid-template-columns: minmax(0, 1fr) 32px; gap: 10px; padding: 14px; border-bottom: 1px solid var(--line); }
    .drawer-head h2 { margin: 0 0 4px; font-size: 15px; }
    .drawer-head p { margin: 0; color: var(--muted); font-size: 11px; }
    .close { width: 32px; height: 32px; border: 0; background: transparent; font-size: 21px; }
    .drawer-body { overflow: auto; padding: 14px; }
    .drawer-media { width: 100%; aspect-ratio: 16/9; display: block; object-fit: cover; border: 1px solid var(--line); border-radius: 6px; background: #eef1f3; }
    .drawer-stage-status { min-height: 34px; display: flex; align-items: center; gap: 8px; margin-bottom: 10px; padding: 7px 9px; border: 1px solid var(--line); border-radius: 5px; background: var(--surface-soft); color: var(--muted); font-size: 11px; font-weight: 700; }
    .drawer-stage-status.failed { border-color: #e3b7b7; color: var(--red); background: #fff7f7; }
    .drawer-stage-status.submission_unknown { border-color: #dfc88f; color: var(--yellow); background: #fffaf0; }
    .drawer-section { padding: 13px 0; border-bottom: 1px solid var(--line); }
    .drawer-section h3 { margin: 0 0 8px; font-size: 11px; }
    .drawer-section p { margin: 0; color: #4f555b; font-size: 11px; line-height: 1.55; white-space: pre-wrap; }
    .choice-row { padding: 7px 0; border-top: 1px solid #edf0f2; font-size: 11px; }
    .choice-row small { display: block; margin-top: 3px; color: var(--muted); }
    .prompt { width: 100%; min-height: 92px; resize: vertical; border: 1px solid var(--line); border-radius: 5px; padding: 8px; color: #4f555b; background: var(--surface-soft); font: 10px/1.5 ui-monospace, monospace; }
    .reference-groups { display: grid; gap: 10px; }
    .reference-group { margin: 0; padding: 0; border: 0; }
    .reference-group legend { margin-bottom: 5px; color: var(--muted); font-size: 10px; font-weight: 700; }
    .reference-option { display: grid; grid-template-columns: 16px minmax(0, 1fr) auto; gap: 7px; align-items: center; min-height: 30px; border-top: 1px solid #edf0f2; font-size: 11px; }
    .reference-option input { width: 14px; height: 14px; margin: 0; accent-color: var(--cyan); }
    .reference-option small { color: var(--muted); font-size: 9px; }
    .save-config { width: 100%; margin-top: 10px; }
    .drawer-actions { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; }
    .error { margin-top: 8px; color: var(--red); font-size: 10px; line-height: 1.45; }
    @keyframes spin { to { transform: rotate(360deg); } }
    @media (prefers-reduced-motion: reduce) {
      .asset-state-spinner { animation: none; }
    }
    @media (max-width: 820px) {
      .summary { display: none; }
      .workspace { grid-template-columns: 1fr; }
      .sidebar { display: none; }
      .toolbar .command:not(.primary):not([data-action="auto_pipeline"]) { display: none; }
      .brand { min-width: 0; }
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand"><strong id="project-title">__TITLE__</strong><span>互动剧制作画布</span></div>
    <div id="summary" class="summary"></div>
    <div class="toolbar">
      <button class="command" data-action="auto_pipeline">生成全部素材</button>
      <button id="refresh" class="command">刷新</button>
      <button id="play" class="command primary">试玩</button>
    </div>
  </header>
  <div class="workspace">
    <aside class="sidebar">
      <section class="side-section">
        <div class="section-head"><h2>公共设定</h2><span id="common-count"></span></div>
        <div id="settings"></div>
        <div id="common-assets"></div>
      </section>
      <section class="side-section">
        <div class="section-head"><h2>剧情节点</h2><span id="node-count"></span></div>
        <nav id="outline" class="outline"></nav>
      </section>
    </aside>
    <main id="viewport" class="viewport">
      <div id="stage" class="stage">
        <svg id="edges"></svg>
        <div id="nodes"></div>
      </div>
      <div class="zoom-controls">
        <button id="zoom-out" title="缩小" aria-label="缩小">−</button>
        <button id="fit" title="适合画布" aria-label="适合画布">⊙</button>
        <button id="zoom-in" title="放大" aria-label="放大">+</button>
      </div>
      <div id="job-banner" class="job-banner"></div>
    </main>
  </div>
  <aside id="drawer" class="drawer" aria-hidden="true">
    <div class="drawer-head"><div><h2 id="drawer-title"></h2><p id="drawer-subtitle"></p></div><button id="close" class="close" title="关闭" aria-label="关闭">×</button></div>
    <div id="drawer-body" class="drawer-body"></div>
  </aside>
  <script id="initial-data" type="application/json">__PAYLOAD__</script>
  <script>
    const projectId = __PROJECT_ID_JSON__;
    const payloadUrl = "/api/projects/__PROJECT_PATH_ID__/story-canvas";
    const jobsUrl = "/api/projects/__PROJECT_PATH_ID__/asset-jobs";
    let data = JSON.parse(document.getElementById("initial-data").textContent);
    let positions = new Map();
    let selectedId = "";
    let drawerDirty = false;
    let view = {x: 34, y: 34, scale: 1};
    let drag = null;
    const pollingJobs = new Set();
    const $ = id => document.getElementById(id);

    function esc(value) {
      return String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
    }
    function status(value) { return String(value || "pending").replace(/[^a-zA-Z0-9_-]/g, "_"); }
    function media(item, className) {
      if (item.video_url) return `<video class="${className}" src="${esc(item.video_url)}" controls preload="metadata"></video>`;
      if (item.poster_url || item.image_url) return `<img class="${className}" src="${esc(item.poster_url || item.image_url)}" alt="">`;
      return `<div class="${className} placeholder"></div>`;
    }
    function displayState(asset) {
      return asset?.display_state || {key:"waiting", label:"等待生成", busy:false, retry_action:""};
    }
    function spinner() {
      return `<span class="asset-state-spinner" aria-hidden="true"></span>`;
    }
    function autoPipelineActive() {
      return (data.active_jobs || []).some(job => job.action === "auto_pipeline" && ["queued", "running"].includes(job.status));
    }
    function assetStateOverlay(asset, nodeId) {
      const state = displayState(asset);
      if (state.key === "done") return "";
      const pipelineActive = autoPipelineActive();
      const retry = state.key === "failed" && state.retry_action
        ? `<button class="asset-state-retry" data-node-retry="${esc(nodeId)}" data-retry-action="${esc(state.retry_action)}" ${pipelineActive ? "disabled" : ""} title="${pipelineActive ? "自动生成进行中" : "重试当前素材"}">重试</button>`
        : "";
      const previewClass = asset.poster_url || asset.video_url ? "has-preview" : "";
      return `<div class="asset-state-overlay ${status(state.key)} ${previewClass}">${state.busy ? spinner() : ""}<span>${esc(state.label)}</span>${retry}</div>`;
    }
    function setting(label, value) {
      if (!value || (typeof value === "object" && !Object.keys(value).length)) return "";
      const text = typeof value === "string" ? value : Object.entries(value).map(([k,v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n");
      return `<div class="setting"><label>${esc(label)}</label><p>${esc(text)}</p></div>`;
    }
    function renderSidebar() {
      const s = data.public_settings || {};
      $("settings").innerHTML = setting("故事梗概", s.logline) + setting("主题", s.theme) + setting("视觉风格", s.visual_style);
      $("common-count").textContent = `${data.readiness.common_done}/${data.readiness.common_total}`;
      $("common-assets").innerHTML = (data.common_assets || []).map(item => {
        const state = displayState(item);
        return `
        <div class="asset-row">
          ${item.image_url ? `<img class="asset-thumb" src="${esc(item.image_url)}" alt="">` : `<div class="asset-thumb placeholder">${esc(item.kind.slice(0,1).toUpperCase())}</div>`}
          <div class="asset-meta"><strong>${esc(item.title)}</strong><span class="status ${status(state.key)}">${esc(item.kind)} · ${esc(state.label)}</span></div>
          ${state.busy ? `<span class="asset-row-spinner" title="${esc(state.label)}">${spinner()}</span>` : `<button class="mini-action" data-common="${esc(item.id)}" title="生成或重试" aria-label="生成或重试">↻</button>`}
        </div>`;
      }).join("");
      $("node-count").textContent = `${data.nodes.length} 场`;
      $("outline").innerHTML = data.nodes.map((node, index) => `
        <button data-goto="${esc(node.id)}" class="${node.id === selectedId ? "active" : ""}">
          <span class="index">${index + 1}</span><span class="name">${esc(node.title)}</span><span class="status ${status(displayState(node.asset).key)}" title="${esc(displayState(node.asset).label)}"></span>
        </button>`).join("");
      document.querySelectorAll("[data-common]").forEach(btn => btn.onclick = () => runAction("common", "", btn.dataset.common));
      document.querySelectorAll("[data-goto]").forEach(btn => btn.onclick = () => focusNode(btn.dataset.goto));
    }
    function buildPositions() {
      positions = new Map();
      const levels = new Map();
      data.nodes.forEach(node => {
        if (!levels.has(node.depth)) levels.set(node.depth, []);
        levels.get(node.depth).push(node);
      });
      const maxRows = Math.max(1, ...Array.from(levels.values()).map(items => items.length));
      for (const [depth, items] of levels.entries()) {
        items.sort((a,b) => a.order - b.order);
        const offset = (maxRows - items.length) * 128;
        items.forEach((node, index) => positions.set(node.id, {x: 70 + depth * 350, y: 60 + offset + index * 256}));
      }
      const maxDepth = Math.max(0, ...data.nodes.map(node => node.depth));
      return {width: 180 + (maxDepth + 1) * 350, height: 140 + maxRows * 256};
    }
    function renderGraph() {
      const size = buildPositions();
      $("stage").style.width = `${size.width}px`;
      $("stage").style.height = `${size.height}px`;
      $("nodes").innerHTML = data.nodes.map((node, index) => {
        const p = positions.get(node.id);
        const state = displayState(node.asset);
        return `<article class="story-node ${node.id === selectedId ? "active" : ""}" data-node="${esc(node.id)}" style="left:${p.x}px;top:${p.y}px">
          <div class="node-head"><span class="node-index">${index + 1}</span><strong>${esc(node.title)}</strong><span class="status ${status(state.key)}">${esc(state.label)}</span></div>
          <div class="node-media">${media(node.asset, "")}${assetStateOverlay(node.asset, node.id)}</div>
          <div class="node-body"><p>${esc(node.subtitle)}</p><div class="node-foot"><span>${esc(node.duration)}s · ${esc(node.mood)}</span><span>${node.ending ? "结局" : `${node.choices.length} 选择`}</span></div></div>
        </article>`;
      }).join("");
      document.querySelectorAll("[data-node-retry]").forEach(btn => btn.onclick = event => {
        event.stopPropagation();
        runAction(btn.dataset.retryAction, btn.dataset.nodeRetry);
      });
      document.querySelectorAll("[data-node]").forEach(card => card.onclick = event => {
        if (event.target.closest("[data-node-retry]")) return;
        event.stopPropagation(); openDrawer(card.dataset.node);
      });
      drawEdges(size);
      applyView();
    }
    function drawEdges(size) {
      const svg = $("edges");
      svg.setAttribute("width", size.width); svg.setAttribute("height", size.height);
      svg.innerHTML = data.edges.map(edge => {
        const a = positions.get(edge.source), b = positions.get(edge.target);
        if (!a || !b) return "";
        const x1 = a.x + 264, y1 = a.y + 119, x2 = b.x, y2 = b.y + 119;
        const bend = Math.max(46, (x2 - x1) * .45);
        const d = `M ${x1} ${y1} C ${x1 + bend} ${y1}, ${x2 - bend} ${y2}, ${x2} ${y2}`;
        const lx = (x1 + x2) / 2, ly = (y1 + y2) / 2 - 7;
        return `<path class="edge" d="${d}"></path><text class="edge-label" x="${lx}" y="${ly}" text-anchor="middle">${esc(edge.label)}</text>`;
      }).join("");
    }
    function renderSummary() {
      const r = data.readiness;
      $("summary").innerHTML = `<span>公共设定 <b>${r.common_done}/${r.common_total}</b></span><span>场景图 <b>${r.posters_done}/${r.nodes_total}</b></span><span>视频 <b>${r.videos_done}/${r.nodes_total}</b></span>`;
    }
    function renderAll(preserveDrawer = false) { renderSummary(); renderSidebar(); renderGraph(); if (selectedId && !preserveDrawer) openDrawer(selectedId, false); }
    function applyView() { $("stage").style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`; }
    function setScale(next, originX, originY) {
      const old = view.scale; next = Math.max(.35, Math.min(1.5, next));
      const ratio = next / old; view.x = originX - (originX - view.x) * ratio; view.y = originY - (originY - view.y) * ratio; view.scale = next; applyView();
    }
    function fit() {
      const box = $("viewport").getBoundingClientRect();
      const sw = parseFloat($("stage").style.width) || 1200, sh = parseFloat($("stage").style.height) || 700;
      view.scale = Math.max(.35, Math.min(1, Math.min((box.width - 60) / sw, (box.height - 60) / sh)));
      view.x = Math.max(24, (box.width - sw * view.scale) / 2); view.y = Math.max(24, (box.height - sh * view.scale) / 2); applyView();
    }
    function focusNode(id) {
      selectedId = id; const p = positions.get(id); if (!p) return;
      const box = $("viewport").getBoundingClientRect(); view.x = box.width / 2 - (p.x + 132) * view.scale; view.y = box.height / 2 - (p.y + 119) * view.scale; applyView(); renderSidebar();
      document.querySelectorAll("[data-node]").forEach(card => card.classList.toggle("active", card.dataset.node === id));
    }
    function openDrawer(id, refocus = true) {
      const node = data.nodes.find(item => item.id === id); if (!node) return;
      drawerDirty = false;
      selectedId = id; if (refocus) focusNode(id);
      $("drawer-title").textContent = node.title; $("drawer-subtitle").textContent = `${node.id} · ${node.duration}s · ${node.mood}`;
      const state = displayState(node.asset);
      const generationBusy = state.busy || autoPipelineActive();
      const choices = node.choices.map(choice => `<div class="choice-row"><strong>${esc(choice.text)}</strong><small>→ ${esc(choice.next)} ${choice.condition && Object.keys(choice.condition).length ? `· 条件 ${esc(JSON.stringify(choice.condition))}` : ""}</small></div>`).join("");
      const missingRefs = node.asset.missing_reference_assets || [];
      const referenceError = missingRefs.length ? `请先生成公共设定素材：${missingRefs.join("、")}` : "";
      const videoJobStatus = node.asset.video_job?.status || "";
      const videoAction = videoJobStatus === "submission_unknown" ? "node_video_resubmit" : "node_video";
      const videoLabel = videoJobStatus === "submission_unknown"
        ? "核对后重新提交"
        : ["interrupted", "blocked"].includes(videoJobStatus)
        ? "继续查询视频"
        : node.asset.video ? "重新生成视频" : "生成视频";
      const selectedReferences = new Set(node.asset.reference_assets || []);
      const groupLabels = {character:"角色", location:"场景", prop:"道具", style:"视觉风格"};
      const referenceGroups = Object.entries(groupLabels).map(([kind, label]) => {
        const items = (data.common_assets || []).filter(item => item.kind === kind);
        if (!items.length) return "";
        return `<fieldset class="reference-group"><legend>${label}</legend>${items.map(item => `
          <label class="reference-option"><input type="checkbox" data-node-reference value="${esc(item.id)}" ${selectedReferences.has(item.id) ? "checked" : ""}><span>${esc(item.title)}</span><small class="status ${status(displayState(item).key)}">${esc(displayState(item).label)}</small></label>`).join("")}</fieldset>`;
      }).join("");
      $("drawer-body").innerHTML = `
        <div class="drawer-stage-status ${status(state.key)}">${state.busy ? spinner() : ""}<span>${esc(state.label)}</span></div>
        ${media(node.asset, "drawer-media")}
        <section class="drawer-section"><h3>场景内容</h3><p>${esc(node.subtitle)}${node.dialogue ? `\n\n${esc(node.dialogue)}` : ""}</p></section>
        <section class="drawer-section"><h3>${node.ending ? "结局" : "选择分支"}</h3>${choices || `<p>${esc(typeof node.ending === "string" ? node.ending : JSON.stringify(node.ending || {}))}</p>`}</section>
        <section class="drawer-section"><h3>参考素材</h3><div class="reference-groups">${referenceGroups}</div></section>
        <section class="drawer-section"><h3>场景图 Prompt</h3><textarea class="prompt" id="image-prompt">${esc(node.asset.image_prompt)}</textarea></section>
        <section class="drawer-section"><h3>视频 Prompt</h3><textarea class="prompt" id="video-prompt">${esc(node.asset.video_prompt)}</textarea><button class="command save-config" id="save-node-config">保存设置</button><div class="drawer-actions"><button class="command" id="node-image" ${missingRefs.length || generationBusy ? "disabled" : ""}>${state.key === "failed" && state.retry_action === "node_image" ? "重试场景图" : node.asset.poster ? "重新生成场景图" : "生成场景图"}</button><button class="command primary" id="node-video" ${node.asset.poster && !generationBusy ? "" : "disabled"}>${state.key === "failed" && state.retry_action === "node_video" ? "重试视频" : videoLabel}</button></div>${referenceError ? `<div class="error">${esc(referenceError)}</div>` : ""}${node.asset.error ? `<div class="error">${esc(node.asset.error)}</div>` : ""}</section>`;
      $("save-node-config").onclick = () => saveNodeConfiguration(node.id);
      $("node-image").onclick = async () => {
        if (await saveNodeConfiguration(node.id, true)) runAction("node_image", node.id);
      };
      $("node-video").onclick = async () => {
        if (videoAction === "node_video_resubmit" && !window.confirm("请先在方舟任务列表核对上次提交。确认重新提交可能产生新的计费任务，是否继续？")) return;
        if (await saveNodeConfiguration(node.id, true)) runAction(videoAction, node.id);
      };
      $("drawer").classList.add("open"); $("drawer").setAttribute("aria-hidden", "false");
    }
    function closeDrawer() { drawerDirty = false; $("drawer").classList.remove("open"); $("drawer").setAttribute("aria-hidden", "true"); }
    function markDrawerDirty() { drawerDirty = true; }
    function showJob(text) { $("job-banner").textContent = text; $("job-banner").classList.add("visible"); }
    async function refreshData() {
      const response = await fetch(`${payloadUrl}?ts=${Date.now()}`, {cache:"no-store"});
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "画布刷新失败"); data = result; renderAll(drawerDirty);
    }
    async function saveNodeConfiguration(nodeId, quiet = false) {
      const imagePrompt = $("image-prompt").value.trim();
      const videoPrompt = $("video-prompt").value.trim();
      const referenceAssets = Array.from(document.querySelectorAll("[data-node-reference]:checked")).map(input => input.value);
      if (!imagePrompt || !videoPrompt) { showJob("场景图和视频 Prompt 不能为空"); return false; }
      const response = await fetch(`${payloadUrl}/nodes/${encodeURIComponent(nodeId)}`, {method:"PATCH", headers:{"Content-Type":"application/json"}, body:JSON.stringify({image_prompt:imagePrompt, video_prompt:videoPrompt, reference_assets:referenceAssets})});
      const result = await response.json();
      if (!response.ok) { showJob(result.error || "节点设置保存失败"); return false; }
      data.nodes = data.nodes.map(node => node.id === nodeId ? result : node);
      drawerDirty = false;
      renderAll();
      if (!quiet) showJob("节点设置已保存");
      return true;
    }
    function setOptimisticAssetState(action, nodeId = "", commonAssetId = "", job = null) {
      if (action === "auto_pipeline" && job) {
        data.active_jobs = [...(data.active_jobs || []).filter(item => item.job_id !== job.job_id), job];
      }
      if (action === "common" && commonAssetId) {
        data.common_assets = (data.common_assets || []).map(item => item.id === commonAssetId ? {
          ...item,
          status: "running",
          error: "",
          display_state: {key:"running", label:"生成中", busy:true, retry_action:""},
        } : item);
      }
      if (["node_image", "node_video", "node_video_resubmit"].includes(action) && nodeId) {
        const isImage = action === "node_image";
        data.nodes = data.nodes.map(node => node.id === nodeId ? {
          ...node,
          asset: {
            ...node.asset,
            status: isImage ? "image_running" : "video_running",
            error: "",
            display_state: isImage
              ? {key:"image_running", label:"场景图生成中", busy:true, retry_action:""}
              : {key:"video_running", label:"视频生成中", busy:true, retry_action:""},
          },
        } : node);
      }
      renderAll(drawerDirty);
    }
    async function runAction(action, nodeId = "", commonAssetId = "") {
      showJob("任务正在提交…");
      try {
        const response = await fetch(jobsUrl, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({action, node_id:nodeId, common_asset_id:commonAssetId})});
        const job = await response.json(); if (!response.ok) { showJob(job.error || "任务提交失败"); return; }
        setOptimisticAssetState(action, nodeId, commonAssetId, job);
        pollJob(job.job_id);
      } catch (error) {
        showJob(error.message || "任务提交失败");
      }
    }
    async function pollJob(jobId) {
      if (pollingJobs.has(jobId)) return;
      pollingJobs.add(jobId);
      try {
      while (true) {
        const response = await fetch(`${jobsUrl}/${jobId}?ts=${Date.now()}`, {cache:"no-store"});
        const job = await response.json();
        const failed = Object.entries(job.result?.failed || {}).map(([id, reason]) => `${id}: ${reason}`);
        const skipped = Object.entries(job.result?.skipped || {}).map(([id, reason]) => `${id}: ${reason}`);
        const detail = [...failed, ...skipped].slice(0, 3).join("；");
        const current = job.current_item ? ` · ${job.current_item}` : "";
        const count = job.total_items ? ` · ${job.completed_items || 0}/${job.total_items}` : "";
        const message = job.message ? ` · ${job.message}` : "";
        showJob(`${job.action} · ${job.status} · ${job.progress || 0}%${count}${current}${message}${job.error ? ` · ${job.error}` : ""}${detail ? ` · ${detail}` : ""}`);
        await refreshData();
        if (["succeeded","partial","failed"].includes(job.status)) break;
        await new Promise(resolve => setTimeout(resolve, 1800));
      }
      } finally {
        pollingJobs.delete(jobId);
      }
      setTimeout(() => $("job-banner").classList.remove("visible"), 5000);
    }
    function openPlayer() {
      window.location.href = `/?play=1&project=${encodeURIComponent(projectId)}`;
    }
    document.querySelectorAll("[data-action]").forEach(btn => btn.onclick = () => runAction(btn.dataset.action));
    $("drawer-body").addEventListener("input", markDrawerDirty);
    $("drawer-body").addEventListener("change", markDrawerDirty);
    $("refresh").onclick = () => refreshData().catch(error => showJob(error.message));
    $("play").onclick = openPlayer; $("close").onclick = closeDrawer;
    $("zoom-in").onclick = () => setScale(view.scale + .1, $("viewport").clientWidth / 2, $("viewport").clientHeight / 2);
    $("zoom-out").onclick = () => setScale(view.scale - .1, $("viewport").clientWidth / 2, $("viewport").clientHeight / 2);
    $("fit").onclick = fit;
    $("viewport").addEventListener("pointerdown", event => { if (event.target.closest(".story-node") || event.target.closest(".zoom-controls")) return; drag = {x:event.clientX, y:event.clientY, vx:view.x, vy:view.y}; $("viewport").setPointerCapture(event.pointerId); $("viewport").classList.add("dragging"); });
    $("viewport").addEventListener("pointermove", event => { if (!drag) return; view.x = drag.vx + event.clientX - drag.x; view.y = drag.vy + event.clientY - drag.y; applyView(); });
    function endDrag() { drag = null; $("viewport").classList.remove("dragging"); }
    $("viewport").addEventListener("pointerup", endDrag); $("viewport").addEventListener("pointercancel", endDrag);
    $("viewport").addEventListener("wheel", event => { event.preventDefault(); const rect = $("viewport").getBoundingClientRect(); if (event.ctrlKey || event.metaKey) setScale(view.scale * (event.deltaY > 0 ? .9 : 1.1), event.clientX - rect.left, event.clientY - rect.top); else { view.x -= event.deltaX; view.y -= event.deltaY; applyView(); } }, {passive:false});
    window.addEventListener("resize", fit);
    renderAll(); requestAnimationFrame(fit);
    (data.active_jobs || []).forEach(job => pollJob(job.job_id));
  </script>
</body>
</html>"""
    return (
        template.replace("__TITLE__", title)
        .replace("__PROJECT_ID_JSON__", project_id_json)
        .replace("__PROJECT_PATH_ID__", encoded_project)
        .replace("__PAYLOAD__", payload_json)
    )
