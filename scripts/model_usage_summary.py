#!/usr/bin/env python3
"""Summarize VibeFilming model token usage from project logs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from film import usage_stats  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="统计 logs/model_calls.jsonl 中的输入、输出和缓存 token"
    )
    parser.add_argument("--project-id", help="只统计指定项目；默认统计所有项目")
    parser.add_argument(
        "--write-back",
        action="store_true",
        help="仅单项目模式：写入 logs/token_usage_summary.json 并更新 manifest.budget.token_usage",
    )
    args = parser.parse_args()

    if args.project_id:
        summary = (
            usage_stats.write_project_summary(args.project_id)
            if args.write_back
            else usage_stats.summarize_project(args.project_id)
        )
    else:
        summary = usage_stats.summarize_projects()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
