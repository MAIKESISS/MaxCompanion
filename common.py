#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 共享逻辑：配置 / 天气 / 新闻 / 日程 / 选消息 / 通知 / 记忆 / 聊天记录
所有外部请求都做容错，失败时回退到普通消息池，保证通知一定能发出。
兼容系统自带 Python 3.9（仅标准库）。
"""
import json
import os
import random
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import reply_engine
import mood
import long_memory
import core

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
MESSAGES_PATH = BASE / "messages.json"
TEMPLATES_PATH = BASE / "templates.json"
MEMORY_PATH = BASE / "memory.json"
SCHEDULE_PATH = BASE / "schedule.json"
CHAT_HISTORY_PATH = BASE / "chat_history.json"
LIFE_EVENTS_PATH = BASE / "life_events.json"
NOTIFIER_APP = BASE / "MaxNotifier.app"

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X) MaxCompanion/1.0"

# 主动话题方向（新增话题只改这一处 + 对应 context/brief）
TOPICS = ("weather", "people", "us", "memory")

# 主动消息扩展开关（记忆话题 / 生活碎片）
PROACTIVE_DEFAULT = {
    "memory_topic_enabled": True,
    "life_fragment_enabled": True,
    "fragment_share": 0.5,
}


def proactive_cfg(config):
    return core.cfg_block(config, "proactive", PROACTIVE_DEFAULT)


# ---------------- 基础读写 ----------------
def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default if default is not None else {}


def save_json(path, data):
    """原子写入，避免多进程并发或崩溃导致文件损坏。"""
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, p)


def load_config():
    return load_json(CONFIG_PATH, {})


# ---------------- 时段 ----------------
def time_bucket(hour):
    if 6 <= hour < 11:
        return "morning"
    if 11 <= hour < 18:
        return "afternoon"
    if 18 <= hour < 23:
        return "evening"
    return "night"


# ---------------- 天气 ----------------
def weather_category(code):
    code = int(code)
    if code in (0, 1):
        return "clear"
    if code == 2:
        return "partly"
    if code == 3:
        return "overcast"
    if code in (45, 48):
        return "fog"
    if code >= 51:  # 各类降水 / 雷雨
        return "rain"
    return "overcast"


def get_weather(config):
    wcfg = config.get("weather", {})
    if not wcfg.get("enabled", True):
        return None
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={wcfg.get('latitude', 22.3193)}"
        f"&longitude={wcfg.get('longitude', 114.1694)}"
        "&current=temperature_2m,weather_code,precipitation,is_day"
        "&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        cur = data["current"]
        return {
            "category": weather_category(cur["weather_code"]),
            "temp": round(float(cur["temperature_2m"])),
            "code": cur["weather_code"],
        }
    except Exception:
        return None


# ---------------- 新闻 ----------------
def get_news_titles(config):
    ncfg = config.get("news", {})
    if not ncfg.get("enabled", True):
        return []
    url = ncfg.get("rss", "")
    if not url:
        return []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        titles = []
        for item in root.iter("item"):
            title_el = item.find("title")
            if title_el is not None and title_el.text:
                t = title_el.text.strip()
                if 6 <= len(t) <= 80:
                    titles.append(t)
        return titles[:20]
    except Exception:
        return []


# ---------------- 日程 ----------------
def today_plans(config, now):
    weekday = now.isoweekday()  # 1=周一 ... 7=周日
    out = []
    for item in config.get("my_schedule", []):
        if weekday in item.get("days", []):
            plan = item.get("plan", "").strip()
            if plan:
                out.append(plan)
    return out


# ---------------- 通知 ----------------
def _applescript_escape(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def notify(body, title="Max"):
    """无点击回调的兜底通知。"""
    script = (
        f'display notification "{_applescript_escape(body)}" '
        f'with title "{_applescript_escape(title)}" sound name "Glass"'
    )
    result = subprocess.run(
        ["osascript", "-e", script], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise RuntimeError("osascript: " + result.stderr.strip())


def notify_clickable(body, msg_id, url, title="Max"):
    """优先用原生 MaxNotifier（点击可跳转），不存在则回退 osascript。"""
    if NOTIFIER_APP.exists():
        result = subprocess.run(
            [
                "open", str(NOTIFIER_APP), "--args",
                "--title", title, "--body", body,
                "--id", msg_id, "--url", url,
            ],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            return
    notify(body, title)


# ---------------- 聊天记录 ----------------
def load_history():
    return load_json(CHAT_HISTORY_PATH, {"messages": []})


@core.locked
def add_message(role, text, kind=None, event=None, image=None):
    history = load_history()
    existing_ids = {m.get("id") for m in history["messages"]}
    new_id = None
    while not new_id or new_id in existing_ids:
        new_id = ("m" + datetime.now().strftime("%Y%m%d%H%M%S")
                  + str(random.randint(100, 999)))
    msg = {
        "id": new_id,
        "role": role,
        "text": text,
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if kind:
        msg["kind"] = kind
    if event:
        msg["event"] = event
    if image:
        msg["image"] = image
    history["messages"].append(msg)
    save_json(CHAT_HISTORY_PATH, history)
    return msg


# ---------------- 选消息 ----------------
def _fill(template, mapping):
    text = template
    for key, val in mapping.items():
        text = text.replace("{" + key + "}", str(val))
    return text


def build_message(config=None, now=None):
    now = now or datetime.now()
    config = config or load_config()
    messages = load_json(MESSAGES_PATH, {})
    templates = load_json(TEMPLATES_PATH, {})
    memory = load_json(MEMORY_PATH, {"recent": [], "recent_limit": 12})

    plans = today_plans(config, now)
    weather = get_weather(config)
    news_titles = get_news_titles(config)

    kind = "normal"
    text = None

    if plans and random.random() < 0.3:
        tpl = random.choice(templates.get("schedule", []))
        if tpl:
            text = _fill(tpl, {"plan": random.choice(plans)})
            kind = "schedule"

    if text is None and weather and random.random() < config.get("context_prob", 0.6):
        tpls = templates.get("weather", {}).get(weather["category"], [])
        if tpls:
            text = _fill(random.choice(tpls), {"temp": weather["temp"]})
            kind = "weather:" + weather["category"]

    if text is None and news_titles and random.random() < config.get("news_prob", 0.3):
        tpls = templates.get("news", [])
        if tpls:
            text = _fill(random.choice(tpls), {"news": random.choice(news_titles)})
            kind = "news"

    if text is None:
        bucket = time_bucket(now.hour)
        candidates = list(messages.get(bucket, [])) + list(messages.get("any", []))
        if not candidates:
            raise RuntimeError("消息池为空")
        recent = memory.get("recent", [])
        fresh = [m for m in candidates if m not in recent]
        if not fresh:
            fresh = candidates
        text = random.choice(fresh)
        kind = "normal:" + bucket

    return text, kind


CAST = [
    {"name": "Chloe", "cn": "克洛伊", "hint": "她在废品场修那辆旧卡车，会拉着你递工具、跟你吐槽 David，嘴硬心软"},
    {"name": "Warren", "cn": "沃伦", "hint": "他在摆弄科学小玩意或看老电影，见到你会尬笑着跟你聊半天"},
    {"name": "Kate", "cn": "凯特", "hint": "她在安静画画或看书，会温柔地跟你分享刚画的小东西"},
    {"name": "Alyssa", "cn": "阿丽莎", "hint": "她又靠墙待着，刚差点被什么小麻烦波及，会跟你无奈地吐槽"},
    {"name": "Justin", "cn": "贾斯丁", "hint": "他在 American Rust 玩滑板，聊起滑板动作就拉着你说个不停"},
    {"name": "Trevor", "cn": "特雷弗", "hint": "他在旁边反复练一个滑板动作，会喊你帮忙看有没有成功"},
    {"name": "Dana", "cn": "达娜", "hint": "她在张罗啦啦队或校园活动，会风风火火地跟你讲安排"},
    {"name": "Juliet", "cn": "朱丽叶", "hint": "她在追一条校园新闻，会拉住你问有没有看到什么线索"},
    {"name": "Stella", "cn": "斯特拉", "hint": "她在图书馆看书，说话直接，会毫不客气地评论你手里的书"},
    {"name": "Brooke", "cn": "布鲁克", "hint": "她在摆弄无人机之类的新科技小玩意，会兴冲冲给你演示"},
    {"name": "Zack", "cn": "扎克", "hint": "他刚训练完一身汗，会大大咧咧跟你打招呼、讲训练的事"},
    {"name": "Logan", "cn": "洛根", "hint": "他又在开谁的玩笑、爱出风头，可能刚闹完一场"},
    {"name": "Hayden", "cn": "海登", "hint": "他在公共区和人闲聊，会随和地拉你加入话题"},
    {"name": "Evan", "cn": "埃文", "hint": "他举着相机在校园里抓拍，会跟你交换拍照的心得"},
    {"name": "Taylor", "cn": "泰勒", "hint": "她跟 Victoria 她们待在一起，会跟你小声说她们那边的事"},
    {"name": "Daniel", "cn": "丹尼尔", "hint": "他在角落安静画画，会腼腆地给你看刚画的草稿"},
    {"name": "Joyce", "cn": "乔伊斯", "hint": "她在双鲸餐厅忙前忙后，会给你塞吃的、温柔地问你近况"},
    {"name": "David", "cn": "大卫", "hint": "他板着脸巡逻或检查摄像头，会过来跟你强调一遍规矩"},
    {"name": "Samuel", "cn": "塞缪尔", "hint": "他在浇花、对着植物自言自语，会跟你讲每株植物的脾气"},
    {"name": "Frank", "cn": "弗兰克", "hint": "他在房车那边待着，带着狗 Pompidou，会跟你冷淡地搭两句话"},
    {"name": "Victoria", "cn": "维多利亚", "hint": "她摆出一副高傲的样子，话里带刺地跟你客套，其实心里没底"},
]

# 第一人称互动口吻框架（随机挑一个，锚定「真实互动」而不是猜测）
PEOPLE_FRAMES = (
    "刚和{name}聊了两句，{name}说……",
    "我刚和{name}一起……",
    "{name}刚才跑来跟我讲……",
    "我亲眼看到{name}在……",
    "刚路过的时候，{name}正……，还跟我打了个招呼",
    "和{name}待了一会儿，我们……",
)


def pick_person():
    """随机挑一个人物，优先避开最近已经聊过的人。"""
    memory = load_json(MEMORY_PATH, {})
    recent_text = " ".join(memory.get("recent", []))
    candidates = [
        p for p in CAST
        if p["name"] not in recent_text and p["cn"] not in recent_text
    ]
    return random.choice(candidates or CAST)


def load_life_events():
    data = load_json(LIFE_EVENTS_PATH, {})
    return data.get("events", [])


def pick_life_event():
    events = load_life_events()
    if not events:
        return None
    return random.choice(events)


def _weighted_pick(weight_map, choices, default):
    """按权重随机挑一个；权重全为 0 时等概率，抽签落空返回 default。"""
    values = []
    for t in choices:
        try:
            values.append(max(0.0, float(weight_map.get(t, 0.34))))
        except (TypeError, ValueError):
            values.append(0.34)
    if sum(values) <= 0:
        values = [1.0] * len(choices)
    target = random.random() * sum(values)
    cumulative = 0.0
    for t, w in zip(choices, values):
        cumulative += w
        if target <= cumulative:
            return t
    return default


def pick_topic(config, choices=None):
    """按 topic_weights 对主动话题做加权随机；choices 限定本次可选话题。"""
    return _weighted_pick(config.get("topic_weights", {}),
                          choices or TOPICS, "us")


def build_proactive_context(config, now, topic):
    """只给本次话题方向需要的情境，避免一条消息塞太多。"""
    parts = [
        f"现在是 {now.strftime('%Y-%m-%d %H:%M')}，"
        f"时段：{time_bucket(now.hour)}"
    ]
    if topic == "weather":
        weather = get_weather(config)
        if weather:
            parts.append(
                f"天气：{weather['category']}，气温 {weather['temp']}°C"
            )
    elif topic == "people":
        person = pick_person()
        parts.append(
            f"本次请聊这个人：{person['name']}（{person['cn']}）。{person['hint']}"
        )
        frame = random.choice(PEOPLE_FRAMES).format(name=person["name"])
        parts.append("口吻参考（按这个第一人称方向自己展开，不要照抄）：" + frame)
        parts.append("只讲你和他/她之间一件真实发生的小事：他对你说了什么、你们一起做了什么，或你亲眼看到他做了什么，不要同时提别人。")
        parts.append("禁止猜测句式：不要用“我猜”“你猜”“猜猜”“会不会”“是不是”“可能在”，你是当事人，不是在猜他在干嘛。")
    elif topic == "memory":
        store = long_memory.load_store()
        cards = store.get("cards", [])
        open_cards = [c for c in cards if not long_memory.is_closed(c, now)]
        card = random.choice(open_cards or cards)
        long_memory.mark_used(card, now)
        core.save_store(long_memory.STORE_PATH, store)
        line = long_memory.render_card(
            card, now, long_memory.time_aware(config))
        parts.append("你长期记得这件事：" + line[2:])
        parts.append("这次主动围绕这件事发一条：跟进你们的约定、提起他之前说过的话，或在相关的日子问候。用你本人的语气自然带出来，不要原样复述这条记录。")
    else:  # us
        pcfg = proactive_cfg(config)
        share = float(pcfg["fragment_share"])
        if pcfg["life_fragment_enabled"] and random.random() < share:
            event = pick_life_event()
            if event:
                parts.append("本次分享你自己的一件生活小事，方向：" + event["prompt"])
                parts.append("结合当下天气和时间补充具体细节，像随口分享。")
            else:
                parts.append("本次聊你和他之间的一件小事或一句关心，自然简短。")
        else:
            plans = today_plans(config, now)
            if plans:
                parts.append("他今天的日程：" + "、".join(plans))
    return "\n".join(parts)


def build_proactive_message(config, now=None):
    """每次只选一个话题方向，让 AI 生成简短聚焦的一条；失败回退消息池。"""
    now = now or datetime.now()
    pcfg = proactive_cfg(config)
    choices = list(TOPICS)
    if not pcfg["memory_topic_enabled"] or not long_memory.load_store().get("cards"):
        choices.remove("memory")
    weighted = {**config, "topic_weights": mood.effective_topic_weights(config)}
    topic = pick_topic(weighted, choices)
    try:
        context_text = build_proactive_context(config, now, topic)
        text = reply_engine.strip_emoji(reply_engine.strip_action(
            reply_engine.proactive_api_reply(topic, context_text, config)))
        if text:
            return text, "proactive:" + topic
    except Exception as exc:
        print("主动消息 AI 生成失败，回退消息池：", exc)
    return build_message(config, now)


@core.locked
def update_memory(text):
    memory = load_json(MEMORY_PATH, {"recent": [], "history_count": 0, "recent_limit": 12})
    recent = memory.get("recent", [])
    limit = memory.get("recent_limit", 12)
    recent.append(text)
    memory["recent"] = recent[-limit:]
    memory["history_count"] = memory.get("history_count", 0) + 1
    memory["last_sent"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_json(MEMORY_PATH, memory)


def count_proactive_today(now=None):
    """统计今天已发出的主动推送条数（不含用户主动聊天产生的回复）。"""
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    history = load_history().get("messages", [])
    return sum(
        1 for m in history
        if m.get("role") == "max"
        and str(m.get("time", ""))[:10] == today
        and str(m.get("kind", "")).startswith("proactive")
    )


def send_one():
    config = load_config()
    limit = max(1, int(config.get("count_per_day", 6)))
    if count_proactive_today() >= limit:
        print("今日主动条数已达上限", limit)
        return None
    text, kind = build_proactive_message(config)
    msg = add_message("max", text, kind=kind)
    port = config.get("port", 8765)
    url = f"http://127.0.0.1:{port}/chat?id={msg['id']}"
    notify_clickable(text, msg["id"], url)
    update_memory(text)
    return msg


def send_pout(text, config=None):
    """小脾气消息：独立 kind，不占每日主动额度，不写发送记忆。"""
    config = config or load_config()
    msg = add_message("max", text, kind="pout")
    port = config.get("port", 8765)
    url = f"http://127.0.0.1:{port}/chat?id={msg['id']}"
    notify_clickable(text, msg["id"], url)
    return msg
