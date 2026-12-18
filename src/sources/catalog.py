"""Organizer identities shared by collection readers, the dashboard and cluster workers."""
from __future__ import annotations

import logging

import yaml

from src.app_paths import config_dir, install_root


def _load(path):
    rows = yaml.safe_load(path.read_text(encoding="utf-8"))
    sources = {}
    for index in range(1, 8):
        key = f"DS-{index}"
        row = rows[key]
        mid = int(row["mid"])
        if mid <= 0 or not isinstance(row["name"], str) or not row["name"].strip():
            raise ValueError(f"无效的整理来源 {key}")
        section = "video" if index == 1 else "opus"
        sources[key] = (mid, row["name"].strip(), f"https://space.bilibili.com/{mid}/upload/{section}")
    return sources


def _configured_sources():
    bundled = install_root() / "config" / "sources.yaml"
    configured = config_dir() / "sources.yaml"
    if configured != bundled and configured.exists():
        try:
            return _load(configured)
        except (OSError, KeyError, ValueError, TypeError, yaml.YAMLError):
            logging.getLogger(__name__).warning("整理来源配置无效，使用随包名单")
    return _load(bundled)


ORGANIZERS = _configured_sources()
