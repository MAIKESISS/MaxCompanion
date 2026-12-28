#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 长期记忆抽取
- 后台批量从聊天记录里抽取稳定事实（偏好 / 事实 / 约定 / 日期），存成记忆卡片
- 回复路径只读本文件、不发起任何网络调用，不会拖慢回复
- 抽取只在 scheduler 进程里按条件触发（攒够一批或晚间补跑），与处理回复的 server 进程互相独立
兼容 Python 3.9，仅标准库。
"""
import json
import re
from datetime import datetime
from difflib import SequenceMatcher

import core

BASE = core.Path(__file__).resolve().parent
STORE_PATH = BASE / "long_memory.json"

_DEFAULT_CFG = {
    "enabled": True,
    "time_aware_enabled": True,
    "batch_size": 8,
    "evening_hour": 22,
    "max_cards": 60,
    "inject_cards": 20,
}

CARD_TYPES = ("preference", "fact", "agreement", "date")
LOG_LIMIT = 20

_EXTRACT_SYSTEM = """你是记忆抽取器。从下面这段聊天记录里，抽取值得长期记住的、关于用户本人的稳定信息，分四类：
preference（喜好、厌恶、习惯）、fact（个人情况、经历、计划、正在做的事）、agreement（两人的约定、承诺、待办）、date（重要日期、纪念日、截止时间）。
每行开头都有该消息的日期。要求：
- 只抽长期有用、以后对话可能自然提到的事实；问候、闲聊、临时情绪、一次性寒暄不要
- 只记录关于用户的长期稳定信息；严禁把 Max（助手）自己的临时身体状态、动作或场景写成记忆，例如“满嘴饼干碎渣/刚吃了什么/正在漱口/穿了什么”都是一次性场景，不要记录；也不要把只对当下这一刻成立的“不介意/想要”写成长期偏好
- 每条用一句简短中文陈述，第三人称，例如“他不喜欢吃香菜”“他要交论文初稿”
- 不要臆测，只依据对话内容
- 消息里出现“明天、后天、下周、周X、X月X日”等时间说法时，按该行日期换算成绝对日期，填到 event_date（YYYY-MM-DD）；没有具体时间指向的卡片 event_date 填 null
- importance 打 1–3 分：一次性、很快会过时的小事 1 分；普通事实和偏好 2 分；核心喜好、重要约定、纪念日 3 分
- 只输出 JSON 数组：[{"type":"...","content":"...","event_date":"...或null","importance":2}]，没有值得记的就输出 []，不要输出别的内容"""

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 临时身体状态/一次性场景的关键词：这类内容不该进入长期记忆（prompt 之外的兜底过滤）
_TRANSIENT_CONTENT_HINTS = (
    "满嘴", "嘴里", "碎渣", "残渣", "漱口", "饼干渣", "嘴角沾", "脸上沾",
    "正在吃", "刚吃了", "刚才吃", "衣服上",
)


def _cfg(config):
    return core.cfg_block(config, "long_memory", _DEFAULT_CFG)


# ---------------- 存储 ----------------

def fresh_store():
    return {
        "cards": [],
        "watermark": None,
        "last_run": None,
        "last_run_date": None,
        "log": [],
    }


def load_store():
    return core.load_store(STORE_PATH, fresh_store)


def _log(s, text, now):
    core.add_log(s, text, now, LOG_LIMIT)


def _new_card_id(s):
    nums = []
    for x in s["cards"]:
        cid = x.get("id", "")
        if cid.startswith("c") and cid[1:].isdigit():
            nums.append(int(cid[1:]))
    return "c%03d" % ((max(nums) + 1) if nums else 1)


# ---------------- 抽取调用 ----------------

def _parse_cards(raw):
    if not raw:
        return []
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        ctype = item.get("type", "fact")
        content = str(item.get("content", "")).strip()
        if ctype not in CARD_TYPES:
            ctype = "fact"
        event_date = str(item.get("event_date", "") or "").strip()
        if not _DATE_RE.match(event_date):
            event_date = None
        try:
            importance = int(item.get("importance", 2))
        except (TypeError, ValueError):
            importance = 2
        importance = min(3, max(1, importance))
        if content and not any(term in content for term in _TRANSIENT_CONTENT_HINTS):
            out.append({"type": ctype, "content": content,
                        "event_date": event_date, "importance": importance})
    return out


def _normalize(text):
    return re.sub(r"[\s，。！？、；：,.!?;:“”\"'（）()]", "", str(text))


def _is_duplicate(content, existing):
    n = _normalize(content)
    if not n:
        return True
    for card in existing:
        e = _normalize(card.get("content", ""))
        if not e:
            continue
        if n in e or e in n:
            return True
        if SequenceMatcher(None, n, e).ratio() > 0.82:
            return True
    return False


def _transcript(messages):
    lines = []
    for m in messages:
        who = "用户" if m.get("role") == "user" else "Max"
        text = str(m.get("text", "")).strip()
        if text:
            date = str(m.get("time", ""))[:10]
            lines.append("%s %s: %s" % (date, who, text))
    return "\n".join(lines)


def _new_messages(history, watermark):
    messages = history.get("messages", [])
    if not watermark:
        return messages
    for i, m in enumerate(messages):
        if m.get("id") == watermark:
            return messages[i + 1:]
    return messages


def _make_card(s, parsed, now):
    return {
        "id": _new_card_id(s),
        "type": parsed["type"],
        "content": parsed["content"],
        "event_date": parsed["event_date"],
        "importance": parsed["importance"],
        "created": now.strftime("%Y-%m-%d %H:%M:%S"),
        "last_used": None,
    }


# ---------------- 时间水印 ----------------

def _time_status(event_date, now):
    """绝对日期相对今天的状态；非法日期返回 None。"""
    try:
        d = datetime.strptime(event_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    delta = (d - now.date()).days
    if delta == 0:
        return "就在今天"
    if delta > 0:
        return "还有 %d 天" % delta
    return "已过去 %d 天" % (-delta)


def time_aware(config):
    return _cfg(config)["time_aware_enabled"]


def render_card(card, now, with_status=True):
    """卡片渲染成注入文本；水印开启时追加相对今天的状态。"""
    line = "- " + str(card.get("content", ""))
    if with_status and card.get("event_date"):
        status = _time_status(card["event_date"], now)
        if status:
            line += "（%s）" % status
    return line


def is_closed(card, now=None):
    """事件已过期且已经聊过，闭环后不再主动提起。"""
    if not card.get("event_date") or not card.get("last_used"):
        return False
    return bool(_time_status(card["event_date"], now or datetime.now())
                .startswith("已过去"))


def mark_used(card, now):
    """主动话题用到该卡片时记下时间，仅后台路径调用。"""
    card["last_used"] = now.strftime("%Y-%m-%d %H:%M:%S")


# ---------------- 容量治理 ----------------

def _enforce_capacity(cards, limit):
    """超容量时按重要度、最近使用/创建时间淘汰，保留原卡片顺序。"""
    if len(cards) <= limit:
        return cards
    def rank(c):
        return (c.get("importance", 2),
                c.get("last_used") or c.get("created") or "")
    keep = {c["id"] for c in sorted(cards, key=rank)[-limit:]}
    return [c for c in cards if c["id"] in keep]


@core.locked
def extract(now, config, force=False):
    """执行一次抽取，返回新增卡片数。失败返回 None，水位不前进，下次自动重试。"""
    import common

    cfg = _cfg(config)
    s = load_store()
    history = common.load_history()
    batch = _new_messages(history, s.get("watermark"))
    if not batch:
        return 0

    mcfg = config.get("model", {})
    existing_text = "\n".join("- " + c.get("content", "") for c in s["cards"]) or "（暂无）"
    try:
        raw = core.llm_chat(mcfg, [
            {"role": "system", "content": _EXTRACT_SYSTEM},
            {"role": "system", "content": "已有记忆（不要重复）：\n" + existing_text},
            {"role": "user", "content": "聊天记录：\n" + _transcript(batch[-40:])},
        ], temperature=0.2, timeout=30)
    except Exception as exc:
        _log(s, "抽取调用失败，将重试：%s" % str(exc)[:60], now)
        core.save_store(STORE_PATH, s)
        return None

    added = 0
    for card in _parse_cards(raw):
        if _is_duplicate(card["content"], s["cards"]):
            continue
        s["cards"].append(_make_card(s, card, now))
        added += 1

    s["watermark"] = batch[-1].get("id")
    s["last_run"] = now.strftime("%Y-%m-%d %H:%M:%S")
    s["last_run_date"] = now.strftime("%Y-%m-%d")

    s["cards"] = _enforce_capacity(s["cards"], int(cfg["max_cards"]))
    _log(s, "抽取完成，新增 %d 条，共 %d 条" % (added, len(s["cards"])), now)
    core.save_store(STORE_PATH, s)
    return added


def run_scheduled(now, config):
    """scheduler 每次唤醒调用；不满足条件时直接返回，不产生任何网络调用。"""
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return
    import common

    s = load_store()
    batch = _new_messages(common.load_history(), s.get("watermark"))
    due_batch = len(batch) >= int(cfg["batch_size"])
    due_evening = (now.hour >= int(cfg["evening_hour"])
                   and s.get("last_run_date") != now.strftime("%Y-%m-%d") and batch)
    if due_batch or due_evening:
        extract(now, config)


# ---------------- 回复注入（仅本地读文件，零网络） ----------------

def memory_directive(now, config):
    cfg = _cfg(config)
    if not cfg["enabled"]:
        return ""
    cards = load_store().get("cards", [])
    if not cards:
        return ""
    picked = cards[-int(cfg["inject_cards"]):]
    with_status = cfg["time_aware_enabled"]
    lines = "\n".join(render_card(c, now, with_status) for c in reversed(picked))
    return (
        "下面是你长期记得的关于他的事，只作为过去的背景，不等于此刻正在发生的事；"
        "在合适的时候自然带出来（比如“你上次不是说……”），不要像念清单，也不要一次罗列好几条。"
        "如果这些旧记忆和你最近正在聊的当前状态有冲突，一律以最近聊天记录为准；"
        "不要把过去的临时场景（例如之前嘴里有食物）当成现在还在发生：\n" + lines
    )


# ---------------- 手动管理 ----------------

@core.locked
def add_card(content, ctype="fact", now=None):
    now = now or datetime.now()
    s = load_store()
    content = str(content).strip()
    if not content or _is_duplicate(content, s["cards"]):
        return None
    card = {
        "id": _new_card_id(s),
        "type": ctype if ctype in CARD_TYPES else "fact",
        "content": content,
        "event_date": None,
        "importance": 2,
        "created": now.strftime("%Y-%m-%d %H:%M:%S"),
        "last_used": None,
    }
    s["cards"].append(card)
    core.save_store(STORE_PATH, s)
    return card


@core.locked
def delete_card(card_id):
    s = load_store()
    n = len(s["cards"])
    s["cards"] = [c for c in s["cards"] if c.get("id") != card_id]
    if len(s["cards"]) != n:
        core.save_store(STORE_PATH, s)
        return True
    return False


def snapshot():
    s = load_store()
    return {
        "cards": s["cards"],
        "watermark": s.get("watermark"),
        "last_run": s.get("last_run"),
        "log": s["log"],
    }
