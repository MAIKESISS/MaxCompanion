#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 生气系统
- 生气值 0–100，由用户消息的情绪分类驱动（直接复用 mood 的分类结果，
  不新增任何网络调用，不增加回复延迟）
- 越过 trigger 进入真生气状态：回复短而冷、主动消息暂停，需要哄；
  真诚道歉和软话快速降温，敷衍的话降得很少
- 生气值随时间自然衰减兜底，永远不会把人卡死；控制台可手动重置
兼容 Python 3.9，仅标准库。
"""
from datetime import datetime

import core

BASE = core.Path(__file__).resolve().parent
STATE_PATH = BASE / "anger_state.json"

_DEFAULT_CFG = {
    "enabled": True,
    "trigger": 80,       # 进入真生气的阈值
    "release": 30,       # 降到该值以下解除生气
    "hostile_gain": 18,  # angry 类消息
    "negative_gain": 6,  # negative 类消息
    "coax_drop": 15,     # 生气时 positive 类消息（软话/甜话）
    "apology_drop": 10,  # 生气时带道歉关键词的中性消息
    "flat_drop": 3,      # 生气时普通中性消息（敷衍）
    "decay_per_hour": 4,
}
LOG_LIMIT = 30

APOLOGY_WORDS = (
    "对不起", "抱歉", "我错了", "别生气", "原谅", "道歉", "哄", "错啦", "错了",
)


# ---------------- 基础读写 ----------------

def _cfg(config):
    return core.cfg_block(config, "anger", _DEFAULT_CFG)


def fresh_state(now=None):
    now = now or datetime.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "anger": 0.0,
        "angry": False,
        "entered_at": None,
        "last_update": core.fmt(now),
        "log": [],
    }


def load_state():
    return core.load_store(STATE_PATH, lambda: fresh_state(datetime.now()))


def save_state(s):
    core.save_store(STATE_PATH, s)


def _log(s, text, now):
    core.add_log(s, text, now, LOG_LIMIT)


# ---------------- 衰减与状态切换 ----------------

def _apply_decay(s, now, cfg):
    hours = max(0.0, (now - core.parse(s["last_update"])).total_seconds() / 3600.0)
    if hours > 0:
        s["anger"] = max(0.0, s["anger"] - cfg["decay_per_hour"] * hours)
    s["last_update"] = core.fmt(now)


def _check_transitions(s, now, cfg):
    if not s["angry"] and s["anger"] >= cfg["trigger"]:
        s["angry"] = True
        s["entered_at"] = core.fmt(now)
        _log(s, "生气值越过 %d，进入真生气状态" % cfg["trigger"], now)
    elif s["angry"] and s["anger"] <= cfg["release"]:
        s["angry"] = False
        s["entered_at"] = None
        _log(s, "生气值降到 %d 以下，已经和好" % cfg["release"], now)


# ---------------- 事件：用户发消息 ----------------

@core.locked
def on_user_message(label, text, now, config):
    """由 server 在 mood 分类之后调用，label 为 mood 的情绪分类结果。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return
    s = load_state()
    s["date"] = now.strftime("%Y-%m-%d")
    _apply_decay(s, now, cfg)

    if s["angry"]:
        if label == "positive":
            delta = -cfg["coax_drop"]
        elif label == "neutral":
            if any(w in str(text) for w in APOLOGY_WORDS):
                delta = -cfg["apology_drop"]
            else:
                delta = -cfg["flat_drop"]
        elif label == "angry":
            delta = cfg["hostile_gain"]
        elif label == "negative":
            delta = cfg["negative_gain"]
        else:  # sad：他正难过，她不会再计较
            delta = 0
    else:
        if label == "angry":
            delta = cfg["hostile_gain"]
        elif label == "negative":
            delta = cfg["negative_gain"]
        else:
            delta = 0

    before = s["anger"]
    s["anger"] = max(0.0, min(100.0, s["anger"] + delta))
    _check_transitions(s, now, cfg)
    _log(s, "用户消息分类 %s，生气值 %.1f → %.1f"
         % (label, before, s["anger"]), now)
    save_state(s)


# ---------------- 调度器：只做衰减 ----------------

@core.locked
def tick(now, config):
    """scheduler 每次唤醒调用，按时间推进衰减与状态切换，不产生网络请求。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return
    s = load_state()
    s["date"] = now.strftime("%Y-%m-%d")
    _apply_decay(s, now, cfg)
    _check_transitions(s, now, cfg)
    save_state(s)


def is_angry(config=None):
    s = load_state()
    if config is not None and not _cfg(config)["enabled"]:
        return False
    return bool(s.get("angry"))


# ---------------- 回复注入（仅本地读文件，零网络） ----------------

def anger_prompt(now, config):
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return ""
    s = load_state()
    if s["angry"]:
        return (
            "你现在真的在生气，不是撒娇那种，他说的话真的戳到你了。"
            "回复要短，语气冷而克制，会明确让他知道你不高兴，他转移话题你不接，"
            "敷衍的道歉你也不买账；但你不会骂人、不会说脏话、不会翻旧账、"
            "不会威胁，也不要用括号或星号写动作。"
        )
    if s["anger"] >= 40:
        return (
            "你心里还堵着一点，语气没平时那么软，句子比平时短，带一点点生硬，"
            "但不要直接说自己在生气。"
        )
    return ""


# ---------------- 调试与重置 ----------------

def debug_snapshot():
    s = load_state()
    return {
        "anger": round(s["anger"], 1),
        "angry": s["angry"],
        "entered_at": s.get("entered_at"),
        "log": s["log"],
    }


@core.locked
def reset(now=None):
    now = now or datetime.now()
    s = fresh_state(now)
    save_state(s)
    return s
