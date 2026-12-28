#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 联网模块（仅标准库，无需额外 key）
- 通用实时信息：Bing 网页搜索（解析标题 + 摘要）
- 天气：Open-Meteo 每日预报（今天 / 明天 / 后天）
- 意图判断：命中实时 / 天气类关键词才检索，避免无谓请求
对外主入口 gather_context(text, config) 返回一段供模型参考的“实时资料”文本，失败返回 None。
"""
import html as ihtml
import json
import re
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36")

WMO = {
    0: "晴", 1: "大致晴朗", 2: "局部多云", 3: "阴",
    45: "有雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "较大毛毛雨",
    56: "冻毛毛雨", 57: "较强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "较强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪",
    77: "雪粒", 80: "小阵雨", 81: "阵雨", 82: "强阵雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴小冰雹", 99: "强雷阵雨伴冰雹",
}

# 天气意图（需要同时出现天气语义，避免“冷静”等误判）
WEATHER_CORE = ["天气", "气温", "温度", "多少度", "下雨", "降水", "预报", "带伞", "伞"]
WEATHER_TEMP = ["好冷", "好热", "冷不冷", "热不热", "几度"]

# 实时 / 新闻 / 动态意图
WEB_HINT = [
    "新闻", "最新", "最近", "刚才", "发生", "辞职", "离职", "卸任", "发布", "官宣",
    "宣布", "是谁", "热搜", "事件", "股价", "市值", "比赛", "比分", "结果", "实时",
    "目前", "近况", "头条", "总统", "主席", "首相", "当选", "任命", "收购", "上市",
    "发布会", "新品", "政策", "法案", "战争", "冲突", "地震", "台风",
]

# 搜索时需剔除的疑问词 / 语气词 / 无信息词（多字词优先匹配）
STOP_WORDS = set("""
的 了 吗 呢 呀 啊 吧 哦 嘛 嗯 是 有 在 和 与 及 或 还 也 都 就 很 太 最 被 把 让 给
这 那 个 些 我 你 他 她 它 们 不 几 啥 么 据 说 什么 怎么 为什么 是不是 真的 假的
请问 听说 麻烦 一下 有没有 谁 哪里 哪儿 哪个 多少 最近 现在 今天 告诉 想知道
知道 看看 帮我 可以 能不能 到底 究竟 看到 在哪里 怎么样 什么样 新闻 告诉
""".split())

_PUNCT = re.compile(r"[，。？？！！、,.~～:：;；\"'‘’“”()（）\[\]【】]")


def clean_query(text):
    """去掉标点、疑问语气词，保留核心实体；若清洗为空则回退原文。"""
    cleaned = []
    for token in _PUNCT.sub(" ", text).split():
        t = token
        for word in sorted(STOP_WORDS, key=len, reverse=True):
            t = t.replace(word, "")
        t = t.strip()
        if t:
            cleaned.append(t)
    return " ".join(cleaned).strip() or text


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


# ---------------- 通用网页搜索 ----------------
def web_search(query, limit=5):
    url = ("https://www.bing.com/search?q=" + urllib.parse.quote(query)
           + "&setlang=zh-CN")
    raw = _get(url)
    blocks = re.findall(r'<li class="b_algo".*?</li>', raw, re.S)
    out = []
    for block in blocks[:limit]:
        t = re.search(r'<h2><a[^>]*>(.*?)</a>', block, re.S)
        p = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        title = (ihtml.unescape(re.sub(r"<[^>]+>", "", t.group(1))).strip()
                 if t else "")
        snippet = (ihtml.unescape(re.sub(r"<[^>]+>", "", p.group(1))).strip()
                   if p else "")
        if title:
            out.append({"title": title, "snippet": snippet})
    return out


def web_search_context(query):
    q = clean_query(query)
    results = web_search(q)
    if not results:
        return None
    lines = ["%d. %s %s" % (i + 1, r["title"],
             ("— " + r["snippet"]) if r["snippet"] else "")
            for i, r in enumerate(results)]
    return ("【联网实时搜索结果，检索关键词：%s】\n" % q) + "\n".join(lines)


# ---------------- 天气预报 ----------------
def weather_context(text, config):
    wcfg = config.get("weather", {})
    lat = wcfg.get("latitude", 22.3193)
    lon = wcfg.get("longitude", 114.1694)
    city = wcfg.get("city", "")

    if "后天" in text:
        offset, label = 2, "后天"
    elif "明天" in text:
        offset, label = 1, "明天"
    else:
        offset, label = 0, "今天"

    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
           "precipitation_probability_max&timezone=auto&forecast_days=3"
           % (lat, lon))
    daily = json.loads(_get(url, timeout=15))["daily"]

    date = daily["time"][offset]
    code = daily["weather_code"][offset]
    desc = WMO.get(code, "天气代码" + str(code))
    tmax = round(float(daily["temperature_2m_max"][offset]))
    tmin = round(float(daily["temperature_2m_min"][offset]))
    pop = daily["precipitation_probability_max"][offset]
    return ("【%s%s（%s）实时天气预报】天气：%s；气温 %s–%s°C；"
            "降水概率 %s%%。" % (city, label, date, desc, tmin, tmax, pop))


# ---------------- 意图分流主入口 ----------------
def gather_context(text, config):
    try:
        is_weather = any(w in text for w in WEATHER_CORE) or \
            any(w in text for w in WEATHER_TEMP)
        if is_weather:
            return weather_context(text, config)
        if any(w in text for w in WEB_HINT):
            return web_search_context(text)
    except Exception:
        return None
    return None
