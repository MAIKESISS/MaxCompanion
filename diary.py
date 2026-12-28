#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 的日记
- 结合当天和好友的聊天、她当天的日程（weeklife），由 LLM 在后台写成第一人称日记
- 生成只在晚间调度或手动触发时发生，回复路径完全不碰本模块，零额外开销
兼容 Python 3.9，仅标准库。
"""
import json
import re
from datetime import datetime

import core
import weeklife

BASE = core.Path(__file__).resolve().parent
DIARY_PATH = BASE / "diary.json"

_DEFAULT_CFG = {
    "enabled": True,
    "evening_hour": 22,
    "min_messages": 3,
}
LOG_LIMIT = 20

_DIARY_SYSTEM = """你是 Max Caulfield，正在写自己的私人日记。请根据今天和好友的聊天片段、你今天实际做过的事，写一篇今天的日记。
要求：
- 第一人称，私密、安静、内省，像夜里一个人对着本子写的，不要写成对话或聊天消息
- 自然融合：今天和他聊到的事、你日程里发生的事、你拍下的画面和当时的感受
- 2–4 个自然段，中文，语气柔软、带一点迟疑；不要罗列、不要复述全部聊天
- 给一个简短的小标题
- 只输出 JSON：{"title":"...","content":"段落之间用两个换行分隔"}，不要输出别的内容"""


def _cfg(config):
    return core.cfg_block(config, "diary", _DEFAULT_CFG)


def fresh_diary():
    return {"entries": [], "last_run_date": None, "log": []}


def load_diary():
    return core.load_store(DIARY_PATH, fresh_diary)


def _log(s, text, now):
    core.add_log(s, text, now, LOG_LIMIT)


def has_entry(s, date_str):
    return any(e.get("date") == date_str for e in s["entries"])


def _day_messages(history, date_str):
    prefix = "m" + date_str.replace("-", "")
    return [m for m in history.get("messages", [])
            if str(m.get("id", "")).startswith(prefix)]


def _parse_entry(raw, date_str, now):
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    content = str(data.get("content", "")).strip()
    title = str(data.get("title", "")).strip()
    if not content:
        return None
    return {
        "id": "d" + date_str.replace("-", ""),
        "date": date_str,
        "title": title or "无题",
        "content": content,
        "created": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _log_failure(text, now):
    """记录失败原因到日记 log（持锁，快速）。"""
    with core.file_lock():
        s = load_diary()
        _log(s, text, now)
        core.save_store(DIARY_PATH, s)


def generate(now, config, date_str=None):
    """生成指定日期（默认今天）的日记，已存在则不重复写；失败返回 None。"""
    import common

    date_str = date_str or now.strftime("%Y-%m-%d")
    # 无锁快速早退：已写过就不再联网
    if has_entry(load_diary(), date_str):
        return None

    # 无锁阶段：读历史 + 联网生成（LLM 最长 90 秒，不能持有全局锁）
    history = common.load_history()
    day_msgs = _day_messages(history, date_str)
    blocks = weeklife.today_blocks(now)
    if not day_msgs and not blocks:
        return None

    chat_text = "\n".join(
        ("用户: " if m.get("role") == "user" else "Max: ") + str(m.get("text", ""))
        for m in day_msgs if m.get("text"))[:2000] or "（今天没有聊天记录）"
    schedule_text = "\n".join("%s %s" % (b["time"], b["activity"])
                              for b in blocks) or "（暂无日程安排）"

    try:
        raw = core.llm_chat(config.get("model", {}), [
            {"role": "system", "content": _DIARY_SYSTEM},
            {"role": "system", "content": "今天的日程：\n" + schedule_text},
            {"role": "user", "content": "今天的聊天片段：\n" + chat_text},
        ], temperature=0.2, timeout=90)
    except Exception as exc:
        _log_failure("日记生成失败，将重试：%s" % str(exc)[:60], now)
        return None

    entry = _parse_entry(raw, date_str, now)
    if entry is None:
        _log_failure("日记输出解析失败，将重试", now)
        return None

    # 提交阶段：加锁、重读、防重复写入
    with core.file_lock():
        s = load_diary()
        if has_entry(s, date_str):
            return None
        s["entries"].append(entry)
        s["entries"].sort(key=lambda e: e["date"])
        s["last_run_date"] = date_str
        _log(s, "日记已完成：%s" % entry["title"], now)
        core.save_store(DIARY_PATH, s)
    return entry


def run_scheduled(now, config):
    """scheduler 每次唤醒调用；不到晚间或材料不足时不产生任何网络调用。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return
    import common

    date_str = now.strftime("%Y-%m-%d")
    s = load_diary()
    if has_entry(s, date_str):
        return
    if now.hour < int(cfg["evening_hour"]):
        return
    day_msgs = _day_messages(common.load_history(), date_str)
    if len(day_msgs) < int(cfg["min_messages"]) and not weeklife.today_blocks(now):
        return
    generate(now, config, date_str)


@core.locked
def delete_entry(entry_id):
    s = load_diary()
    n = len(s["entries"])
    s["entries"] = [e for e in s["entries"] if e.get("id") != entry_id]
    if len(s["entries"]) != n:
        core.save_store(DIARY_PATH, s)
        return True
    return False


def snapshot():
    s = load_diary()
    return {
        "entries": s["entries"],
        "last_run_date": s.get("last_run_date"),
        "log": s["log"],
    }
