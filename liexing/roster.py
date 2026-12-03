"""Traverse the owned roster through the Palace character switcher."""

import re
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

import cv2
import numpy as np

from .adb import capture, screen_area, swipe, tap
from .palace import PROGRESS, make_ocr, read_line, scan_current, selected_tab

BADGE_COLUMNS = (178, 353, 528, 703)
ROW_HEIGHT = 243
MAX_ROSTER_MOVES = 96


@dataclass(slots=True)
class Card:
    x: int
    y: int
    name: str
    confidence: float
    portrait: np.ndarray


def normalized(frame):
    if frame.shape[:2] == (900, 1600):
        return frame
    return cv2.resize(frame, (1600, 900), interpolation=cv2.INTER_LINEAR)


def screen_kind(frame, ocr):
    # Below y=90 the scrolling cards can intrude into the title OCR crop.
    heading = read_line(ocr, screen_area(frame, 25, 6, 308, 90))
    if heading == "英灵一览":
        return "roster"
    if re.fullmatch(r"英灵.览", heading):
        # Confirm the unchanged sort controls independently of the OCR stroke.
        controls = ((468, 23, 604, 60), (663, 22, 718, 67))
        blue = [cv2.inRange(cv2.cvtColor(screen_area(frame, *box), cv2.COLOR_BGR2HSV),
                            (88, 65, 130), (128, 255, 255)) for box in controls]
        if all(np.count_nonzero(mask) / mask.size > 0.55 for mask in blue):
            return "roster"
    if selected_tab(frame) is not None and read_line(ocr, screen_area(frame, 1400, 4, 1574, 108)) == "宫宿":
        return "palace"
    if read_line(ocr, screen_area(frame, 1400, 4, 1574, 108)) == "列星":
        return "stars"
    return None


def wait_screen(adb, device, ocr, expected, checkpoint, message):
    for _ in range(8):
        checkpoint()
        time.sleep(0.3)
        frame = capture(adb, device)
        if screen_kind(frame, ocr) == expected:
            return frame
    raise ValueError(message)


def star_portraits(frame):
    view = normalized(frame)
    hsv = cv2.cvtColor(view[150:680, 375:1250], cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, (8, 85, 148), (39, 255, 255))
    circles = cv2.HoughCircles(cv2.GaussianBlur(gold, (5, 5), 1), cv2.HOUGH_GRADIENT, 1, 42,
                               param1=100, param2=17, minRadius=21, maxRadius=28)
    if circles is None:
        return []
    ranked = []
    yy, xx = np.ogrid[-28:29, -28:29]
    annulus = (xx * xx + yy * yy >= 21 ** 2) & (xx * xx + yy * yy <= 27 ** 2)
    for x, y, _ in np.rint(circles[0]).astype(int):
        patch = gold[y - 28:y + 29, x - 28:x + 29]
        if patch.shape != annulus.shape:
            continue
        coverage = np.count_nonzero(patch[annulus]) / np.count_nonzero(annulus)
        if coverage >= 0.42:
            ranked.append((coverage, x + 375, y + 150))
    return [(x, y) for _, x, y in sorted(ranked, reverse=True)]


def open_roster(adb, device, frame, ocr, checkpoint):
    checkpoint()
    tap(adb, device, frame, 99, 820)
    return wait_screen(adb, device, ocr, "roster", checkpoint, "无法确认「英灵一览」已打开。")


def badge_centers(view):
    # The level badge has a neutral dark interior and a bright circular rim.
    yy, xx = np.ogrid[-21:22, -21:22]
    radius = np.hypot(xx, yy)
    inner = ((radius >= 11) & (radius < 14)).astype(np.float32)
    outer = ((radius >= 16) & (radius < 19)).astype(np.float32)
    inner /= inner.sum()
    outer /= outer.sum()
    centers = []
    for column in BADGE_COLUMNS:
        strip = view[:, column - 25:column + 26].astype(np.float32)
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        dark = cv2.filter2D(gray, -1, inner)
        bright = cv2.filter2D(gray, -1, outer)
        red = cv2.filter2D(strip[:, :, 2] - strip[:, :, 1], -1, inner)
        score = bright - dark
        score[(dark >= 55) | (red >= 40)] = 0
        score[:224] = score[878:] = score[:, :22] = score[:, 29:] = 0
        while True:
            _, peak, _, (x, y) = cv2.minMaxLoc(score)
            if peak <= 46:
                break
            centers.append((x + column - 25, y))
            score[y - 29:y + 30] = 0
    rows = []
    for point in sorted(centers, key=lambda item: item[1]):
        if not rows or point[1] - rows[-1][0][1] > 6:
            rows.append([])
        rows[-1].append(point)
    return [point for row in rows for point in sorted(row)]


def read_cards(frame, ocr):
    view = normalized(frame)
    centers = badge_centers(view)
    anchors = [y for _, y in centers if sum(abs(y - other) <= 5 for _, other in centers) >= 2]
    cards = []
    for x, y in centers:
        if anchors and not any(abs((y - anchor + ROW_HEIGHT // 2) % ROW_HEIGHT - ROW_HEIGHT // 2) < 9 for anchor in anchors):
            continue
        name_area = view[y - 31:y + 3, x - 128:x - 15]
        result = ocr(name_area, use_cls=False, use_det=False)
        confidence = float(result.scores[0]) if result.txts else 0.0
        name = re.sub(r"\s+", "", result.txts[0]).strip("·.-") if confidence >= 0.55 else ""
        art = view[y - 140:y - 48, x - 113:x - 24]
        portrait = cv2.resize(cv2.cvtColor(art, cv2.COLOR_BGR2GRAY), (28, 30), interpolation=cv2.INTER_AREA)
        cards.append(Card(x, y, name, confidence, portrait))
    return cards


def equivalent(first, second):
    distance = float(cv2.absdiff(first.portrait, second.portrait).mean())
    if first.name and first.name == second.name:
        return distance < 25
    return distance < 9


def select_card(adb, device, frame, card, ocr, checkpoint):
    tap(adb, device, frame, card.x - 64, card.y - 92)
    for _ in range(8):
        checkpoint()
        time.sleep(0.35)
        frame = capture(adb, device)
        kind = screen_kind(frame, ocr)
        if kind == "palace":
            return frame
        if kind != "roster":
            continue
        hsv = cv2.cvtColor(normalized(frame), cv2.COLOR_BGR2HSV)
        for visible in read_cards(frame, ocr):
            if not equivalent(card, visible):
                continue
            x, y = visible.x, visible.y
            border = hsv[y - 148:y - 46, x - 150:x - 137]
            cyan = cv2.inRange(border, (78, 135, 185), (112, 255, 255))
            if np.count_nonzero(cyan) / cyan.size > 0.08:
                # Selection changes the background first. A tap on the dim
                # margin closes the overlay without touching a task or reward.
                checkpoint()
                tap(adb, device, frame, 1180, 95)
                return wait_screen(adb, device, ocr, "palace", checkpoint, "已选中英灵，但未能收起名单。")
    raise ValueError(f"无法确认已选中「{card.name or '姓名待核对'}」。")


def roster_position(frame):
    return cv2.resize(screen_area(frame, 45, 109, 721, 883), (175, 200), interpolation=cv2.INTER_AREA)


def roster_still(first, second):
    return float(cv2.absdiff(first, second).mean()) < 2.3


def scroll_roster(adb, device, frame, ocr, checkpoint, *, up=False, jump=False):
    checkpoint()
    if jump:
        start, end, duration = (610, 820), (610, 145), 280
    else:
        start, end, duration = (635, 737), (635, 473), 850
    if up:
        start, end = end, start
    swipe(adb, device, frame, start, end, duration)
    time.sleep(0.35)
    frame = wait_screen(adb, device, ocr, "roster", checkpoint, "滚动后未能确认仍在「英灵一览」。")
    for _ in range(4):
        checkpoint()
        time.sleep(0.2)
        settled = capture(adb, device)
        if roster_still(roster_position(frame), roster_position(settled)):
            return settled
        frame = settled
    return frame


def roster_top(adb, device, frame, ocr, checkpoint):
    for _ in range(MAX_ROSTER_MOVES):
        before = roster_position(frame)
        frame = scroll_roster(adb, device, frame, ocr, checkpoint, up=True, jump=True)
        if roster_still(before, roster_position(frame)):
            return frame
    raise ValueError("未能确认已回到英灵名单顶部。")


def catalog_roster(adb, device, frame, ocr, checkpoint, notify, limit):
    catalog = []
    previous_cards = []
    still = 0
    for _ in range(MAX_ROSTER_MOVES):
        checkpoint()
        cards = read_cards(frame, ocr)
        if not cards:
            raise ValueError("英灵一览没有读到可识别的角色卡片。")
        if previous_cards and not any(equivalent(a, b) for a in previous_cards for b in cards):
            raise ValueError("名单连续两屏没有可核对的重叠卡片，无法确认姓名覆盖。")
        for card in cards:
            if not any(equivalent(card, old) for old in catalog):
                catalog.append(card)
        if limit is not None and len(catalog) >= limit:
            return frame, catalog[:limit], False

        notify(message=f"正在记录英灵名单，已找到 {len(catalog)} 名")
        before = roster_position(frame)
        frame = scroll_roster(adb, device, frame, ocr, checkpoint)
        if roster_still(before, roster_position(frame)):
            still += 1
            if still == 2:
                return frame, catalog, True
        else:
            still = 0
        previous_cards = cards
    raise ValueError("名单滚动次数达到上限，未能确认已经到底。")


def seek_card(adb, device, frame, ocr, checkpoint, catalog, index):
    target = catalog[index]
    for _ in range(24):
        checkpoint()
        cards = read_cards(frame, ocr)
        match = next((card for card in cards if equivalent(card, target)), None)
        if match is not None:
            return frame, match

        positions = [i for i, item in enumerate(catalog) if any(equivalent(item, card) for card in cards)]
        if not positions:
            raise ValueError("无法用已记录的头像定位当前名单位置。")
        nearest = min(positions, key=lambda i: abs(i - index))
        before = roster_position(frame)
        frame = scroll_roster(adb, device, frame, ocr, checkpoint, up=index < nearest,
                              jump=abs(index - nearest) >= 20)
        if roster_still(before, roster_position(frame)):
            break
    raise ValueError(f"未能在名单里重新定位「{target.name or '姓名待核对'}」。")


def verify_saved_prefix(catalog, completed):
    if len(completed) > len(catalog):
        raise ValueError("当前名单短于已保存的记录，无法确认断点位置。")
    for index, saved_name in enumerate(completed):
        actual = catalog[index].name or f"姓名待核对（第 {index + 1} 名）"
        if normalized_name(actual) != normalized_name(saved_name):
            raise ValueError(f"名单第 {index + 1} 名与保存时不同（{saved_name} / {actual}），请恢复原来的账号和名单排序后继续。")


def normalized_name(name):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", name))


def refresh_plan(catalog, targets):
    positions = defaultdict(list)
    for index, card in enumerate(catalog):
        if card.name:
            positions[normalized_name(card.name)].append(index)
    target_names = Counter(normalized_name(name) for _, name in targets)
    plan, unmatched = [], []
    for record_index, name in targets:
        key = normalized_name(name)
        matches = positions[key]
        if len(matches) == 1 and target_names[key] == 1:
            plan.append((matches[0], record_index))
        else:
            unmatched.append(name)
    return sorted(plan), unmatched


def scan_roster(adb, device, *, notify=lambda **_event: None, checkpoint=lambda: None, limit=None,
                completed=(), refresh_targets=None, should_refresh=lambda _index: True):
    ocr = make_ocr()
    frame = capture(adb, device)
    kind = screen_kind(frame, ocr)
    reference_count = None
    if kind == "stars":
        count = read_line(ocr, screen_area(frame, 78, 820, 179, 862))
        match = PROGRESS.fullmatch(count)
        if match:
            reference_count = int(match.group(1))
        candidates = star_portraits(frame)
        if not candidates:
            raise ValueError("未从列星星图找到可进入宫宿的英灵头像。")
        checkpoint()
        tap(adb, device, frame, *candidates[0])
        frame = wait_screen(adb, device, ocr, "palace", checkpoint, "没有进入宫宿。请确认列星星图上有已点亮的英灵。")
        kind = "palace"
    if kind == "palace":
        frame = open_roster(adb, device, frame, ocr, checkpoint)
    elif kind != "roster":
        raise ValueError("请把《天地劫》停在「列星」星图、宫宿或英灵一览，然后开始扫描。")

    if reference_count is not None:
        notify(reference_count=reference_count)
    notify(message="定位英灵名单顶部")
    frame = roster_top(adb, device, frame, ocr, checkpoint)
    catalog_limit = limit if refresh_targets is None else None
    frame, catalog, reached_end = catalog_roster(adb, device, frame, ocr, checkpoint, notify, catalog_limit)
    if refresh_targets is None:
        verify_saved_prefix(catalog, completed)
        plan = [(index, None) for index in range(len(completed), len(catalog))]
        if reached_end:
            notify(roster_count=len(catalog))
            if reference_count is not None and len(catalog) != reference_count:
                notify(warning=f"星图显示 {reference_count}，宫宿切换名单实读 {len(catalog)} 名。本次按可切换名单扫描。")
    else:
        pending = []
        for target in refresh_targets:
            if should_refresh(target[0]):
                pending.append(target)
            else:
                notify(skip_index=target[0])
        plan, unmatched = refresh_plan(catalog, pending)
        if unmatched:
            notify(warning=f"待办复扫无法唯一定位以下英灵，已保留上次记录。{'、'.join(unmatched)}")

    for position, (index, record_index) in enumerate(plan):
        checkpoint()
        if record_index is not None and not should_refresh(record_index):
            notify(skip_index=record_index, current=None)
            continue
        target = catalog[index]
        name = target.name or f"姓名待核对（第 {index + 1} 名）"
        notify(message=f"正在扫描 {name} 的宫宿", current=name)
        frame, card = seek_card(adb, device, frame, ocr, checkpoint, catalog, index)
        frame = select_card(adb, device, frame, card, ocr, checkpoint)
        try:
            result, warnings, frame = scan_current(adb, device, frame, ocr, character=name, checkpoint=checkpoint)
        except ValueError as error:
            frame = capture(adb, device)
            if screen_kind(frame, ocr) != "palace":
                raise
            result = {"英灵": name, "未完成任务": {}, "页底目标": {}}
            warnings = [f"宫宿任务扫描中断，请在游戏内复核。{error}"]
        if target.confidence < 0.85 or not target.name:
            warnings.insert(0, "姓名 OCR 置信度偏低，请核对游戏中的英灵卡片。")
        result["姓名置信度"] = round(target.confidence, 3)
        result["复核提示"] = warnings
        fields = {"replace_index": record_index} if record_index is not None else {}
        notify(record=result, current=None, **fields)
        if position + 1 < len(plan):
            frame = open_roster(adb, device, frame, ocr, checkpoint)
    return reached_end
