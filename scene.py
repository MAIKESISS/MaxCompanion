#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 当前情境（场景工作记忆）
- 与长期记忆分开：只记「此刻她在哪 / 正在做什么 / 刚发生且尚未结束」的瞬时状态，
  由后台定时从最近聊天里低成本抽取并覆盖更新，话题切换或过了很久就自动失效。
- 回复路径只读，不发起网络调用，不拖慢回复；更新只在 scheduler 进程里按条件触发。
兼容 Python 3.9，仅标准库。
"""
from datetime import datetime

import core

BASE = core.Path(__file__).resolve().parent
STATE_PATH = BASE / "scene_state.json"

_DEFAULT_CFG = {
    "enabled": True,
    "min_new_messages": 3,   # 新消息攒够这么多才考虑刷新
    "min_gap_minutes": 2,    # 距离上次刷新至少这么多分钟
}

LOG_LIMIT = 10
# 情境超过该小时数没有更新，就认为已过时，回复时不再注入
STALE_HOURS = 6

_SCENE_SYSTEM = """你是情境追踪器。根据最近聊天，用一句简短的中文（第一人称）总结 Max 此刻所处的当下情境：
她在哪、正在做什么、刚刚发生了什么、目前仍在持续的状态。
要求：
- 只写“现在 / 刚发生且尚未结束”的事，不写长期记忆、偏好、人设、过去的旧事
- 简短、具体、口语化，大约 15–40 字
- 如果从聊天里看不出明确的当下情境，就输出空字符串
- 只输出这句话本身，不要引号、不要解释、不要前缀"""


def _cfg(config):
    return core.cfg_block(config, "scene", _DEFAULT_CFG)


def fresh_state(now=None):
    now = now or datetime.now()
    return {"scene": "", "updated": None, "watermark": None, "log": []}


def load_state():
    return core.load_store(STATE_PATH, lambda: fresh_state(datetime.now()))


def save_state(s):
    core.save_store(STATE_PATH, s)


def _transcript(messages):
    lines = []
    for m in messages:
        text = str(m.get("text", "")).strip()
        if not text:
            continue
        who = "用户" if m.get("role") == "user" else "Max"
        ts = str(m.get("time", ""))[5:16]  # MM-DD HH:MM
        lines.append("[%s] %s: %s" % (ts, who, text))
    return "\n".join(lines)


# ---------------- 回复注入（仅本地读文件，零网络） ----------------

def scene_directive(now, config):
    """把当前情境作为系统消息注入；无内容或已过时则返回 None。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return None
    s = load_state()
    scene = (s.get("scene") or "").strip().strip('"“”').rstrip("。！？!?.").strip()
    if not scene:
        return None
    if s.get("updated"):
        hours = (now - core.parse(s["updated"])).total_seconds() / 3600.0
        if hours > STALE_HOURS:
            return None
    return (
        "当前情境（你此刻所处、正在发生、尚未结束）：%s。\n"
        "这是你现在的状态，不是长期记忆；回答时保持和它一致，"
        "若聊天里出现了更新、更晚的状态，则以更新的一条为准，不要翻旧账。"
        % scene
    )


# ---------------- 后台刷新（仅在 scheduler 触发） ----------------

def refresh(now, config, force=False):
    """从最近聊天里抽取当前情境并落盘；失败不推进水位，下次重试。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return None
    import common

    s = load_state()
    history = common.load_history().get("messages", [])
    wm = s.get("watermark")
    if wm:
        idx = next((i for i, m in enumerate(history) if m.get("id") == wm), -1)
        new = history[idx + 1:] if idx >= 0 else history
    else:
        new = history
    new = [m for m in new if str(m.get("text", "")).strip()][-20:]
    if not new:
        return None

    if not force:
        if len(new) < int(cfg["min_new_messages"]):
            return None
        if s.get("updated"):
            gap_min = (now - core.parse(s["updated"])).total_seconds() / 60.0
            if gap_min < float(cfg["min_gap_minutes"]):
                return None

    transcript = _transcript(new)
    if not transcript:
        return None

    mcfg = config.get("model", {}) or {}
    try:
        out = core.llm_chat(mcfg, [
            {"role": "system", "content": _SCENE_SYSTEM},
            {"role": "system",
             "content": "之前的情境：%s" % (s.get("scene") or "（无）")},
            {"role": "user", "content": "最近聊天：\n" + transcript},
        ], temperature=0.2, max_tokens=80, timeout=20)
    except Exception as exc:
        core.add_log(s, "情境刷新失败，将重试：%s" % str(exc)[:60], now, LOG_LIMIT)
        core.save_store(STATE_PATH, s)
        return None

    scene = (out or "").strip().strip('"“”')
    if not scene:
        scene = ""

    # 提交阶段：加锁、重读、写入，避免与手动重置竞争
    with core.file_lock():
        s = load_state()
        s["scene"] = scene
        s["updated"] = core.fmt(now)
        s["watermark"] = new[-1].get("id")
        core.add_log(s, "情境已更新", now, LOG_LIMIT)
        core.save_store(STATE_PATH, s)
    return scene


def run_scheduled(now, config):
    """scheduler 每次唤醒调用；不满足条件时零网络开销直接返回。"""
    return refresh(now, config)


# ---------------- 调试与重置 ----------------

def snapshot():
    s = load_state()
    return {
        "scene": s.get("scene", ""),
        "updated": s.get("updated"),
        "log": s.get("log", []),
    }


@core.locked
def reset(now=None):
    now = now or datetime.now()
    s = fresh_state(now)
    save_state(s)
    return s
