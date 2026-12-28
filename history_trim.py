#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
聊天记录归档
- chat_history.json 只保留最近 keep 条，超出的旧消息移入 chat_archive.json
- 硬保护：当天消息不动（日记 / 主动额度统计依赖当天记录）；
  长期记忆水位线及其之后的消息不动（避免抽取重复处理）
- 调度器每晚 run_hour 后自动执行一次（当天只跑一次），另支持控制台手动触发
兼容 Python 3.9，仅标准库。
"""
from datetime import datetime

import core

BASE = core.Path(__file__).resolve().parent
ARCHIVE_PATH = BASE / "chat_archive.json"

_DEFAULT_CFG = {
    "enabled": True,
    "keep": 100,
    "run_hour": 23,
}
LOG_LIMIT = 20


def _cfg(config):
    return core.cfg_block(config, "history_trim", _DEFAULT_CFG)


# ---------------- 归档库 ----------------

def fresh_archive():
    return {"messages": [], "last_trim_date": None, "log": []}


def load_archive():
    return core.load_store(ARCHIVE_PATH, fresh_archive)


def _log(a, text, now):
    core.add_log(a, text, now, LOG_LIMIT)


def _watermark_index(messages, watermark):
    if not watermark:
        return None
    for i, m in enumerate(messages):
        if m.get("id") == watermark:
            return i
    return None


def _mark_checked(now, text):
    """无需移动时也登记当天状态，避免当晚重复检查。"""
    archive = load_archive()
    archive["last_trim_date"] = now.strftime("%Y-%m-%d")
    _log(archive, text, now)
    core.save_store(ARCHIVE_PATH, archive)


# ---------------- 归档执行 ----------------

@core.locked
def trim(now, config):
    """执行一次归档，返回实际移动的消息条数。"""
    import common
    import long_memory
    import diary

    cfg = _cfg(config)
    keep = max(10, int(cfg["keep"]))
    history = common.load_history()
    messages = history.get("messages", [])
    overflow = len(messages) - keep
    if overflow <= 0:
        _mark_checked(now, "记录不足 %d 条，无需归档" % keep)
        return 0

    today_prefix = "m" + now.strftime("%Y%m%d")
    wm_index = _watermark_index(
        messages, long_memory.load_store().get("watermark"))

    # 当天日记写好后，当天较早的消息在晚间归档时也可移动（此时已过 23 点，
    # 不再发主动消息；日记未写成则当天消息继续保护，等下一晚）
    today_diary_done = diary.has_entry(
        diary.load_diary(), now.strftime("%Y-%m-%d"))

    eligible = []
    for i, m in enumerate(messages):
        is_today = str(m.get("id", "")).startswith(today_prefix)
        if is_today and not today_diary_done:
            continue  # 当天消息在日记写成前不动
        if wm_index is not None and i >= wm_index:
            continue  # 记忆水位线及其之后不动
        eligible.append(m)
        if len(eligible) >= overflow:
            break

    if not eligible:
        _mark_checked(now, "受保护规则限制，本次没有可归档的消息")
        return 0

    move_ids = {m.get("id") for m in eligible}

    # 先落归档库，再重读历史改写，尽量避开与 add_message 的写入竞争
    archive = load_archive()
    archive["messages"].extend(eligible)
    archive["last_trim_date"] = now.strftime("%Y-%m-%d")
    _log(archive, "归档 %d 条，归档库累计 %d 条"
         % (len(eligible), len(archive["messages"])), now)
    core.save_store(ARCHIVE_PATH, archive)

    latest = common.load_history()
    latest["messages"] = [
        m for m in latest.get("messages", []) if m.get("id") not in move_ids
    ]
    core.save_store(common.CHAT_HISTORY_PATH, latest)
    return len(eligible)


def run_scheduled(now, config):
    """scheduler 每次唤醒调用；不满足条件时只做判断直接返回，不写文件。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return
    archive = load_archive()
    if archive.get("last_trim_date") == now.strftime("%Y-%m-%d"):
        return
    if now.hour < int(cfg["run_hour"]):
        return
    trim(now, config)


# ---------------- 状态快照 ----------------

def snapshot():
    a = load_archive()
    return {
        "archived": len(a["messages"]),
        "last_trim_date": a.get("last_trim_date"),
        "log": a["log"],
    }
