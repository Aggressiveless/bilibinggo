from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from src.activity_store import record_page_check
from src.lottery_api import probe_dynamic_detail_api
from src.bilibili_client import BilibiliClient
from src.fetch_activity_info import ENRICHED_OUTPUT_PATH
from src.lottery_api import (
    fetch_dynamic_detail,
    fetch_notice_for_interact,
    fetch_notice_for_reserve,
    fetch_reserve_button_status,
    is_upower_dynamic,
)
from src.lottery_classifier import PARTICIPATABLE_TYPES, is_charging_lottery_activity
from src.lottery_time import lottery_time_unix
from src.participation_store import ParticipationRecord, load_participations
from src.sources.common import is_valid_dynamic_id, load_previous_output
from src.status_refresh import persist_activity_record


class ActivityPreflightRejected(RuntimeError):
    """This activity could not pass its read-only participation check."""


def _load_activity_item(dynamic_id: str) -> dict | None:
    payload = load_previous_output(ENRICHED_OUTPUT_PATH) or {}
    for item in payload.get("activities") or []:
        if isinstance(item, dict) and str(item.get("dynamic_id") or "") == dynamic_id:
            return dict(item)
    return None


def _apply_notice_fields(item: dict, notice: dict) -> None:
    if "participated" in notice:
        item["platform_participated"] = bool(notice.get("participated"))
    lottery_time = int(notice.get("lottery_time") or 0)
    if lottery_time:
        item["lottery_time"] = lottery_time
        item.pop("lottery_time_inferred", None)
        if isinstance(conditions := item.get("conditions"), dict):
            conditions.pop("lottery_time_inferred", None)
            conditions.pop("lottery_time_text", None)
    status = int(notice.get("status") or 0)
    if status != 0 or notice.get("lottery_result"):
        item["draw_status"] = "ended"
    elif lottery_time and lottery_time <= int(time.time()):
        item["draw_status"] = "ended"
    else:
        item["draw_status"] = "active"


def _sync_live_fields(
    client: BilibiliClient,
    item: dict,
    *,
    lottery_type: str,
) -> None:
    dynamic_id = str(item.get("dynamic_id") or "")
    detail = fetch_dynamic_detail(client, dynamic_id)
    if not detail:
        probe_item, code, message = probe_dynamic_detail_api(client, dynamic_id, retries=0)
        if probe_item:
            record_page_check(dynamic_id, readable=True)
            raise ActivityPreflightRejected("活动页面已恢复，等待重新读取抽奖信息")
        missing = code in {-404, 404, 4101152} or (
            code not in {None, 0, -101, -403, -412, -352, -509, 429}
            and any(marker in message for marker in ("动态不存在", "动态已被删除", "动态已删除", "内容已失效"))
        )
        count = record_page_check(dynamic_id, readable=False, missing=missing,
                                  account_only=code == 4101152 or not missing)
        if count >= 3:
            raise ActivityPreflightRejected("活动页面已连续三次确认失效，已从活动列表删除")
        if missing:
            raise ActivityPreflightRejected(f"活动页面失效（{count}/3），稍后复核")
        raise ActivityPreflightRejected("活动详情暂不可读，15 分钟后重试")
    record_page_check(dynamic_id, readable=True)
    if is_upower_dynamic(detail):
        raise ActivityPreflightRejected("充电专属抽奖，不参与")

    if lottery_type == "互动抽奖":
        resolved = fetch_notice_for_interact(client, dynamic_id)
        if not resolved:
            raise ActivityPreflightRejected("无法获取抽奖信息，活动可能已结束或不可参与")
        notice, _, _ = resolved
        _apply_notice_fields(item, notice)
        return

    if lottery_type == "预约抽奖":
        item["reserve_reserved"] = fetch_reserve_button_status(client, dynamic_id)
        try:
            resolved = fetch_notice_for_reserve(client, dynamic_id)
        except RuntimeError:
            resolved = None
        if resolved:
            notice, _, _ = resolved
            _apply_notice_fields(item, notice)
        else:
            lottery_ts = lottery_time_unix(item)
            item["draw_status"] = "ended" if lottery_ts and lottery_ts <= int(time.time()) else "active"
        return

    if lottery_type == "转发抽奖":
        lottery_ts = lottery_time_unix(item)
        item["draw_status"] = "ended" if lottery_ts and lottery_ts <= int(time.time()) else "active"
        return

    raise RuntimeError(f"不支持的抽奖类型: {lottery_type}")


def refresh_activity_status_from_live(
    client: BilibiliClient,
    dynamic_id: str,
    *,
    lottery_type_hint: str | None = None,
) -> dict[str, Any]:
    """打开活动链接同步最新状态，写回本地并返回更新后的记录。"""
    dynamic_id = str(dynamic_id or "").strip()
    if not is_valid_dynamic_id(dynamic_id):
        raise ValueError("活动 ID 无效")

    item = _load_activity_item(dynamic_id)
    if not item:
        raise ActivityPreflightRejected("未找到活动信息，请先执行一键更新")

    if is_charging_lottery_activity(item):
        raise ActivityPreflightRejected("充电专属抽奖，不参与")

    lottery_type = str(lottery_type_hint or item.get("lottery_type") or "").strip()
    if lottery_type not in PARTICIPATABLE_TYPES:
        raise ActivityPreflightRejected("未找到可参与的活动类型，请先执行一键更新")

    item["lottery_type"] = lottery_type
    _sync_live_fields(client, item, lottery_type=lottery_type)
    participation = load_participations().get(dynamic_id)
    return persist_activity_record(item, participation=participation)


def ensure_activity_participatable(
    client: BilibiliClient,
    dynamic_id: str,
    *,
    lottery_type_hint: str | None = None,
) -> dict[str, Any]:
    """参与前检查：同步状态后必须为未参加且未结束。"""
    item = refresh_activity_status_from_live(
        client,
        dynamic_id,
        lottery_type_hint=lottery_type_hint,
    )
    deadline = item.get("cluster_deadline")
    if type(deadline) is int and deadline <= time.time():
        raise ActivityPreflightRejected("活动报名已截止")
    status = str(item.get("activity_status") or "")
    if status != "未参加":
        raise ActivityPreflightRejected(f"活动当前为「{status}」，无法参与")
    if str(item.get("draw_status") or "") == "ended":
        raise ActivityPreflightRejected("活动已结束，无法参与")
    return item
