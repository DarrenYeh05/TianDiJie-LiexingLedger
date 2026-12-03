"""Persist manual completion separately from the last observed game progress."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict

from .palace import PROGRESS

TASK_CATEGORIES = ("战斗", "成长", "游历")
REPETITIONS = re.compile(r"(?:\d+|[零一二两三四五六七八九十百千万]+)(?:次|场)")


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def progress_numbers(value):
    match = PROGRESS.fullmatch(normalized(value or ""))
    return tuple(map(int, match.groups())) if match else None


def is_count_task(task):
    progress = progress_numbers(task.get("进度"))
    if not progress or not 0 <= progress[0] < progress[1] or progress[1] < 2:
        return False
    return bool(REPETITIONS.search(normalized(task.get("任务条件") or "")))


def latest_progress(task, mark):
    scanned = progress_numbers(task.get("进度"))
    if not scanned or mark is None:
        return scanned
    done, target = scanned
    return min(target, max(done, mark.get("次数", target))), target


def is_manually_complete(task, mark):
    if mark is None:
        return False
    if "次数" not in mark:
        return True
    progress = latest_progress(task, mark)
    return progress is not None and progress[0] == progress[1]


def verified_categories(record):
    groups = record.get("未完成任务", {})
    goals = record.get("页底目标", {})
    warnings = record.get("复核提示", [])
    verified = set()
    for category in TASK_CATEGORIES:
        goal = progress_numbers(goals.get(category))
        if not goal or category not in groups or any(note.startswith(category) for note in warnings):
            continue
        tasks = groups[category]
        if goal[1] - goal[0] != len(tasks):
            continue
        if all(task.get("任务") and task.get("任务条件") and
               (progress := progress_numbers(task.get("进度"))) and progress[0] < progress[1] for task in tasks):
            verified.add(category)
    return verified


def requires_refresh(record):
    return (bool(record.get("复核提示")) or any(record.get("未完成任务", {}).values())
            or len(verified_categories(record)) != len(TASK_CATEGORIES))


def task_id(hero, category, task):
    progress = normalized(task.get("进度", ""))
    match = PROGRESS.fullmatch(progress)
    target = match.group(2) if match else progress
    fields = [hero, category, task.get("任务", ""), task.get("任务条件", ""), target]
    data = json.dumps(list(map(normalized, fields)), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:24]


def record_tasks(record):
    hero = record.get("英灵", "")
    for category, tasks in record.get("未完成任务", {}).items():
        for task in tasks:
            yield category, task, task_id(hero, category, task)


def display_task(task, key, mark):
    row = dict(task, task_id=key, manual_kind="count" if is_count_task(task) else "complete")
    if mark is not None:
        progress = latest_progress(task, mark)
        if progress is not None:
            row["扫描进度"] = task["进度"]
            row["进度"] = f"{progress[0]}/{progress[1]}"
        row["manual_counted"] = "次数" in mark
    return row


def render_records(records, marks):
    by_hero = defaultdict(list)
    for key, mark in marks.items():
        by_hero[normalized(mark["英灵"])].append((key, mark))
    for record in records:
        pending = {category: [] for category in record.get("未完成任务", {})}
        manual = defaultdict(list)
        observed = set()
        for category, task, key in record_tasks(record):
            observed.add(key)
            mark = marks.get(key)
            row = display_task(task, key, mark)
            if is_manually_complete(task, mark):
                manual[category].append(row)
            else:
                pending[category].append(row)
        for key, mark in by_hero.get(normalized(record.get("英灵", "")), ()):
            task = mark["任务"]
            if key not in observed and is_manually_complete(task, mark):
                manual[mark["分类"]].append(display_task(task, key, mark))
        record["待复扫手动完成"] = bool(manual) and not any(pending.values()) and requires_refresh(record)
        record["未完成任务"] = pending
        record["手动完成任务"] = dict(manual)
