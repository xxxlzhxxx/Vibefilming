"""Aggregate token usage and list-price cost from project model call logs."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from . import workspace as ws


TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cached_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "total_tokens",
)


PRICING_SOURCE = (
    "火山引擎模型价格页 https://docs.volcengine.com/docs/82379/1544106?lang=zh "
    "及火山引擎定价详情页 https://www.volcengine.com/pricing?product=ark_bd&tab=1"
)


MODEL_ALIASES = {
    # User's current Ark endpoint mapping in this workspace.
    "ep-20260803105806-5s2g4": "doubao-seed-evolving",
}


TOKEN_PRICE_CNY_PER_MILLION = {
    # 在线推理（常规），元/百万 token。
    "doubao-seed-evolving": {"input": 6.0, "cached": 1.2, "output": 30.0},
    "doubao-seed-2.1-pro": {"input": 6.0, "cached": 1.2, "output": 30.0},
    "deepseek-v4-pro": {"input": 12.0, "cached": 1.0, "output": 24.0},
}


IMAGE_PRICE_CNY_PER_CALL = {
    # 火山定价详情页：图像大模型“豆包-文生图模型-智能绘图”0.2 元/次。
    "doubao-seedream-5-0": 0.2,
    "doubao-seedream-5.0": 0.2,
    "doubao-seedream": 0.2,
}


SEEDANCE_PRICE_CNY_PER_MILLION = {
    # doubao-seedance-2.0：按输出分辨率和输入是否包含视频区分。
    "480p": {"no_input_video": 46.0, "with_input_video": 28.0},
    "720p": {"no_input_video": 46.0, "with_input_video": 28.0},
    "1080p": {"no_input_video": 51.0, "with_input_video": 31.0},
    "4k": {"no_input_video": 26.0, "with_input_video": 16.0},
}


RESOLUTION_PIXELS = {
    "480p": {"16:9": (864, 480), "9:16": (480, 864), "1:1": (640, 640)},
    "720p": {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (960, 960)},
    "1080p": {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1440, 1440)},
    "4k": {"16:9": (3840, 2160), "9:16": (2160, 3840), "1:1": (2880, 2880)},
}


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def _empty_usage() -> dict[str, int]:
    return {key: 0 for key in TOKEN_KEYS}


def _empty_cost() -> dict[str, Any]:
    return {
        "cost_cny": 0.0,
        "billable_input_tokens": 0,
        "billable_cached_tokens": 0,
        "billable_output_tokens": 0,
        "estimated_video_tokens": 0,
        "priced_image_calls": 0,
        "priced_video_calls": 0,
        "priced_token_calls": 0,
        "unpriced_calls": 0,
    }


def _add_usage(target: dict[str, int], usage: dict[str, Any]) -> None:
    for key in TOKEN_KEYS:
        target[key] = _as_int(target.get(key)) + _as_int(usage.get(key))


def _add_cost(target: dict[str, Any], cost: dict[str, Any]) -> None:
    target["cost_cny"] = round(float(target.get("cost_cny") or 0) + float(cost.get("cost_cny") or 0), 6)
    for key in (
        "billable_input_tokens",
        "billable_cached_tokens",
        "billable_output_tokens",
        "estimated_video_tokens",
        "priced_image_calls",
        "priced_video_calls",
        "priced_token_calls",
        "unpriced_calls",
    ):
        target[key] = _as_int(target.get(key)) + _as_int(cost.get(key))


def _normalize_usage(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return _empty_usage()
    out = _empty_usage()

    if "prompt_tokens" in usage or "completion_tokens" in usage:
        out["input_tokens"] = _as_int(usage.get("prompt_tokens"))
        out["output_tokens"] = _as_int(usage.get("completion_tokens"))
        out["cached_tokens"] = _as_int(
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        )
        out["total_tokens"] = _as_int(usage.get("total_tokens"))
    else:
        out["input_tokens"] = _as_int(usage.get("input_tokens"))
        out["output_tokens"] = _as_int(usage.get("output_tokens"))
        out["cached_tokens"] = _as_int(
            usage.get("cached_tokens")
            or usage.get("cached_input_tokens")
            or (usage.get("input_tokens_details") or {}).get("cached_tokens")
        )
        out["cache_creation_input_tokens"] = _as_int(
            usage.get("cache_creation_input_tokens")
        )
        out["cache_read_input_tokens"] = _as_int(usage.get("cache_read_input_tokens"))
        out["total_tokens"] = _as_int(usage.get("total_tokens"))

    if not out["total_tokens"]:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    return out


def _canonical_model_name(*values: Any) -> str:
    text = " ".join(str(value or "") for value in values).lower()
    text = text.replace("_", "-")
    for endpoint, model in MODEL_ALIASES.items():
        if endpoint.lower() in text:
            return model
    for model in TOKEN_PRICE_CNY_PER_MILLION:
        if model in text or model.replace(".", "-") in text:
            return model
    if "seedream" in text:
        if "5-0" in text or "5.0" in text:
            return "doubao-seedream-5-0"
        return "doubao-seedream"
    if "seedance" in text:
        return "doubao-seedance-2.0"
    return str(values[0] or values[1] or "unknown")


def _price_for_token_model(model: str) -> dict[str, float] | None:
    canonical = _canonical_model_name(model)
    return TOKEN_PRICE_CNY_PER_MILLION.get(canonical)


def _token_cost(model: str, usage: dict[str, Any]) -> dict[str, Any]:
    prices = _price_for_token_model(model)
    out = _empty_cost()
    if not prices or not any(_as_int(usage.get(key)) for key in TOKEN_KEYS):
        out["unpriced_calls"] = 1
        return out

    cached = _as_int(usage.get("cached_tokens")) + _as_int(usage.get("cache_read_input_tokens"))
    cache_creation = _as_int(usage.get("cache_creation_input_tokens"))
    input_tokens = _as_int(usage.get("input_tokens"))
    output_tokens = _as_int(usage.get("output_tokens"))
    billable_input = max(input_tokens - cached, 0) + cache_creation
    cost = (
        billable_input * prices["input"]
        + cached * prices["cached"]
        + output_tokens * prices["output"]
    ) / 1_000_000

    out.update(
        {
            "cost_cny": round(cost, 6),
            "billable_input_tokens": billable_input,
            "billable_cached_tokens": cached,
            "billable_output_tokens": output_tokens,
            "priced_token_calls": 1,
            "pricing_model": _canonical_model_name(model),
        }
    )
    return out


def _image_cost(record: dict[str, Any]) -> dict[str, Any]:
    model = _canonical_model_name(record.get("model_kind"), record.get("model"))
    out = _empty_cost()
    price = None
    for key, value in IMAGE_PRICE_CNY_PER_CALL.items():
        if key in model:
            price = value
            break
    if price is None:
        out["unpriced_calls"] = 1
        return out
    out.update(
        {
            "cost_cny": round(float(price), 6),
            "priced_image_calls": 1,
            "pricing_model": model,
        }
    )
    return out


def _video_dimensions(resolution: str, ratio: str) -> tuple[int, int]:
    resolution = str(resolution or "720p").lower()
    ratio = str(ratio or "16:9")
    by_ratio = RESOLUTION_PIXELS.get(resolution) or RESOLUTION_PIXELS["720p"]
    return by_ratio.get(ratio) or by_ratio.get("16:9") or (1280, 720)


def _video_cost(record: dict[str, Any]) -> dict[str, Any]:
    out = _empty_cost()
    if "seedance" not in _canonical_model_name(record.get("model_kind"), record.get("model")):
        out["unpriced_calls"] = 1
        return out

    resolution = str(record.get("resolution") or "720p").lower()
    ratio = str(record.get("ratio") or "16:9")
    duration = float(record.get("duration") or 5)
    input_duration = float(record.get("input_video_duration") or 0)
    has_input_video = bool(record.get("reference_video_url") or record.get("reference_video_url_input"))
    price_key = "with_input_video" if has_input_video else "no_input_video"
    prices = SEEDANCE_PRICE_CNY_PER_MILLION.get(resolution)
    if not prices:
        out["unpriced_calls"] = 1
        return out

    width, height = _video_dimensions(resolution, ratio)
    fps = float(record.get("fps") or 24)
    estimated_tokens = int(round((duration + input_duration) * width * height * fps / 1024))
    cost = estimated_tokens * prices[price_key] / 1_000_000
    out.update(
        {
            "cost_cny": round(cost, 6),
            "estimated_video_tokens": estimated_tokens,
            "priced_video_calls": 1,
            "pricing_model": "doubao-seedance-2.0",
            "pricing_note": (
                "按官网公式估算；若输入视频 URL 无法获知时长，则 input_video_duration 按 0 秒计。"
                if has_input_video and not input_duration
                else "按官网公式估算；实际以 API usage.completion_tokens 为准。"
            ),
        }
    )
    return out


def estimate_cost(record: dict[str, Any], usage: dict[str, Any] | None = None) -> dict[str, Any]:
    """Estimate CNY list-price cost for one model call record."""
    usage = usage or extract_usage(record)
    via_tool = str(record.get("via_tool") or "")
    model_text = _canonical_model_name(record.get("model_kind"), record.get("model"))

    if via_tool == "gen_image" or "seedream" in model_text:
        return _image_cost(record)
    if via_tool == "gen_video_t2v" or "seedance" in model_text:
        return _video_cost(record)
    if any(_as_int(usage.get(key)) for key in TOKEN_KEYS):
        return _token_cost(model_text, usage)

    out = _empty_cost()
    out["unpriced_calls"] = 1
    return out


def _usage_from_sse_lines(lines: Iterable[Any]) -> dict[str, int]:
    total = _empty_usage()
    for line in lines or []:
        text = line.decode("utf-8", "ignore") if isinstance(line, bytes) else str(line)
        text = text.strip()
        if text.startswith("data:"):
            text = text[5:].strip()
        if not text or text == "[DONE]":
            continue
        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            continue
        usage = (
            event.get("usage")
            or (event.get("response") or {}).get("usage")
            or (event.get("message") or {}).get("usage")
        )
        if usage:
            _add_usage(total, _normalize_usage(usage))
    return total


def extract_usage(record: dict[str, Any]) -> dict[str, int]:
    """Extract normalized token usage from new and legacy model_calls records."""
    raw_response = record.get("raw_response")
    raw_response_json = (
        raw_response.get("json")
        if isinstance(raw_response, dict) and isinstance(raw_response.get("json"), dict)
        else {}
    )
    candidates: list[Any] = [
        record.get("usage"),
        raw_response.get("usage") if isinstance(raw_response, dict) else None,
        raw_response_json.get("usage"),
    ]

    total = _empty_usage()
    for usage in candidates:
        normalized = _normalize_usage(usage)
        if any(normalized.values()):
            _add_usage(total, normalized)

    if isinstance(raw_response, dict):
        _add_usage(total, _usage_from_sse_lines(raw_response.get("sse_lines") or []))

    # Do not double count if both normalized top-level usage and raw response usage exist.
    if isinstance(record.get("usage"), dict) and any(_normalize_usage(record["usage"]).values()):
        return _normalize_usage(record["usage"])
    return total


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _bucket() -> dict[str, Any]:
    return {"calls": 0, **_empty_usage(), **_empty_cost()}


def summarize_project(project_id: str) -> dict[str, Any]:
    project_dir = ws.project_dir(project_id)
    rows = _read_jsonl(project_dir / "logs" / "model_calls.jsonl")
    summary: dict[str, Any] = {
        "project_id": project_id,
        "project_dir": str(project_dir),
        "pricing_source": PRICING_SOURCE,
        "pricing_notes": [
            "文本/VLM：按输入非缓存 token、缓存命中 token、输出 token 分别乘火山在线推理刊例价。",
            "Seedance：日志无 usage 时按官网公式 (输入视频时长+输出视频时长)*宽*高*fps/1024 估算 token；fps 默认 24。",
            "Seedream：按火山定价详情页图像大模型按次计费；实际出账以控制台为准。",
        ],
        "calls": len(rows),
        "calls_with_token_usage": 0,
        "calls_without_token_usage": 0,
        "total": _bucket(),
        "by_model": defaultdict(_bucket),
        "by_model_kind": defaultdict(_bucket),
        "by_tool": defaultdict(_bucket),
    }

    for row in rows:
        usage = extract_usage(row)
        cost = estimate_cost(row, usage)
        has_usage = any(_as_int(usage.get(key)) for key in TOKEN_KEYS)
        if has_usage:
            summary["calls_with_token_usage"] += 1
        else:
            summary["calls_without_token_usage"] += 1

        buckets = [
            summary["total"],
            summary["by_model"][str(row.get("model") or row.get("model_kind") or "unknown")],
            summary["by_model_kind"][str(row.get("model_kind") or "unknown")],
            summary["by_tool"][str(row.get("via_tool") or "unknown")],
        ]
        for bucket in buckets:
            bucket["calls"] += 1
            _add_usage(bucket, usage)
            _add_cost(bucket, cost)

    for key in ("by_model", "by_model_kind", "by_tool"):
        summary[key] = dict(sorted(summary[key].items()))
    return summary


def summarize_projects(project_ids: list[str] | None = None) -> dict[str, Any]:
    if project_ids is None:
        project_ids = [item["project_id"] for item in ws.list_projects(limit=10000)]
    projects = [summarize_project(pid) for pid in project_ids]
    total = _bucket()
    for project in projects:
        total["calls"] += project["total"]["calls"]
        _add_usage(total, project["total"])
        _add_cost(total, project["total"])
    return {"pricing_source": PRICING_SOURCE, "projects": projects, "total": total}


def write_project_summary(project_id: str) -> dict[str, Any]:
    summary = summarize_project(project_id)
    out = ws.project_dir(project_id) / "logs" / "token_usage_summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = ws.read_manifest(project_id)
    manifest.setdefault("budget", {})["token_usage"] = summary["total"]
    manifest.setdefault("budget", {})["estimated_cost_cny"] = summary["total"]["cost_cny"]
    ws.write_manifest(project_id, manifest)
    return summary
