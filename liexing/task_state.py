"""Persist manual completion separately from the last observed game progress."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict

from .palace import PROGRESS


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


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


def has_pending_tasks(record, marks=()):
    return any(key not in marks for _, _, key in record_tasks(record))


def render_records(records, marks):
    by_hero = defaultdict(list)
    for key, mark in marks.items():
        by_hero[normalized(mark["英灵"])].append((key, mark))
    for record in records:
        pending = {category: [] for category in record.get("未完成任务", {})}
        observed = {}
        for category, task, key in record_tasks(record):
            if key in marks:
                observed[key] = task
            else:
                pending[category].append(dict(task, task_id=key))
        record["未完成任务"] = pending
        manual = defaultdict(list)
        for key, mark in by_hero.get(normalized(record.get("英灵", "")), ()):
            latest = observed.get(key, mark["任务"])
            manual[mark["分类"]].append(dict(latest, task_id=key))
        record["手动完成任务"] = dict(manual)
