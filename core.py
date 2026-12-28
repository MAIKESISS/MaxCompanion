#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 基础工具层（叶子模块，不依赖项目内其他模块）
- 配置块合并 / 状态文件原子读写与补键 / 日志截断 / 时间格式化
- 统一的 OpenAI 兼容 Chat Completions 调用
兼容 Python 3.9，仅标准库。
"""
import fcntl
import json
import os
import urllib.request
from datetime import datetime
from pathlib import Path


# ---------------- 配置块 ----------------
def cfg_block(config, key, defaults):
    """合并默认配置与 config 里的同名块，返回新字典。"""
    cfg = dict(defaults)
    cfg.update(config.get(key, {}) or {})
    return cfg


# ---------------- 时间 ----------------
def fmt(now):
    return now.strftime("%Y-%m-%d %H:%M:%S")


def parse(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.now()


# ---------------- 状态文件 ----------------
def load_store(path, fresh_factory):
    """读取 JSON 状态；文件缺失或损坏时用 fresh_factory 新建，并补齐缺失键。"""
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        state = fresh_factory()
    for k, v in fresh_factory().items():
        state.setdefault(k, v)
    return state


def save_store(path, state):
    """原子写入：先写临时文件再替换，避免多进程并发或崩溃导致状态损坏。"""
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


# ---------------- 跨进程文件锁 ----------------
_LOCK_PATH = Path(__file__).resolve().parent / ".max.lock"


class file_lock:
    """跨进程排他锁（fcntl.flock），保护「读-改-写」共享状态文件的关键区。

    server 是多线程进程、scheduler 是另一个独立进程，两者都读写同一批 JSON，
    线程锁不够用，必须用文件锁。用法：`with core.file_lock(): ...`。
    """
    def __init__(self, path=None):
        self.path = Path(path) if path else _LOCK_PATH
        self._fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None
        return False


def locked(func):
    """给「读-改-写」叶子函数加跨进程锁。

    只用于本身不做网络调用、也不会再调用其它 locked 函数的写函数，
    避免在锁内做耗时网络请求或造成嵌套死锁。
    """
    def wrapper(*args, **kwargs):
        with file_lock():
            return func(*args, **kwargs)
    return wrapper


def add_log(state, text, now, limit):
    state.setdefault("log", []).append(
        {"t": now.strftime("%H:%M:%S"), "msg": text})
    del state["log"][:-limit]


# ---------------- LLM 调用 ----------------
def llm_chat(mcfg, messages, temperature=0.8, max_tokens=None, timeout=40):
    """调用 OpenAI 兼容接口；无 key 返回 None，调用失败抛异常由调用方兜底。"""
    mcfg = mcfg or {}
    if not mcfg.get("api_key", "").strip():
        return None
    base = mcfg.get("base_url", "").rstrip("/")
    payload = {
        "model": mcfg.get("model", ""),
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + mcfg["api_key"],
            "Content-Type": "application/json",
            "User-Agent": "MaxCompanion/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()
