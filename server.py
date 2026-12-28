#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 本地后端（仅监听 127.0.0.1，标准库）
控制台 + 独立聊天空间：配置、状态、手动触发、重新生成计划、双向聊天、历史持久化
"""
import base64
import json
import re
import subprocess
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import core
import common
import mood
import long_memory
import weeklife
import diary
import history_trim
import anger
import reply_engine
import scheduler
import scene

CONSOLE_PATH = common.BASE / "console.html"
CHAT_PATH = common.BASE / "chat.html"
LORE_PAGE_PATH = common.BASE / "lore.html"
ALBUM_PAGE_PATH = common.BASE / "album.html"

# 资料库可编辑文件白名单：key -> (文件名, 类型)
LORE_FILES = {
    "persona": ("persona.md", "markdown"),
    "world": ("lore_world.md", "markdown"),
    "people": ("lore_people.md", "markdown"),
    "places": ("lore_places.md", "markdown"),
    "events": ("life_events.json", "json"),
    "messages": ("messages.json", "json"),
    "templates": ("templates.json", "json"),
    "week": ("week_schedule.json", "json"),
}
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")

# 静态页面路由：路径 -> 文件
PAGES = {
    "/": CONSOLE_PATH, "/index.html": CONSOLE_PATH,
    "/chat": CHAT_PATH, "/lore": LORE_PAGE_PATH,
    "/diary": common.BASE / "diary.html", "/album": ALBUM_PAGE_PATH,
}

# 静态资源路由：路径 -> (相对 BASE 的文件, Content-Type)
ASSETS = {
    "/avatar": ("assets/avatar.jpg", "image/jpeg"),
    "/console-bg": ("assets/console_bg.png", "image/png"),
    "/ui.css": ("assets/ui.css", "text/css; charset=utf-8"),
    "/ui.js": ("assets/ui.js", "application/javascript; charset=utf-8"),
}

# 配置保存：布尔开关 body 键 -> (配置块, 字段)
BOOL_FIELDS = {
    "mood_enabled": ("mood", "enabled"),
    "pout_enabled": ("mood", "pout_enabled"),
    "pout_llm": ("mood", "pout_llm"),
    "llm_sentiment": ("mood", "llm_sentiment"),
    "long_memory_enabled": ("long_memory", "enabled"),
    "time_aware_enabled": ("long_memory", "time_aware_enabled"),
    "diary_enabled": ("diary", "enabled"),
    "weeklife_enabled": ("weeklife", "enabled"),
    "weeklife_inject": ("weeklife", "inject"),
    "history_trim_enabled": ("history_trim", "enabled"),
    "anger_enabled": ("anger", "enabled"),
    "memory_topic_enabled": ("proactive", "memory_topic_enabled"),
    "life_fragment_enabled": ("proactive", "life_fragment_enabled"),
}

# 配置保存：数值字段 body 键 -> (类型, 下限, 上限)
CLAMP_FIELDS = {
    "count_per_day": (int, 1, 20),
    "context_prob": (float, 0.0, 1.0),
    "news_prob": (float, 0.0, 1.0),
    "split_bias": (float, 0.0, 1.0),
}

# 配置保存：字符串字段 body 键 -> (配置块, 字段)
STRING_FIELDS = {
    "city": ("weather", "city"),
    "rss": ("news", "rss"),
    "api_key": ("model", "api_key"),
    "model_id": ("model", "model"),
}


def schedule_to_text(items):
    return "\n".join(
        f"{','.join(str(d) for d in it.get('days', []))}|{it.get('plan', '')}"
        for it in items
    )


def parse_schedule_text(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            left, plan = line.split("|", 1)
            days = [int(d) for d in (x.strip() for x in left.split(","))
                    if d.isdigit() and 1 <= int(d) <= 7]
        else:
            days, plan = list(range(1, 8)), line
        if days and plan.strip():
            out.append({"days": sorted(set(days)), "plan": plan.strip()})
    return out


def sanitize_config(config):
    """返回深拷贝并剥离密钥的配置，绝不把 api_key 交给前端。"""
    safe = json.loads(json.dumps(config))
    model_cfg = safe.get("model")
    if isinstance(model_cfg, dict):
        model_cfg.pop("api_key", None)
    return safe


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8",
              headers=None):
        body = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def _local_host(self):
        """只接受本机来源，抵御 DNS rebinding 与外部 Host 访问。"""
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        return host in ("", "127.0.0.1", "localhost")

    def _serve_file(self, file_path, ctype, headers=None):
        if not file_path.exists():
            return self._send(404, {"ok": False, "error": "resource missing"})
        self._send(200, file_path.read_bytes(), ctype, headers)

    def do_GET(self):
        if not self._local_host():
            return self._send(403, {"ok": False, "error": "forbidden"})
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            return self._serve_file(PAGES[path], "text/html; charset=utf-8")
        if path in ASSETS:
            rel, ctype = ASSETS[path]
            return self._serve_file(common.BASE / rel, ctype)
        m = re.fullmatch(r"/album/(polaroid_\d{2}\.png)", path)
        if m:
            return self._serve_file(
                common.BASE / "assets" / "album" / m.group(1), "image/png")
        if path == "/background":
            background = common.BASE / "assets" / "background.jpg"
            if not background.exists():
                return self._send(404, {"ok": False, "error": "background missing"})
            img_bytes = background.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-cache, must-revalidate")
            self.send_header("Content-Length", str(len(img_bytes)))
            self.end_headers()
            self.wfile.write(img_bytes)
            return
        if path == "/api/lore":
            qs = parse_qs(urlparse(self.path).query)
            key = (qs.get("file") or [""])[0]
            entry = LORE_FILES.get(key)
            if not entry:
                return self._send(400, {"ok": False, "error": "未知资料分类"})
            file_path = common.BASE / entry[0]
            try:
                content = file_path.read_text(encoding="utf-8")
            except Exception as exc:
                return self._send(404, {"ok": False, "error": str(exc)})
            return self._send(200, {
                "ok": True, "file": key, "type": entry[1], "content": content,
            })
        if path == "/api/chat/history":
            return self._send(200, common.load_history())
        if path == "/api/weather":
            return self._send(200, {
                "ok": True,
                "weather": common.get_weather(common.load_config()),
            })
        if path == "/api/state":
            config = common.load_config()
            memory = common.load_json(common.MEMORY_PATH, {})
            return self._send(200, {
                "ok": True,
                "config": sanitize_config(config),
                "schedule": common.load_json(common.SCHEDULE_PATH, {}),
                "memory": {
                    "history_count": memory.get("history_count", 0),
                    "last_sent": memory.get("last_sent"),
                },
                "schedule_text": schedule_to_text(config.get("my_schedule", [])),
                "mood": mood.debug_snapshot(),
                "long_memory": long_memory.snapshot(),
                "diary": diary.snapshot(),
                "history_trim": history_trim.snapshot(),
                "anger": anger.debug_snapshot(),
                "scene": scene.snapshot(),
                "model_configured": bool(config.get("model", {}).get("api_key", "").strip()),
            })
        self._send(404, {"ok": False, "error": "not found"})

    # ---------------- 配置保存（表驱动） ----------------
    def _save_config(self, body, config):
        # 数值字段：带上下限钳制
        for key, (kind, lo, hi) in CLAMP_FIELDS.items():
            if key not in body:
                continue
            try:
                config[key] = max(lo, min(hi, kind(body[key])))
            except (TypeError, ValueError):
                pass
        # 布尔开关
        for key, (block, field) in BOOL_FIELDS.items():
            if key in body:
                config.setdefault(block, {})[field] = bool(body[key])
        # 兼容旧逻辑：开启 weeklife 时注入默认开启
        if "weeklife_enabled" in body:
            config.setdefault("weeklife", {}).setdefault("inject", True)
        # 接口地址：带协议校验（单独处理，避免被通用字符串字段无校验写入）
        base_url = str(body.get("base_url", "")).strip().rstrip("/")
        if base_url:
            if not base_url.startswith(("http://", "https://")):
                raise ValueError("接口地址需以 http:// 或 https:// 开头")
            config.setdefault("model", {})["base_url"] = base_url
        # 字符串字段：空串忽略
        for key, (block, field) in STRING_FIELDS.items():
            value = str(body.get(key, "")).strip()
            if value:
                config.setdefault(block, {})[field] = value
        # 时间窗口
        for key in ("window_start", "window_end"):
            value = body.get(key)
            if value and TIME_RE.match(value):
                config[key] = value
        if "schedule_text" in body:
            config["my_schedule"] = parse_schedule_text(body["schedule_text"])
        if "topic_weights" in body:
            tw_in = body["topic_weights"] or {}
            config["topic_weights"] = {
                t: max(0.0, min(1.0, float(tw_in.get(t, 0.33))))
                for t in ("weather", "people", "us", "memory")
            }
        if "history_keep" in body:
            try:
                config.setdefault("history_trim", {})["keep"] = max(
                    10, int(body["history_keep"]))
            except (TypeError, ValueError):
                pass

    def do_POST(self):
        if not self._local_host():
            return self._send(403, {"ok": False, "error": "forbidden"})
        # 自定义头校验：HTML 表单与跨站 fetch 无法携带该头，挡住 CSRF 触发写操作
        if self.headers.get("X-Max-Protect") != "1":
            return self._send(403, {"ok": False, "error": "forbidden"})
        body = self._read_body()
        config = common.load_config()

        if self.path == "/api/config":
            try:
                self._save_config(body, config)
                common.save_json(common.CONFIG_PATH, config)
                self._send(200, {"ok": True, "config": sanitize_config(config)})
            except Exception as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            return

        if self.path == "/api/test-model":
            mcfg = dict(common.load_config().get("model", {}) or {})
            base_url = (str(body.get("base_url", "") or "").strip().rstrip("/")
                        or mcfg.get("base_url", ""))
            model_id = (str(body.get("model_id", "") or "").strip()
                        or mcfg.get("model", ""))
            api_key = (str(body.get("api_key", "") or "").strip()
                       or mcfg.get("api_key", ""))
            if not (base_url and model_id and api_key):
                return self._send(200, {
                    "ok": False, "error": "接口地址、模型名称和 API Key 都要填写"})
            t0 = time.time()
            try:
                out = core.llm_chat(
                    {"base_url": base_url, "model": model_id, "api_key": api_key},
                    [{"role": "user", "content": "hi"}],
                    max_tokens=8, timeout=30)
                self._send(200, {
                    "ok": True,
                    "elapsed": round(time.time() - t0, 2),
                    "reply": (out or "")[:60],
                })
            except Exception as exc:
                self._send(200, {"ok": False, "error": str(exc)[:200]})
            return

        if self.path == "/api/chat/send":
            text = str(body.get("text", "")).strip()
            if not text:
                return self._send(400, {"ok": False, "error": "内容为空"})
            config = common.load_config()
            label = mood.on_user_message(text, datetime.now(), config)
            anger.on_user_message(label, text, datetime.now(), config)
            common.add_message("user", text)
            history = common.load_history().get("messages", [])
            replies = []
            if reply_engine.wants_photo(text):
                segments, engine = reply_engine.generate_photo_reply(
                    text, history, config)
                for seg in segments:
                    if seg["type"] == "image":
                        replies.append(common.add_message(
                            "max", "", kind="chat:" + engine, image=seg["image"]))
                    else:
                        replies.append(common.add_message(
                            "max", seg["text"], kind="chat:" + engine))
            else:
                bubbles, engine = reply_engine.generate_reply(text, history, config)
                for seg in bubbles:
                    replies.append(common.add_message(
                        "max", seg, kind="chat:" + engine))
            self._send(200, {
                "ok": True,
                "engine": engine,
                "label": label,
                "replies": replies,
                "anger": anger.debug_snapshot(),
                "mood": mood.debug_snapshot(),
            })
            return

        if self.path == "/api/trigger":
            try:
                msg = common.send_one()
                if msg is None:
                    self._send(200, {"ok": False, "error": "今日主动条数已达上限"})
                else:
                    mood.on_proactive_sent(datetime.now(), common.load_config())
                    self._send(200, {"ok": True, "text": msg["text"], "id": msg["id"]})
            except Exception as exc:
                self._send(500, {"ok": False, "error": str(exc)})
            return

        if self.path == "/api/mood/reset":
            mood.reset()
            return self._send(200, {"ok": True, "mood": mood.debug_snapshot()})

        if self.path == "/api/memory/extract":
            added = long_memory.extract(datetime.now(), common.load_config(), force=True)
            if added is None:
                return self._send(200, {"ok": False, "error": "抽取失败或没有新消息，稍后会自动重试"})
            return self._send(200, {"ok": True, "added": added,
                                    "long_memory": long_memory.snapshot()})

        if self.path == "/api/memory/add":
            card = long_memory.add_card(body.get("content", ""),
                                        body.get("type", "fact"))
            if card is None:
                return self._send(200, {"ok": False, "error": "内容为空或与已有记忆重复"})
            return self._send(200, {"ok": True, "card": card})

        if self.path == "/api/memory/delete":
            ok = long_memory.delete_card(str(body.get("id", "")))
            return self._send(200, {"ok": ok, "long_memory": long_memory.snapshot()})

        if self.path == "/api/week/generate":
            done, total = weeklife.generate_week(config, max_calls=2)
            return self._send(200, {"ok": True, "done": done, "total": total,
                                    "finished": total >= 7})

        if self.path == "/api/diary/generate":
            entry = diary.generate(datetime.now(), config)
            if entry is None:
                return self._send(200, {"ok": False,
                                        "error": "今天已有日记，或没有可写的素材"})
            return self._send(200, {"ok": True, "entry": entry})

        if self.path == "/api/diary/delete":
            ok = diary.delete_entry(str(body.get("id", "")))
            return self._send(200, {"ok": ok, "diary": diary.snapshot()})

        if self.path == "/api/history/trim":
            try:
                moved = history_trim.trim(datetime.now(), config)
                return self._send(200, {"ok": True, "moved": moved,
                                        "history_trim": history_trim.snapshot()})
            except Exception as exc:
                return self._send(500, {"ok": False, "error": str(exc)})

        if self.path == "/api/anger/reset":
            anger.reset(datetime.now())
            return self._send(200, {"ok": True, "anger": anger.debug_snapshot()})

        if self.path == "/api/scene/reset":
            scene.reset(datetime.now())
            return self._send(200, {"ok": True, "scene": scene.snapshot()})

        if self.path == "/api/scene/refresh":
            out = scene.refresh(datetime.now(), common.load_config(), force=True)
            return self._send(200, {"ok": True, "scene": scene.snapshot(),
                                    "refreshed": bool(out)})

        if self.path == "/api/regenerate":
            plan = scheduler.generate_today_plan(common.load_config())
            common.save_json(common.SCHEDULE_PATH, plan)
            return self._send(200, {"ok": True, "schedule": plan})

        if self.path == "/api/chat-open":
            port = common.load_config().get("port", 8765)
            subprocess.run(["open", f"http://127.0.0.1:{port}/chat"])
            return self._send(200, {"ok": True})

        if self.path == "/api/lore":
            key = str(body.get("file", ""))
            entry = LORE_FILES.get(key)
            if not entry:
                return self._send(400, {"ok": False, "error": "未知资料分类"})
            content = body.get("content", "")
            if not isinstance(content, str):
                return self._send(400, {"ok": False, "error": "内容格式无效"})
            file_path = common.BASE / entry[0]
            try:
                if entry[1] == "json":
                    json.loads(content)  # 校验，防止改坏导致系统出错
                file_path.write_text(content, encoding="utf-8")
            except json.JSONDecodeError as exc:
                return self._send(400, {"ok": False, "error": "JSON 格式有误：" + str(exc)})
            except Exception as exc:
                return self._send(500, {"ok": False, "error": str(exc)})
            return self._send(200, {"ok": True, "file": key})

        if self.path == "/api/background":
            try:
                assets_dir = common.BASE / "assets"
                assets_dir.mkdir(exist_ok=True)
                target = assets_dir / "background.jpg"
                if body.get("reset"):
                    default_bg = assets_dir / "background.default.jpg"
                    if default_bg.exists():
                        target.write_bytes(default_bg.read_bytes())
                    return self._send(200, {"ok": True, "reset": True})
                data_url = str(body.get("image", ""))
                if "," not in data_url:
                    return self._send(400, {"ok": False, "error": "图片数据无效"})
                b64 = data_url.split(",", 1)[1]
                raw = base64.b64decode(b64)
                target.write_bytes(raw)
                self._send(200, {"ok": True, "bytes": len(raw)})
            except Exception as exc:
                return self._send(400, {"ok": False, "error": str(exc)})
            return

        self._send(404, {"ok": False, "error": "not found"})


def main():
    config = common.load_config()
    port = int(config.get("port", 8765))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Max 后端运行中: http://127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
