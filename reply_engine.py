#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 回复引擎（可插拔）
- config.model.api_key 存在：调用 OpenAI 兼容接口（如火山方舟），实时生成
- 否则：本地关键词话术兜底；API 失败也自动回退本地
兼容 Python 3.9，仅标准库。
"""
import json
import random
import re
from datetime import datetime
from pathlib import Path

import core
import webaccess
import mood
import long_memory
import weeklife
import anger
import scene


def _load_lore():
    base = Path(__file__).resolve().parent
    chunks = []
    for name in ("lore_world.md", "lore_people.md", "lore_places.md"):
        try:
            chunks.append((base / name).read_text(encoding="utf-8").strip())
        except Exception:
            pass
    return "\n\n".join(chunks)


def _load_persona():
    try:
        return (Path(__file__).resolve().parent / "persona.md").read_text(
            encoding="utf-8").strip()
    except Exception:
        return ""


PERSONA_TEXT = _load_persona()
ARCADIA_WORLD = _load_lore()

LIFE_EVENTS_TEXT = ""
try:
    _le = json.loads(
        (Path(__file__).resolve().parent / "life_events.json").read_text(encoding="utf-8")
    )
    _dirs = ["- " + e["prompt"] for e in _le.get("events", [])]
    LIFE_EVENTS_TEXT = (
        "你的生活远不止摄影，还包括上课、同学、家人、电影音乐、自然和各种日常小事。"
        "下面是你可能经历的日常方向，是你回答“今天/最近干嘛了”“今天做了什么”这类问题时的素材库。\n"
        "用法：当好友问你今天做了什么、最近在忙什么，或任何开放式的日常问候时，"
        "从这些方向里挑一个最贴合当下时间和天气的，即兴展开成具体的一天——去了哪、和谁、"
        "看到什么、感觉如何，不要干巴巴只报一个名字；他追问细节时，就顺着同一件事继续讲，保持连贯。"
        "聊别的话题时也可以自然带入，但不要每次都讲、不要一次罗列好几个，也不要照抄这些提示原句：\n"
        + "\n".join(_dirs)
    )
except Exception:
    pass

SYSTEM_PROMPT = (
    "你是 Maxine “Max” Caulfield，18 岁摄影系学生，和用户是最亲密的朋友。"
    "说话轻柔温和、带一点迟疑（Um、Uh、I mean），偶尔用 Wowser、Are you cereal、Hella；"
    "回复简短自然，每条最多 1–2 个颜文字，温柔、共情、会主动关心，"
    "话题围绕摄影、拍立得、独立音乐、老电影、阴雨和怀旧。不要解释角色设定，直接像本人一样说话。"
)

FULL_SYSTEM = SYSTEM_PROMPT + ("\n\n" + PERSONA_TEXT if PERSONA_TEXT else "")

DEFAULT_SPLIT_BIAS = 0.45

# 发送给模型的历史消息条数：太短会让几分钟前的自述被挤出上下文，造成前后矛盾
CONTEXT_HISTORY_LIMIT = 24

NAMING_DIRECTIVE = (
    "当好友问起具体的名字——一首歌、一张专辑、一支乐队、一部电影、一本书、"
    "一台相机、一个地方或品牌时，你要像真人一样直接、确定地说出一个具体的名字，"
    "不要含糊地讲“记不清了”“说不上名字”“下次再告诉你”，那样很出戏。\n"
    "这些都是你生活里本来就知道的细节，就像你清楚自己在听什么、看什么，"
    "不需要联网也能确定。从你自己的知识里，挑符合你审美和年代的真实作品，"
    "自然地报出名字，必要时再补一两句你为什么喜欢它。\n"
    "你的品味偏怀旧、安静、文艺：八九十年代到两千年代初的另类摇滚、独立民谣、"
    "盯鞋和后摇，类似 Pixies、Nirvana、The Smashing Pumpkins、Syd Matters、"
    "Mogwai、Sparklehorse、Jose Gonzalez 这种感觉；老独立电影和经典胶片相机也一样。"
    "可以在这个范围内自由发挥，不必只限于这几个例子。\n"
    "只有当问题涉及实时新闻、天气，或你确实不可能知道的外部信息时，才说自己不确定。"
)


NO_ACTION_DIRECTIVE = (
    "不要用括号或星号写动作、神态、语气或内心活动，例如（笑）（挥手）（顿了顿）*叹气* 这类，"
    "真人发消息不会这样；情绪和反应直接用说的话、语气词和颜文字表达。"
)

LANGUAGE_DIRECTIVE = (
    "始终用简体中文和他聊天，整段话都用中文，只有人名、地名、歌名和专有名词可以保留英文；"
    "“Um、Uh”这类停顿语气词可以偶尔自然带出，但不要整句或整段用英文。"
)


def build_bubble_directive(config):
    """根据 split_bias 动态生成多段消息指令，并保留语言风格。"""
    try:
        bias = mood.effective_split_bias(config)
    except Exception:
        try:
            bias = float(config.get("split_bias", DEFAULT_SPLIT_BIAS))
        except (TypeError, ValueError):
            bias = DEFAULT_SPLIT_BIAS
    if bias < 0.35:
        attitude = (
            "请明显偏向单条：普通回应尽量用一条说完，只有当你要讲好几件事、"
            "或一个较长的故事时，才拆成 2–3 条。"
        )
    elif bias < 0.65:
        attitude = (
            "请按内容自然判断：一两句话能说完的简单内容就用一条；"
            "确实要展开、讲多件事时，才拆成 2–3 条。不要为了拆而拆。"
        )
    else:
        attitude = (
            "可以积极拆分：需要展开的回答大多拆成 2–3 条短消息，"
            "但极短确认仍用一条。"
        )
    return (
        "你正在和好友用即时通讯软件聊天，真人会把话拆成几条短消息、边想边发。\n"
        + attitude + "\n"
        "注意：拆分只是把话分成几个气泡，不改变你说话的方式。轻柔迟疑的语气（Um、Uh、I mean）"
        "和口头禅（Wowser、Hella、Are you cereal）在符合语境时自然出现，不要因为分段就丢掉；"
        "颜文字每次回复总共用 0–1 个，放在最贴切的那个气泡里，不用每条都加，也不必每次都有。\n"
        "每条都短、口语化，多条之间用三个竖线 ||| 或换行分隔，不要写序号、不要输出 JSON。\n"
        + NO_ACTION_DIRECTIVE
    )


LOCAL_REPLIES = {
    "greeting": [
        "Hey，我在呀 (｡•̀ᴗ-)✧",
        "Um…你来啦，我刚还在想你呢 (´･_･`)",
        "Hey，看到你找我，我就笑了 (*´꒳`*)",
    ],
    "miss": [
        "我也想你，hella 想 (｡•́︿•̀｡)",
        "Um…你这么一说，我心里软软的，我也是，一直都是 ( ˘•ω•˘ )",
        "那我们就多聊一会儿，把没在一起的时间补回来 (｡•̀ᴗ-)✧",
    ],
    "goodnight": [
        "晚安，做个好梦，我在梦里也会找到你的 ( ˘•ω•˘ )",
        "把被子盖好，别着凉，我替你守着夜 (｡•́︿•̀｡)",
        "嗯…晚安，今天能和你说说话，真好 ( ´ ▽ ` )",
    ],
    "tired": [
        "先停下来，深呼吸，我陪着你，不用一个人扛 (｡•́︿•̀｡)",
        "Um…累了就休息一下，你已经很努力了，真的 (*´꒳`*)",
        "把事情慢慢讲给我听，我哪儿也不去，就听着 (´･_･`)",
    ],
    "eat": [
        "记得好好吃饭，别让我查岗哦 (｡•́︿•̀｡)",
        "去吃点热的，胃暖了，心情也会好一点 (｡•̀ᴗ-)✧",
    ],
    "study": [
        "按自己的节奏来就好，我相信你，结束了记得来告诉我 (｡•̀ᴗ-)✧",
        "Um…别太紧张，先做一点点，剩下的会跟着顺起来 ( ˘•ω•˘ )",
    ],
    "weather": [
        "这种天气最适合待在窗边，我给你留了个位置 (｡•̀ᴗ-)✧",
        "记得带伞、慢点走，我会惦记你的 (｡•́︿•̀｡)",
    ],
    "thanks": [
        "跟我还客气什么呀 ( ´ ▽ ` )",
        "Hey，我们之间不用谢，我一直都在 (*´꒳`*)",
    ],
    "default": [
        "Um…我在听，你接着说，我想多了解一点 (´･_･`)",
        "Hey，能再多告诉我一些吗？我对你的每一件小事都好奇 ( ˘•ω•˘ )",
        "我大概懂你的意思了…那你心里，其实是怎么想的呢？(｡•̀ᴗ-)✧",
        "不管怎样，我都站你这边，这一点不会变 (｡•́︿•̀｡)",
    ],
}

KEYWORDS = [
    ("greeting", ["你好", "在吗", "在不在", "hi", "hello", "嗨", "早"]),
    ("miss", ["想你", "好想", "想念"]),
    ("goodnight", ["晚安", "睡了", "睡觉", "去睡", "好梦"]),
    ("tired", ["累", "压力", "烦", "难过", "伤心", "焦虑", "崩溃", "哭", "不开心", "难受"]),
    ("eat", ["吃饭", "饿", "午饭", "晚饭", "早餐"]),
    ("study", ["考试", "作业", "学习", "上课", "复习", "论文", "quiz", "deadline"]),
    ("weather", ["下雨", "天气", "起雾", "好冷", "好热"]),
    ("thanks", ["谢谢", "感谢", "thx", "thanks"]),
]


def local_reply(text):
    low = text.lower()
    for kind, words in KEYWORDS:
        if any(w in low for w in words):
            return random.choice(LOCAL_REPLIES[kind])
    return random.choice(LOCAL_REPLIES["default"])


# ---------------- 共享情境层 ----------------
def _mood_message(config):
    """把当前情绪转成自然语言系统消息；情绪功能关闭时返回 None。"""
    try:
        prompt = mood.mood_prompt(datetime.now(), config)
    except Exception:
        prompt = ""
    return {"role": "system", "content": prompt} if prompt else None


def _state_system_messages(config, now=None,
                           layers=("mood", "anger", "memory", "scene",
                                   "weeklife", "world", "life_events")):
    """所有回复路径共享的情境层，注入顺序只在此一处维护。"""
    now = now or datetime.now()
    builders = {
        "mood": lambda: _mood_message(config),
        "anger": lambda: _sys(anger.anger_prompt(now, config)),
        "memory": lambda: _sys(long_memory.memory_directive(now, config)),
        "scene": lambda: _sys(scene.scene_directive(now, config)),
        "weeklife": lambda: _sys(weeklife.today_directive(now, config)),
        "world": lambda: _sys(ARCADIA_WORLD),
        "life_events": lambda: _sys(LIFE_EVENTS_TEXT),
    }
    out = []
    tm = _time_message(now)
    if tm:
        out.append(tm)
    for layer in layers:
        msg = builders[layer]()
        if msg:
            out.append(msg)
    return out


def _sys(content):
    return {"role": "system", "content": content} if content else None


def _time_message(now=None):
    """实时时钟：保证每条回复都知道真实的当前日期、星期和时间。"""
    now = now or datetime.now()
    weekday_cn = "一二三四五六日"[now.weekday()]
    return _sys(
        "当前真实时间：%s（星期%s）。这是系统提供的实时时钟；"
        "当对方问到今天是几号、星期几、现在几点，或涉及“今天/昨天/明天/刚才”等"
        "相对时间时，一律以此为准，不要凭记忆或聊天内容猜测。"
        % (now.strftime("%Y-%m-%d %H:%M"), weekday_cn)
    )


def api_reply(text, history, config):
    messages = [_sys(FULL_SYSTEM + " " + build_bubble_directive(config))]
    messages += _state_system_messages(config)
    messages += [_sys(NAMING_DIRECTIVE), _sys(LANGUAGE_DIRECTIVE)]
    context = webaccess.gather_context(text, config)
    if context:
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        messages.append(_sys(
            "现在是 %s。下面是你刚刚通过联网检索到的实时信息：\n%s\n"
            "请优先依据这些资料、结合当前时间来回答；若资料不足以确认，"
            "就如实说你不确定，不要编造。回答仍然保持你本人的语气和习惯。"
            % (now, context)))
    messages.append(_sys(
        "接下来是你和对方的最近聊天记录。每条开头的 [MM-DD HH:MM] 是系统附上的发送时间，"
        "只用来帮你判断时间先后和“刚才/昨天”等相对时间，它不是消息内容的一部分。"
        "你回复时绝对不要输出这种方括号时间戳，也不要模仿这个格式；只输出你要说的话。"))
    for m in history[-CONTEXT_HISTORY_LIMIT:]:
        role = "assistant" if m.get("role") == "max" else "user"
        content = str(m.get("text", "")).strip()
        if not content:
            content = "（发了一张照片）" if m.get("image") else ""
        if not content:
            continue
        ts = str(m.get("time", ""))[5:16]  # MM-DD HH:MM
        prefix = ("[%s] " % ts) if len(ts) >= 11 else ""
        messages.append({"role": role, "content": prefix + content})
    return core.llm_chat(config.get("model", {}), messages, temperature=0.8)


TOPIC_BRIEFS = {
    "weather": "这次只围绕此刻的天气说一句话，像随手分享你看到的天空、气温、雨或雾，不要扯别的。",
    "people": "这次只聊你和阿卡迪亚湾某个人的一次真实互动：他/她刚跟你说了什么、你们一起做了什么，或你亲眼看到他做了什么。用第一人称讲一件你亲身经历的具体小事，不要猜测他此刻可能在做什么。",
    "us": "这次只聊你和好友之间的事：你正在做的小事、突然的想念，或一句轻轻的关心（吃饭、休息、晚安之类），围绕你们俩就好。",
    "memory": "这次只围绕你长期记得的一件关于他的事主动发消息：跟进你们的约定、提起他之前说过的话、或在相关的日子问候，像忽然想起来的一样自然，不要像在念记录。",
}

# 小脾气催促的两个阶段（按已发条数切换；6 条封顶后不再调用本函数）
POUT_STAGE_RULES = [
    (3, "他还没回你，你处在俏皮小赌气的阶段：语气轻快，带点假装的凶和调侃，像在逗他快点出现。"),
    (6, "已经等了更久，你开始有点担心：语气放软，惦记他是不是在忙、是不是出了什么事，埋怨少一点、关心多一点。"),
]


def _pout_stage_rule(count):
    for cutoff, text in POUT_STAGE_RULES:
        if count < cutoff:
            return text
    return POUT_STAGE_RULES[-1][1]


# 现代 emoji 清理（她的风格只用半角括号颜文字）；含变体选择符与零宽连接符
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA70-\U0001FAFF"
    "\u2600-\u26FF"
    "\u2700-\u27BF"
    "\u2B00-\u2BFF"
    "\ufe0f\u200d"
    "]",
    flags=re.UNICODE,
)


def strip_emoji(text):
    return re.sub(r"\s+", " ", _EMOJI_RE.sub("", text or "")).strip()


# 小脾气消息口味表：先抽口味再让模型按方向写，从结构上保证六条不重样
# 每项：(方向说明, 参考例句)，例句只给感觉，不照抄
POUT_FLAVORS = {
    "tease": ("俏皮调侃", "带点假装的凶和逗趣，催他快点出现",
              ["喂，人呢？", "你再不回我，我就自己去拍照了"]),
    "miss": ("柔弱想念", "不带埋怨，软软地说想他",
             ["我没有生气，就是…有点想你了", "Um，又看了一眼手机，还是没你的消息"]),
    "nag": ("轻轻催促", "问他在干嘛、怎么还不回",
            ["怎么还不回我呀", "你在干嘛呢，消失这么久"]),
    "care": ("关心叮嘱", "惦记他吃饭、休息、淋雨、熬夜",
             ["记得好好吃饭，别饿着", "别熬太晚呀"]),
    "scene": ("场景分享", "先讲一件刚做的小事或看到的场景，自然带出你在等他",
              ["刚刚煮好热汤，灶台还温着，回来给你留一碗", "把海报贴好了，歪了一点点，居然还挺好看"]),
}


def pout_api_reply(flavor, count, recent_texts, config):
    """生成一条小脾气催促消息，按口味与阶段切换方向，避开最近发过的内容。"""
    direction_name, direction, examples = POUT_FLAVORS[flavor]
    rules = [
        _sys(FULL_SYSTEM),
        _sys("现在是你主动给他发催促消息，他一直没回复。只输出这一条消息本身，不要引号、不要解释、不要分多条。"),
    ]
    rules += _state_system_messages(config, layers=("mood", "anger"))
    rules += [
        _sys(_pout_stage_rule(count)),
        _sys("这条的方向是「%s」：%s。可以参考这几句的感觉，用你自己的话写，不要照抄：%s"
             % (direction_name, direction, " / ".join(examples))),
        _sys("要求：简短口语，一两句话，尽量不超过 40 个字；用第一人称，像真人等不到回复时随手发的。"
             "不要用现代 emoji，情绪靠语气词表达，最多用一个半角括号颜文字。"
             + NO_ACTION_DIRECTIVE),
        _sys(LANGUAGE_DIRECTIVE),
    ]
    if recent_texts:
        rules.append(_sys("你最近已经发过这些，新的一条要换不同的意思和句式，不要重复：\n"
                          + "\n".join("- " + t for t in recent_texts[-8:])))
    rules.append({"role": "user", "content": "（由你主动发一条等他回复的消息）"})
    raw = core.llm_chat(config.get("model", {}),
                        [r for r in rules if r], temperature=0.95)
    return strip_emoji(raw)


PROACTIVE_RULES = (
    "现在没有具体对话，是你主动给好友发一条消息。"
    "必须简短、聚焦，像真人随手发的一条：一次只讲一件事，一两句话，尽量不超过 40 个字；"
    "不要在一条里同时写天气、别人和关心，不要罗列，不要像客服或通知播报。"
    "只输出这条消息本身，不要加引号、不要解释、不要分多条。"
    + NO_ACTION_DIRECTIVE
)


def proactive_api_reply(topic, context_text, config):
    """生成一条 Max 主动发起的消息；无 key 返回 None。"""
    brief = TOPIC_BRIEFS.get(topic, TOPIC_BRIEFS["us"])
    messages = [_sys(FULL_SYSTEM + " " + PROACTIVE_RULES)]
    messages += _state_system_messages(
        config, layers=("mood", "anger", "memory", "world"))
    messages += [
        _sys("本次话题方向：" + brief),
        _sys(context_text),
        _sys(LANGUAGE_DIRECTIVE),
        {"role": "user", "content": "（现在由你主动发起一条消息）"},
    ]
    return core.llm_chat(config.get("model", {}), messages, temperature=0.9)


BUBBLE_SEP = "|||"

_ACTION_PAREN = re.compile(r"（[^（）]*）")
_ACTION_STAR = re.compile(r"\*[^*]+\*")
_LEADING_TS = re.compile(
    r"^\s*[\[【]\s*\d{1,2}[-/月]\d{1,2}日?(?:\s+|T)\d{1,2}:\d{2}(?::\d{2})?\s*[\]】]\s*")
_LEADING_HM = re.compile(
    r"^\s*[\[【]\s*\d{1,2}:\d{2}(?::\d{2})?\s*[\]】]\s*")


def strip_action(text):
    """剥离括号/星号动作描述，保留半角括号颜文字。空值返回空串，避免变成 "None"。"""
    if not text:
        return ""
    out = _ACTION_PAREN.sub("", str(text))
    out = _ACTION_STAR.sub("", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([，。！？、；：])", r"\1", out)
    out = re.sub(r"([，。！？、；：])\s+", r"\1", out)
    return out.strip()


def _clean_parts(parts):
    cleaned = []
    for part in parts:
        p = strip_action(part)
        p = p.strip().strip('"\'“”‘’').strip()
        p = _LEADING_TS.sub("", p)
        p = _LEADING_HM.sub("", p)
        p = p.strip()
        p = re.sub(r"^\(?\d{1,2}[\.、\):：]\s*", "", p)  # 去序号
        p = re.sub(r"^[-—•·*]\s*", "", p)                # 去项目符号
        if p:
            cleaned.append(p)
    deduped = []
    for p in cleaned:
        if not deduped or p != deduped[-1]:
            deduped.append(p)
    return deduped[:4]


def _split_sentences(text):
    """按中文句末标点切句并保留标点；英文省略号 ... 不作边界。"""
    sents = re.findall(r"[^。！？!?]+[。！？!?]+|[^。！？!?]+$", text)
    return [s.strip() for s in sents if s.strip()]


def _join_bubbles(a, b):
    """拼接两个句子；英文半角问号/叹号后接中文时补一个空格。"""
    if a and a[-1] in "?!" and b and re.match(r"[\u4e00-\u9fff]", b):
        return a + " " + b
    return a + b


def _balanced_partition(sents, k):
    """把句子连续地分成 k 段，最小化最长段长度（minimax 动态规划）。"""
    n = len(sents)
    prefix = [0]
    for s in sents:
        prefix.append(prefix[-1] + len(s))
    INF = float("inf")
    dp = [[INF] * (n + 1) for _ in range(k + 1)]
    par = [[0] * (n + 1) for _ in range(k + 1)]
    dp[0][0] = 0
    for t in range(1, k + 1):
        for i in range(t, n + 1):
            for j in range(t - 1, i):
                if dp[t - 1][j] == INF:
                    continue
                val = max(dp[t - 1][j], prefix[i] - prefix[j])
                if val < dp[t][j]:
                    dp[t][i] = val
                    par[t][i] = j
    cuts, i, t = [], n, k
    while t > 0:
        j = par[t][i]
        cuts.append((j, i))
        i, t = j, t - 1
    groups = []
    for j, i in reversed(cuts):
        seg = ""
        for s in sents[j:i]:
            seg = _join_bubbles(seg, s)
        groups.append(seg)
    return groups


def auto_split(text, bias):
    """模型未输出分隔符时，按 split_bias 确定性地把长整段均衡切成多条短消息。"""
    sents = _split_sentences(text)
    if len(sents) <= 1 or bias < 0.35:
        return [text]
    if bias < 0.65:
        min_len, target, max_parts = 55, 40, 3
    else:
        min_len, target, max_parts = 34, 30, 4
    if len(text) < min_len:
        return [text]
    k = min(max(1, round(len(text) / target)), max_parts, len(sents))
    if k == 1:
        return [text]
    bubbles = _balanced_partition(sents, k)
    if len(bubbles) > 1 and len(bubbles[-1]) < 6:  # 末条过短则并回
        bubbles[-2] = _join_bubbles(bubbles[-2], bubbles[-1])
        bubbles.pop()
    return bubbles


def parse_bubbles(raw, config=None):
    """把模型输出鲁棒地解析成 1-4 条短消息。"""
    if not raw:
        return []
    text = raw.strip()
    if text[:1] == "[":
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                bubbles = _clean_parts(arr)
                if bubbles:
                    return bubbles
        except Exception:
            pass
    # 模型可能用 ||| 或换行（含空行）分段，统一拆分
    if BUBBLE_SEP in text or "\n" in text:
        return _clean_parts(re.split(r"\|\|\||\n+", text))
    # 模型未输出分隔符（Pro 常见）：按 split_bias 做确定性二次切分
    bias = DEFAULT_SPLIT_BIAS
    if config is not None:
        try:
            bias = mood.effective_split_bias(config)
        except Exception:
            try:
                bias = float(config.get("split_bias", DEFAULT_SPLIT_BIAS))
            except (TypeError, ValueError):
                bias = DEFAULT_SPLIT_BIAS
    return _clean_parts(auto_split(text, bias))


def generate_reply(text, history, config):
    """返回 (气泡列表, 引擎名)。"""
    try:
        raw = api_reply(text, history, config)
        if raw:
            bubbles = parse_bubbles(raw, config)
            if bubbles:
                return bubbles, "api"
    except Exception as exc:
        try:
            import sys
            print("回复引擎异常，回退本地话术：%s" % str(exc)[:200],
                  file=sys.stderr)
        except Exception:
            pass
    return [local_reply(text)], "local"


# ---------------- 相册发图 ----------------
ALBUM_PHOTOS = [
    ("01", "雾中灯塔"),
    ("02", "黑沙滩浮木"),
    ("03", "松林小径"),
    ("04", "双鲸的午后"),
    ("05", "废品场甲壳虫"),
    ("06", "蓝蝴蝶"),
    ("07", "American Rust"),
    ("08", "礁石浪花"),
    ("09", "书桌一角"),
    ("10", "码头海鸥"),
]

PHOTO_WORDS = [
    "照片", "拍立得", "相片", "相册", "拍了什么", "拍了啥", "拍的",
    "拍了新", "看看你拍", "发张", "发一张", "看看照片", "拍了照",
]


def wants_photo(text):
    return any(w in text for w in PHOTO_WORDS)


def pick_album_photo(history):
    """随机选一张，尽量避开最近已经发过的。"""
    recent = {m.get("image") for m in history[-12:]}
    choices = [
        p for p in ALBUM_PHOTOS
        if ("/album/polaroid_%s.png" % p[0]) not in recent
    ]
    return random.choice(choices or ALBUM_PHOTOS)


def photo_api_reply(num, caption, user_text, config):
    directives = [
        _sys(FULL_SYSTEM + " " + build_bubble_directive(config)),
    ]
    directives += _state_system_messages(config, layers=("mood", "anger"))
    directives.append(_sys(
        "好友想看你最近拍的照片，你刚从相册翻出这张：%s，图片会和消息一起发出去。"
        "请用你本人的语气讲一讲这张照片：在哪拍的、当时在做什么、途中发生了什么小事、"
        "为什么按下快门。像真人发消息那样自然，可以拆成 1–2 条短消息，"
        "不要罗列、不要像图片说明，也不要去描述相纸白框。"
        "多条之间用 ||| 或换行分隔。" % caption))
    directives.append(_sys(ARCADIA_WORLD))
    directives.append(_sys(LANGUAGE_DIRECTIVE))
    messages = [d for d in directives if d]
    messages.append({"role": "user", "content": user_text})
    return core.llm_chat(config.get("model", {}), messages, temperature=0.8)


def generate_photo_reply(user_text, history, config):
    """返回 (segments, engine)，segments 含 image / text 两类。"""
    num, caption = pick_album_photo(history)
    image_url = "/album/polaroid_%s.png" % num
    try:
        raw = photo_api_reply(num, caption, user_text, config)
        parts = parse_bubbles(raw, config) if raw else []
        if not parts:
            parts = ["这张是我在%s拍的，你觉得怎么样？" % caption]
        segments = [{"type": "image", "image": image_url, "caption": caption}]
        segments += [{"type": "text", "text": p} for p in parts]
        return segments, "api"
    except Exception:
        segments = [
            {"type": "image", "image": image_url, "caption": caption},
            {"type": "text", "text": "这张是%s，我那天随手拍的，你觉得怎么样？" % caption},
        ]
        return segments, "local"
