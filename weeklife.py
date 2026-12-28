#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 的一周日程（她自己的一天）
- 生成时联网检索真实高中作息 + 《奇异人生》游戏设定，由 LLM 产出周一到周日的时间块日程
- 生成只在手动触发时发生；回复路径只本地读取当天日程，零网络、亚毫秒级
兼容 Python 3.9，仅标准库。
"""
import json
import re
from datetime import datetime

import core
import webaccess

BASE = core.Path(__file__).resolve().parent
WEEK_PATH = BASE / "week_schedule.json"

DAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")

_SEARCH_QUERIES = [
    "Life is Strange Max Caulfield Blackwell Academy classes photography daily routine",
    "美国高中 一天 作息 走课 社团 时间安排",
    "Life is Strange Arcadia Bay Two Whales Diner junkyard lighthouse locations",
]

_WEEK_SYSTEM = """你是《奇异人生》（Life is Strange）的世界观编剧。请为 Max Caulfield 生成她在阿卡迪亚湾布莱克威尔学院某一天的日程。
人物背景：18 岁高三摄影系学生，住女生宿舍，随身带着拍立得；性格内向安静，热爱摄影、独立音乐、老电影；常去地点：两鲸鱼餐厅（Two Whales Diner）、废品场、灯塔悬崖、黑沙滩、松林小径、主街二手唱片店、暗房、图书馆、食堂；重要的人：Chloe、Joyce、Warren、摄影老师 Jefferson、室友 Dana。
要求：
- 8–12 个时间块，从起床排到睡前，24 小时制 HH:MM
- 工作日符合美国高中作息（走课、社团、食堂、自习），融入摄影、暗房、吉他、文艺习惯；周末多安排镇上、海边、废品场、和 Chloe 出门
- 每个活动写具体的一件事，简短，中文；人名地名等专有名词可保留英文
- 只输出 JSON：{"day":1,"blocks":[{"time":"07:30","activity":"..."}]}，不要输出别的内容"""


def fresh_week():
    return {"note": "Max 的一周日程，可在资料库编辑器里调整；回复时只注入当天的安排。",
            "days": []}


def load_week():
    s = core.load_store(WEEK_PATH, fresh_week)
    s.setdefault("days", [])
    return s


def save_week(s):
    core.save_store(WEEK_PATH, s)


def _search_reference():
    lines = []
    for q in _SEARCH_QUERIES:
        try:
            results = webaccess.web_search(q, limit=3)
        except Exception:
            results = []
        for r in results:
            lines.append("- %s %s" % (r["title"], r.get("snippet", "")))
    return "\n".join(lines)[:3000]


def _parse_day(raw, day_index):
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None
    blocks = []
    for b in data.get("blocks", []):
        t = str(b.get("time", "")).strip()
        act = str(b.get("activity", "")).strip()
        if TIME_RE.match(t) and act:
            hh, mm = t.split(":")
            blocks.append({"time": "%02d:%s" % (int(hh), mm), "activity": act})
    if not blocks:
        return None
    blocks.sort(key=lambda b: b["time"])
    return {"day": day_index, "name": DAY_NAMES[day_index - 1], "blocks": blocks}


def generate_week(config, now=None, max_calls=2):
    """增量生成：每完成一天就写盘，中断后再跑会自动跳过已完成的天。
    单次调用最多生成 max_calls 天，返回 (本次完成天数, 总完成天数)。"""
    now = now or datetime.now()
    week = load_week()
    have = {d.get("day") for d in week.get("days", [])}
    ref = _search_reference() if not have else None

    done_this_run = 0
    for day_index in range(1, 8):
        if day_index in have:
            continue
        if done_this_run >= max_calls:
            break
        user_msg = "请生成她%s（day=%d）的日程。" % (DAY_NAMES[day_index - 1], day_index)
        if day_index >= 6:
            user_msg += "今天是周末，没有课，安排镇上、海边、废品场或和 Chloe 出门。"
        messages = [{"role": "system", "content": _WEEK_SYSTEM}]
        if ref:
            messages.append({"role": "system",
                             "content": "联网检索到的参考资料（作息与地点依据）：\n" + ref})
        messages.append({"role": "user", "content": user_msg})

        day = None
        for _attempt in range(2):
            try:
                raw = core.llm_chat(config.get("model", {}), messages,
                                     temperature=0.2, timeout=60)
                day = _parse_day(raw, day_index)
            except Exception:
                day = None
            if day:
                break
        if day is None:
            break
        week["days"].append(day)
        week["days"].sort(key=lambda d: d["day"])
        save_week(week)
        done_this_run += 1

    return done_this_run, len(load_week().get("days", []))


# ---------------- 回复注入（仅本地读文件） ----------------

def _weekday_index(now):
    # Python weekday(): 周一=0
    return now.weekday() + 1


def today_blocks(now):
    week = load_week()
    for d in week.get("days", []):
        if d.get("day") == _weekday_index(now):
            return d.get("blocks", [])
    return []


def today_directive(now, config):
    cfg = config.get("weeklife", {}) or {}
    if cfg.get("enabled") is False or cfg.get("inject") is False:
        return ""
    blocks = today_blocks(now)
    if not blocks:
        return ""
    lines = "\n".join("%s %s" % (b["time"], b["activity"]) for b in blocks)
    return (
        "她今天（%s）的日程安排，回答“今天干嘛了/在忙什么”这类问题时顺着这个自然展开，"
        "不要照念时间、不要像报清单：\n%s" % (DAY_NAMES[now.weekday()], lines)
    )
