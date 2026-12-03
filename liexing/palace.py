import re
import time
import unicodedata

import cv2
import numpy as np
from rapidocr import RapidOCR

from .adb import capture, decode_screenshot, live_device, screen_area, swipe, tap

# All pixel offsets refer to the 892-pixel-wide reference panel.
PANEL_WIDTH = 892
# Task-list viewport in the full Palace screenshot, excluding the footer.
SCREEN_WIDTH, SCREEN_HEIGHT = 1690, 946
PANEL_LEFT, PANEL_TOP, PANEL_RIGHT, PANEL_BOTTOM = 610, 152, 1502, 841
PROGRESS = re.compile(r"(\d+)\s*/\s*(\d+)")
TABS = (("战斗", "battle", 252), ("成长", "growth", 400), ("游历", "travel", 550))
COMPLETED_LABELS = {"达成", "已达成", "已完成", "领取", "可领取", "已领取"}
MAX_SWIPES = 32


def palace_viewport(frame, crop, live):
    screen_height, screen_width = frame.shape[:2]
    if crop:
        x, y, width, height = crop
        if min(x, y) < 0 or min(width, height) <= 0:
            raise ValueError("--crop 的起点必须非负，宽和高必须为正。")
        if x + width > screen_width or y + height > screen_height:
            raise ValueError("--crop 超出了截图边界。")
        return frame[y : y + height, x : x + width]

    if abs(screen_width / screen_height - SCREEN_WIDTH / SCREEN_HEIGHT) <= 0.06:
        x_scale, y_scale = screen_width / SCREEN_WIDTH, screen_height / SCREEN_HEIGHT
        return frame[
            round(PANEL_TOP * y_scale) : round(PANEL_BOTTOM * y_scale),
            round(PANEL_LEFT * x_scale) : round(PANEL_RIGHT * x_scale),
        ]
    if live:
        raise ValueError(f"当前 MuMu 分辨率为 {screen_width}×{screen_height}。请用 --crop 指定任务列表位置。")
    return frame


def task_panel(frame, crop=None, *, live=True):
    panel = palace_viewport(frame, crop, live)
    if panel.shape[1] == PANEL_WIDTH:
        return panel
    scale = PANEL_WIDTH / panel.shape[1]
    return cv2.resize(panel, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)


def load_panel(args):
    if args.image:
        frame = decode_screenshot(args.image.read_bytes())
    else:
        frame = capture(*live_device(args))
    return task_panel(frame, args.crop, live=args.image is None)


def row_spans(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(top), int(bottom)) for top, bottom in zip(edges[::2], edges[1::2])]


def find_card_headers(panel):
    # The middle of the tan title bar avoids the title and the ticket counter.
    blue, green, red = np.median(panel[:, 395:652], axis=1).T
    title_bar = (
        (196 <= red) & (red <= 232)
        & (185 <= green) & (green <= 219)
        & (170 <= blue) & (blue <= 204)
    )
    return [(top, bottom) for top, bottom in row_spans(title_bar) if 24 <= bottom - top <= 56]


def has_completion_stamp(panel, bottom):
    badge = panel[bottom + 10 : bottom + 83, 699:828].astype(np.int16)
    blue, green, red = np.moveaxis(badge, -1, 0)
    green_pixels = (green >= 115) & (green - red >= 24) & (green - blue >= 28)
    return np.count_nonzero(green_pixels) >= 500


def read_line(ocr, image):
    if not image.size:
        return ""
    result = ocr(image, use_cls=False, use_det=False)
    if not result.txts or result.scores[0] < 0.6:
        return ""
    return result.txts[0].strip()


def read_condition(ocr, image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ink = gray < 160
    has_text = (ink.sum(axis=1) >= 4).astype(np.uint8)
    # Join small vertical gaps inside characters while preserving line breaks.
    has_text = cv2.morphologyEx(has_text[:, None], cv2.MORPH_CLOSE, np.ones((5, 1), np.uint8))
    lines = []
    for top, bottom in row_spans(has_text.ravel().astype(bool)):
        if bottom - top < 12:
            continue
        midpoint = (top + bottom) // 2
        half_height = max(20, (bottom - top + 1) // 2)
        line = read_line(ocr, image[max(0, midpoint - half_height) : midpoint + half_height])
        if not line:
            return ""
        lines.append(line)
    return "\n".join(lines)


def make_ocr():
    return RapidOCR(params={
        "EngineConfig.onnxruntime.intra_op_num_threads": 3,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Global.log_level": "warning",
    })


def read_progress(ocr, image):
    # Remove pale border ornaments that OCR can confuse with punctuation.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    _, ink = cv2.threshold(gray, 130, 255, cv2.THRESH_BINARY)
    text = unicodedata.normalize("NFKC", read_line(ocr, cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR)))
    match = PROGRESS.fullmatch(text)
    return (tuple(map(int, match.groups())) if match else None), text


def scan_panel(panel, ocr):
    # Scrolling can leave a header visible while cutting off the task progress.
    headers = [
        (top, bottom)
        for top, bottom in find_card_headers(panel)
        if top >= 3 and bottom + 114 <= panel.shape[0]
    ]
    if not headers:
        raise ValueError("未找到完整的宫宿任务卡，请打开宫宿任务页或用 --crop 调整取图范围。")

    tasks = []
    warnings = []
    for index, (top, bottom) in enumerate(headers, start=1):
        if has_completion_stamp(panel, bottom):
            continue

        # The ticket counter lives in the title bar. Progress is in the body,
        # either below the settlement button or centered on its own.
        progress, _ = read_progress(ocr, panel[bottom + 79 : bottom + 114, 698:825])
        if progress is None:
            progress, status = read_progress(ocr, panel[bottom + 27 : bottom + 72, 690:832])
            if progress is None:
                if status not in COMPLETED_LABELS and not status.endswith("解锁"):
                    title = read_line(ocr, panel[max(0, top - 4) : bottom + 3, 68:441])
                    warnings.append(f"{title or f'第 {index} 条任务'}的状态无法确认（{status or '无可读进度'}）。")
                continue
        current, target = progress
        if target == 0:
            warnings.append(f"第 {index} 条任务的目标进度无法确认。")
            continue
        if current >= target:
            continue

        title = read_line(ocr, panel[max(0, top - 4) : bottom + 3, 68:441])
        condition = read_condition(ocr, panel[bottom + 7 : bottom + 106, 66:447])
        if not title or not condition:
            warnings.append(f"第 {index} 条未完成任务的名称或条件无法确认。")
        tasks.append({"任务": title, "任务条件": condition, "进度": f"{current}/{target}"})
    return tasks, warnings


def scan(panel, character):
    tasks, warnings = scan_panel(panel, make_ocr())
    data = {"未完成任务": tasks}
    if character:
        data["英灵"] = character
    return data, warnings


def selected_tab(frame):
    # The active paper tab is substantially lighter than the two unselected tabs.
    brightness = {
        name: float(np.median(cv2.cvtColor(screen_area(frame, 1468, y - 50, 1538, y + 45), cv2.COLOR_BGR2GRAY)))
        for name, _, y in TABS
    }
    first, second, _ = sorted(brightness, key=brightness.get, reverse=True)
    if brightness[first] < 185 or brightness[first] - brightness[second] < 38 or min(brightness.values()) < 80:
        return None
    return first


def list_position(frame, crop):
    panel = task_panel(frame, crop)
    text_column = cv2.cvtColor(panel[3:-3, 65:445], cv2.COLOR_BGR2GRAY)
    return cv2.resize(text_column, (96, 180), interpolation=cv2.INTER_AREA)


def same_position(first, second):
    return float(cv2.absdiff(first, second).mean()) < 1.15


def slide(adb, device, frame, to_top):
    # Use the description column so a gesture never starts on a reward button.
    start_y, end_y, duration = (235, 748, 380) if to_top else (735, 423, 650)
    swipe(adb, device, frame, (880, start_y), (880, end_y), duration)


def capture_tab(adb, device, name):
    for _ in range(4):
        time.sleep(0.3)
        frame = capture(adb, device)
        if selected_tab(frame) == name:
            return frame
    raise ValueError(f"无法确认仍在当前英灵的「{name}」页，已停止操作。")


def reset_to_top(adb, device, frame, name, crop, checkpoint):
    position = list_position(frame, crop)
    for _ in range(MAX_SWIPES):
        checkpoint()
        slide(adb, device, frame, to_top=True)
        frame = capture_tab(adb, device, name)
        next_position = list_position(frame, crop)
        if same_position(position, next_position):
            return frame
        position = next_position
    raise ValueError(f"「{name}」页未能滚动到列表顶部，已停止操作。")


def footer_summary(ocr, frame):
    text = read_line(ocr, screen_area(frame, 707, 818, 819, 855))
    match = PROGRESS.fullmatch(unicodedata.normalize("NFKC", text))
    if match:
        done, total = map(int, match.groups())
        if done <= total:
            return done, total
    return None


def task_key(task):
    return tuple(re.sub(r"[^\w/]", "", unicodedata.normalize("NFKC", field)) for field in task.values())


def scan_tab(adb, device, frame, name, file_prefix, crop, ocr, capture_dir, checkpoint):
    summary = footer_summary(ocr, frame)
    if capture_dir is None and summary is not None and summary[0] == summary[1]:
        return frame, [], summary, []
    frame = reset_to_top(adb, device, frame, name, crop, checkpoint)
    found = {}
    warnings = set()
    position = list_position(frame, crop)
    for screen_number in range(1, MAX_SWIPES + 1):
        checkpoint()
        if capture_dir:
            ok, png = cv2.imencode(".png", frame)
            if not ok:
                raise ValueError("无法保存实机截图。")
            (capture_dir / f"{file_prefix}-{screen_number:02d}.png").write_bytes(png.tobytes())
        if summary != (0, 0):
            try:
                tasks, notes = scan_panel(task_panel(frame, crop), ocr)
            except ValueError as error:
                tasks, notes = [], [str(error)]
            for task in tasks:
                found.setdefault(task_key(task), task)
            warnings.update(notes)

        if capture_dir is None and summary is not None and len(found) == summary[1] - summary[0] and not warnings:
            break
        slide(adb, device, frame, to_top=False)
        frame = capture_tab(adb, device, name)
        next_position = list_position(frame, crop)
        if same_position(position, next_position):
            break
        position = next_position
    else:
        warnings.add("已到扫描屏数上限，列表末尾未确认。")

    if summary is None:
        warnings.add("页底目标计数无法确认。")
    elif len(found) != summary[1] - summary[0]:
        warnings.add(f"页底显示目标 {summary[0]}/{summary[1]}，读到 {len(found)} 项未达成任务，请核对。")
    return frame, list(found.values()), summary, sorted(warnings)


def scan_current(adb, device, frame, ocr, *, crop=None, character=None, capture_dir=None, checkpoint=lambda: None):
    if selected_tab(frame) is None:
        raise ValueError("请先在列星星图点开一个英灵，停在该英灵的宫宿任务页。")
    if capture_dir:
        capture_dir.mkdir(parents=True, exist_ok=True)
    groups, summaries, warnings = {}, {}, []
    for name, file_prefix, y in TABS:
        checkpoint()
        if selected_tab(frame) != name:
            tap(adb, device, frame, 1500, y)
            frame = capture_tab(adb, device, name)
        frame, tasks, summary, notes = scan_tab(adb, device, frame, name, file_prefix, crop, ocr, capture_dir, checkpoint)
        groups[name] = tasks
        summaries[name] = f"{summary[0]}/{summary[1]}" if summary is not None else None
        warnings.extend(f"{name}：{note}" for note in notes)
    data = {"未完成任务": groups, "页底目标": summaries}
    if character:
        data["英灵"] = character
    return data, warnings, frame


def scan_character(args):
    adb, device = live_device(args)
    result, warnings, _ = scan_current(adb, device, capture(adb, device), make_ocr(),
                                       crop=args.crop, character=args.character, capture_dir=args.capture_dir)
    return result, warnings
