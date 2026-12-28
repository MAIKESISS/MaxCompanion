#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Max 调度器（由 launchd 每 5 分钟触发一次）
- 日期变化时，按 config 在时间窗口内生成当天 N 个随机时间点
- 找出已到点但未发送的项，发送并标记
"""
import random
from datetime import datetime

import common
import mood
import long_memory
import diary
import history_trim
import anger
import scene


def parse_hhmm(value):
    h, m = str(value).split(":")
    return int(h) * 60 + int(m)


def to_hhmm(total_minutes):
    total_minutes = max(0, min(23 * 60 + 59, total_minutes))
    return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def generate_today_plan(config, today=None):
    today = today or datetime.now()
    count = max(1, int(config.get("count_per_day", 6)))
    start = parse_hhmm(config.get("window_start", "09:00"))
    end = parse_hhmm(config.get("window_end", "23:00"))
    if end <= start:
        end = start + 60

    span = end - start
    slot = span / count
    times = []
    for i in range(count):
        seg_start = start + int(i * slot)
        seg_end = start + int((i + 1) * slot)
        pick = random.randint(seg_start, max(seg_start, seg_end - 1))
        times.append(to_hhmm(pick))

    times = sorted(set(times))
    return {
        "date": today.strftime("%Y-%m-%d"),
        "items": [{"time": t, "sent": False} for t in times],
    }


def main():
    config = common.load_config()
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    schedule = common.load_json(common.SCHEDULE_PATH, {})
    if schedule.get("date") != today_str:
        schedule = generate_today_plan(config, now)
        common.save_json(common.SCHEDULE_PATH, schedule)

    # 长期记忆：后台按条件批量抽取，不满足条件时不产生任何网络调用
    long_memory.run_scheduled(now, config)

    # 日记：晚间材料齐备时后台生成，回复路径不参与
    diary.run_scheduled(now, config)

    # 聊天记录归档：23 点后自动执行，当天只跑一次，保护当天消息与记忆水位线
    history_trim.run_scheduled(now, config)

    # 当前情境：从最近聊天低成本抽取，回复路径只读
    scene.run_scheduled(now, config)

    # 生气系统：只推进时间衰减与状态切换，不产生网络请求
    anger.tick(now, config)

    # 情绪引擎优先：小脾气持续催促；未到点时也暂停日常主动消息
    action = mood.tick(now, config)
    if action and action.get("type") == "pout":
        msg = common.send_pout(action["text"], config)
        print(f"[{now:%H:%M:%S}] 小脾气 -> {msg.get('text')}")
        return
    if mood.pout_active(now):
        p = mood.load_state(now)["pout"]
        if mood._pout_exhausted(p):
            reason = "6 条已发完，安静等回复"
        elif mood._is_night(now):
            reason = "夜间静默"
        else:
            reason = "等待下一条"
        print(f"[{now:%H:%M:%S}] 小脾气持续中（{reason}），跳过日常主动消息")
        return

    # 真生气期间不发主动消息，等他来哄
    if anger.is_angry(config):
        print(f"[{now:%H:%M:%S}] 生气中，跳过主动消息")
        return

    process_plan(now, config, schedule)


def process_plan(now, config, schedule):
    """处理今日计划：被小脾气/生气挡住的过期点位标记跳过、不补发；
    到点点位每次唤醒最多发一条，保持真人节奏。"""
    now_min = now.hour * 60 + now.minute
    changed = False
    for item in schedule.get("items", []):
        if item.get("sent"):
            continue
        item_min = parse_hhmm(item["time"])
        if item_min > now_min:
            break  # 时间已排序，后面的都还没到点
        if item_min < now_min - 2:
            item["sent"] = True
            item["missed"] = True
            changed = True
            continue
        msg = common.send_one()
        if msg is None:
            print(f"[{now:%H:%M:%S}] 今日主动条数已达上限，停止发送")
            break
        item["sent"] = True
        item["sent_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
        item["kind"] = msg.get("kind")
        common.save_json(common.SCHEDULE_PATH, schedule)
        mood.on_proactive_sent(now, config)
        print(f"[{now:%H:%M:%S}] 发送 {msg.get('kind')} -> {msg['text']}")
        return
    if changed:
        common.save_json(common.SCHEDULE_PATH, schedule)
    print(f"[{now:%H:%M:%S}] 无到点任务，今日计划 "
          f"{len(schedule.get('items', []))} 条")


if __name__ == "__main__":
    main()
