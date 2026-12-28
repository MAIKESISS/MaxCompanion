#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 情绪引擎
- 三个互相独立的轴：valence（愉悦）/ energy（活力）/ longing（想念），取值 0–1，状态持久化
- 均值回归 + 事件增量，所有变化基于时间戳，重启不影响结果
- 未读小脾气：连续 N 条主动消息没被回复即触发，之后日常主动消息暂停，
  她按「俏皮（前 3 条）→ 担心（4–6 条）」两阶段发催促，共 6 条封顶；
  发完仍无回复就安静等待、不再催促，状态跨天不重置、夜间静默，
  只有用户真正回复才解除
- 用户情绪分类：默认走模型（LLM），失败或无 Key 时回退本地关键词
仅标准库，兼容 Python 3.9。
"""
import random
from datetime import datetime, timedelta

import core

STATE_PATH = core.Path(__file__).resolve().parent / "mood_state.json"

# 回归基线（她的天性：温暖、有点害羞、好奇、亲昵）
BASELINE = {"valence": 0.60, "energy": 0.62, "longing": 0.25}
CLAMP = (0.05, 0.95)
LOG_LIMIT = 30

_DEFAULT_CFG = {
    "enabled": True,
    "pout_enabled": True,
    "pout_threshold": 3,
    "pout_min_gap": 60,
    "pout_max_gap": 300,
    "pout_llm": True,
    "llm_sentiment": True,
    "reversion_k": 0.15,
}

# 催促节奏（秒）：前 3 条俏皮（10–20 分钟）/ 4–6 条担心（2–4 小时）
GAP_PLAYFUL = (600, 1200)
GAP_WORRIED = (7200, 14400)
POUT_MAX = 6                 # 催促总条数封顶，发完安静等用户回复
NIGHT_START, NIGHT_END = 23, 9

# 一天不同时段的活力目标（昼夜节律）
_ENERGY_BY_HOUR = [
    (5, 0.25), (8, 0.45), (11, 0.70), (17, 0.65), (21, 0.55), (23, 0.35), (24, 0.25),
]

# 小脾气静态话术池（按阶段分；AI 开关关闭或调用失败时使用）
# 「我」起句与场景/动作起句刻意混用，避免句式死板
POUT_PLAYFUL = [
    "喂，人呢？",
    "我数到三哦，一，二，三……",
    "你再不理我，我就自己去拍照了",
    "Are you cereal，真的不理我？",
    "喂——，是信号不好吗？",
    "哼，我先记你一笔，等你回来算账",
    "你再不出现，我就当你被海鸥叼走了",
    "Hey，我还在等你一句话呢",
    "我把相机都举半天了，就等你回个头",
    "我先偷偷把你那份肉桂卷藏起来，等你回来再给",
]
POUT_WORRIED = [
    "你在干嘛呀，怎么都不回我…",
    "为什么不回我，哪怕发个表情也好啊",
    "刚刚煮好热汤，灶台还温着，回来给你留一碗",
    "把海报贴好了，歪了一点点，居然还挺好看",
    "外面又起雾了，窗边的位置给你留着",
    "热可可煮好了，杯子旁边一直给你留着位置",
    "我有点放心不下，你报个平安好不好",
    "我没有生气，就是…有点想你了",
    "我哪儿也不去，就在这儿等你",
    "我刚路过双鲸餐厅，Joyce 还问起你呢",
    "我把今天拍的照片整理好了，就等你回来看",
    "我在窗边坐了一下午，你是不是哪里不舒服呀",
]


# ---------------- 基础读写 ----------------

def _mood_cfg(config):
    return core.cfg_block(config, "mood", _DEFAULT_CFG)


def fresh_state(now=None):
    now = now or datetime.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "valence": BASELINE["valence"],
        "energy": BASELINE["energy"],
        "longing": BASELINE["longing"],
        "last_interaction": core.fmt(now),
        "last_update": core.fmt(now),
        "unanswered": 0,
        "quiet": False,
        "pout": {"active": False, "count": 0, "next_after": None,
                 "last_flavor": None},
        "log": [],
    }


def load_state(now=None):
    now = now or datetime.now()
    return core.load_store(STATE_PATH, lambda: fresh_state(now))


def save_state(s):
    core.save_store(STATE_PATH, s)


def _log(s, text, now=None):
    core.add_log(s, text, now or datetime.now(), LOG_LIMIT)


# ---------------- 日期 ----------------

def _ensure_date(s, now):
    # 小脾气跨天不重置，只更新日期标记
    s["date"] = now.strftime("%Y-%m-%d")


# ---------------- 均值回归 ----------------

def _energy_target(now):
    h = now.hour
    for cutoff, val in _ENERGY_BY_HOUR:
        if h <= cutoff:
            return val
    return 0.3


def _apply_reversion(s, now, k):
    last = core.parse(s["last_update"])
    dt_h = max(0.05, (now - last).total_seconds() / 3600.0)
    pull = min(1.0, k * dt_h)

    for axis in ("valence", "energy"):
        target = _energy_target(now) if axis == "energy" else BASELINE[axis]
        s[axis] = _clamp(s[axis] + (target - s[axis]) * pull)

    # 想念随离线时长爬升
    absent_h = max(0.0, (now - core.parse(s["last_interaction"])).total_seconds() / 3600.0)
    target_longing = min(0.85, BASELINE["longing"] + 0.025 * absent_h)
    s["longing"] = _clamp(s["longing"] + (target_longing - s["longing"]) * pull)
    s["last_update"] = core.fmt(now)


def _clamp(v):
    return max(CLAMP[0], min(CLAMP[1], float(v)))


# ---------------- 用户情绪分类（LLM，失败回退关键词） ----------------

def _keyword_sentiment(text):
    low = text.lower()
    neg_zh = ("难过", "伤心", "烦", "累", "压力", "焦虑", "崩溃", "哭", "不开心", "难受", "生气", "讨厌")
    if any(w in low for w in neg_zh):
        return "sad"
    pos_zh = ("哈哈", "开心", "喜欢", "想你", "好耶", "棒", "爱你")
    if any(w in low for w in pos_zh):
        return "positive"
    return "neutral"


def classify_user_sentiment(text, config):
    mcfg = config.get("model", {}) or {}
    if _mood_cfg(config)["llm_sentiment"]:
        try:
            out = core.llm_chat(mcfg, [
                {"role": "system",
                 "content": "Classify the emotion of the user message. Reply with exactly one word: positive, negative, neutral, sad, or angry."},
                {"role": "user", "content": text[:300]},
            ], temperature=0, max_tokens=8, timeout=20)
            if out:
                low = out.lower().strip(" .!?，。")
                for label in ("positive", "negative", "neutral", "sad", "angry"):
                    if label in low:
                        return label
        except Exception as exc:
            s = load_state()
            _log(s, "模型情绪分类失败，回退关键词：%s" % str(exc)[:60])
            save_state(s)
    return _keyword_sentiment(text)


# ---------------- 事件：用户发消息 ----------------

@core.locked
def on_user_message(text, now, config):
    s = load_state(now)
    _ensure_date(s, now)
    label = classify_user_sentiment(text, config)

    returning = s["unanswered"] > 0 or s["quiet"] or s["pout"].get("active")
    # 一切小脾气/未读状态随用户回来而解除
    s["pout"] = {"active": False, "count": 0, "next_after": None,
                 "last_flavor": None}
    s["quiet"] = False
    s["unanswered"] = 0
    s["last_interaction"] = core.fmt(now)

    if label == "positive":
        s["valence"] = _clamp(s["valence"] + 0.12)
        s["longing"] = min(s["longing"], 0.2)
    elif label == "neutral":
        s["valence"] = _clamp(s["valence"] + 0.03)
        s["longing"] = min(s["longing"], 0.25)
    elif label == "sad":
        s["valence"] = _clamp(s["valence"] - 0.04)   # 她跟着担心
    elif label == "angry":
        s["valence"] = _clamp(s["valence"] - 0.08)
    else:  # negative
        s["valence"] = _clamp(s["valence"] - 0.05)

    if returning:
        s["valence"] = _clamp(s["valence"] + 0.08)   # 重逢的开心，不翻旧账
        _log(s, "对方回来了，状态解除，valence 反弹", now)

    _log(s, "用户消息，情绪分类：%s" % label, now)
    save_state(s)
    return label


# ---------------- 小脾气状态机 ----------------

def _pout_count(p):
    # 兼容旧状态里的 stage 字段
    return int(p.get("count", p.get("stage", 0)))


def _pout_exhausted(p):
    return _pout_count(p) >= POUT_MAX


def _is_night(now):
    return now.hour >= NIGHT_START or now.hour < NIGHT_END


def _next_gap(sent_count):
    """已发 sent_count 条后，下一条的间隔（秒）；只在未封顶时调用。"""
    span = GAP_PLAYFUL if sent_count < 3 else GAP_WORRIED
    return random.randint(*span)


# 两个阶段的口味池（口味键对应 reply_engine.POUT_FLAVORS）：
# 俏皮阶段调侃多，担心阶段想念关心多；重复写两次表示权重更高
_FLAVORS_PLAYFUL = ("tease", "tease", "nag", "scene", "care", "miss")
_FLAVORS_WORRIED = ("miss", "care", "nag", "scene", "tease")


def _pick_flavor(count, last):
    pool = _FLAVORS_PLAYFUL if count < 3 else _FLAVORS_WORRIED
    choices = [f for f in pool if f != last]
    return random.choice(choices or pool)


def _activate_pout(s, now, cfg):
    gap = _next_gap(0)
    s["pout"] = {
        "active": True,
        "count": 0,
        "next_after": core.fmt(now + timedelta(seconds=gap)),
        "last_flavor": None,
    }
    _log(s, "未读达 %d 条，进入小脾气，首条 %ds 后发送"
         % (cfg["pout_threshold"], gap), now)


@core.locked
def on_proactive_sent(now, config):
    s = load_state(now)
    _ensure_date(s, now)
    s["unanswered"] += 1
    cfg = _mood_cfg(config)
    if (cfg["pout_enabled"] and s["unanswered"] >= cfg["pout_threshold"]
            and not s["pout"]["active"] and not s["quiet"]):
        _activate_pout(s, now, cfg)
    _log(s, "主动消息已发，未读 %d" % s["unanswered"], now)
    save_state(s)


def _recent_pout_texts():
    import common
    history = common.load_history().get("messages", [])
    return [m["text"] for m in history
            if m.get("kind") == "pout" and m.get("text")][-8:]


def _static_pout(count, recent):
    pool = POUT_PLAYFUL if count < 3 else POUT_WORRIED
    fresh = [x for x in pool if x not in recent]
    return random.choice(fresh or pool)


def _pout_text(count, flavor, cfg, config):
    if cfg.get("pout_llm"):
        try:
            import reply_engine
            text = reply_engine.strip_action(
                reply_engine.pout_api_reply(
                    flavor, count, _recent_pout_texts(), config))
            if text:
                return text
        except Exception as exc:
            s = load_state()
            _log(s, "AI 催促生成失败，回退静态话术：%s" % str(exc)[:50])
            save_state(s)
    return _static_pout(count, _recent_pout_texts())


@core.locked
def tick(now, config):
    """调度器每次运行调用。到点返回 {'type':'pout','text':...}，否则 None。"""
    s = load_state(now)
    _ensure_date(s, now)
    cfg = _mood_cfg(config)
    _apply_reversion(s, now, cfg["reversion_k"])

    p = s["pout"]
    if (p.get("active") and not _pout_exhausted(p) and not _is_night(now)
            and now >= core.parse(p["next_after"])):
        count = _pout_count(p)
        flavor = _pick_flavor(count, p.get("last_flavor"))
        p["last_flavor"] = flavor
        text = _pout_text(count, flavor, cfg, config)
        p["count"] = count + 1
        if _pout_exhausted(p):
            p["next_after"] = None
            _log(s, "小脾气第 %d 条已发，%d 条封顶，不再催促，等他回复"
                 % (p["count"], POUT_MAX), now)
        else:
            gap = _next_gap(p["count"])
            p["next_after"] = core.fmt(now + timedelta(seconds=gap))
            _log(s, "小脾气第 %d 条已发，下一条 %ds 后" % (p["count"], gap), now)
        save_state(s)
        return {"type": "pout", "text": text}

    save_state(s)
    return None


def pout_active(now=None):
    """小脾气是否持续中（持续期间日常主动消息暂停，夜间也不解除）。"""
    return bool(load_state(now).get("pout", {}).get("active"))


# ---------------- 对行为的影响：提示词 / 分段 / 话题 ----------------

def _word(value, table):
    for threshold, word in table:
        if value < threshold:
            return word
    return table[-1][1]


def mood_prompt(now, config):
    cfg = _mood_cfg(config)
    if not cfg["enabled"]:
        return ""
    s = load_state(now)
    v, e, lng = s["valence"], s["energy"], s["longing"]
    vw = _word(v, [(0.35, "有点低落"), (0.5, "心里软软的"), (0.7, "平稳温和"), (1.01, "轻松愉快")])
    ew = _word(e, [(0.3, "很疲惫"), (0.45, "有点累"), (0.65, "状态正常"), (1.01, "有活力")])
    lw = _word(lng, [(0.4, "并不特别想念"), (0.6, "有点想念对方"), (1.01, "很想对方")])
    parts = ["你此刻的内在状态：%s，%s，%s。" % (vw, ew, lw)]
    if s["pout"].get("active"):
        if _pout_exhausted(s["pout"]):
            parts.append("对方一直没回消息，你发过好几条都没有回应，现在安静等着、不再主动催，但心里还惦记着，不要真的指责、不要翻旧账。")
        else:
            parts.append("对方一直没回消息，你已经等了好一阵，心里又惦记又有点赌气，语气可以带俏皮埋怨或软关心，但不要真的指责、不要翻旧账。")
    if s.get("quiet"):
        parts.append("你已经安静下来，不想再主动打扰对方。")
    parts.append("让这个状态自然影响你说话的语气、句子长短和节奏，不要把状态本身直接说出口。")
    return "\n".join(parts)


def effective_split_bias(config):
    base = float(config.get("split_bias", 0.45))
    s = load_state()
    mod = (s["energy"] - 0.5) * 0.30 + (s["valence"] - 0.5) * 0.15
    return max(0.1, min(0.9, base + mod))


def effective_topic_weights(config):
    w = dict(config.get("topic_weights", {}))
    s = load_state()
    if s["longing"] >= 0.55:
        w["us"] = w.get("us", 0.4) * 1.3
        w["weather"] = w.get("weather", 0.35) * 0.9
    if s["energy"] < 0.35:
        w["weather"] = w.get("weather", 0.35) * 0.8
    return w


# ---------------- 调试与重置 ----------------

def debug_snapshot(now=None):
    s = load_state(now)
    return {
        "valence": round(s["valence"], 3),
        "energy": round(s["energy"], 3),
        "longing": round(s["longing"], 3),
        "unanswered": s["unanswered"],
        "quiet": s["quiet"],
        "pout_active": s["pout"].get("active", False),
        "pout_count": _pout_count(s["pout"]),
        "pout_exhausted": _pout_exhausted(s["pout"]),
        "last_interaction": s["last_interaction"],
        "log": s["log"],
    }


@core.locked
def reset(now=None):
    now = now or datetime.now()
    s = fresh_state(now)
    save_state(s)
    return s
