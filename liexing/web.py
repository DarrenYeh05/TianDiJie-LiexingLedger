"""Loopback web app and durable scan jobs."""

import argparse
import copy
import json
import os
import subprocess
import threading
import traceback
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .adb import connect_mumu, default_adb
from .roster import scan_roster
from .task_state import (
    TASK_CATEGORIES, is_count_task, latest_progress, normalized, progress_numbers,
    record_tasks, render_records, requires_refresh, verified_categories,
)

PROJECT = Path(__file__).resolve().parents[1]
ASSETS = PROJECT / "web"
BUSY = {"running", "stopping"}
REFRESH_WARNING = "待办复扫无法唯一定位"


def blank_state():
    return {"status": "idle", "message": "等待开始", "records": [], "warnings": [],
            "current": None, "reference_count": None, "roster_count": None, "scan_id": None,
            "mode": "full", "refresh_total": 0, "refresh_remaining": [], "records_version": 0,
            "manual_marks": {}}


def merge_refreshed_record(previous, fresh, verified):
    # A missed OCR row must never clear a previously observed outstanding task.
    warnings = fresh.setdefault("复核提示", [])
    groups, goals = fresh["未完成任务"], fresh["页底目标"]
    for category in TASK_CATEGORIES:
        if category in verified:
            continue
        if category in previous.get("未完成任务", {}):
            groups[category] = previous["未完成任务"][category]
            goals[category] = previous.get("页底目标", {}).get(category)
            warnings.append(f"{category}：本次识别不完整，保留上次记录。")
    fresh["英灵"] = previous["英灵"]
    return fresh


class Stopped(Exception):
    pass


class ScanService:
    def __init__(self, adb, instance, data_dir, limit=None):
        self.adb = adb
        self.instance = instance
        self.data_dir = data_dir
        self.limit = limit
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.state = blank_state()
        for path in sorted(data_dir.glob("*.json"), reverse=True):
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(saved.get("records"), list):
                    continue
                self.state.update(saved)
            except (ValueError, AttributeError, OSError):
                continue
            if self.state["status"] in BUSY:
                self.state.update(status="stopped", current=None, message="上次扫描中断，已保留识别结果。")
                self.save()
            break

    def snapshot(self):
        with self.lock:
            result = copy.deepcopy(self.state)
            result["can_resume"] = self.can_resume()
            result["can_refresh"] = self.can_refresh()
        render_records(result["records"], result.pop("manual_marks"))
        return result

    def change_manual_task(self, scan_id, key, operation, expected_progress=None):
        with self.lock:
            if scan_id != self.state["scan_id"]:
                return False
            marks = dict(self.state["manual_marks"])
            mark = marks.get(key)
            match = next(((record["英灵"], category, task) for record in self.state["records"]
                          for category, task, candidate in record_tasks(record) if candidate == key), None)
            if operation == "undo":
                if mark is None:
                    return False
                if "次数" in mark:
                    task = match[2] if match else mark["任务"]
                    scanned = progress_numbers(task.get("进度"))
                    effective = latest_progress(task, mark)
                    if not scanned or not effective or progress_numbers(expected_progress) != effective:
                        return False
                    if effective[0] - 1 > scanned[0]:
                        marks[key] = dict(mark, 次数=effective[0] - 1)
                    else:
                        del marks[key]
                else:
                    del marks[key]
            elif match:
                hero, category, task = match
                counted = is_count_task(task)
                if (operation == "increment") != counted:
                    return False
                entry = {"英灵": hero, "分类": category, "任务": task}
                if counted:
                    effective = latest_progress(task, mark)
                    if progress_numbers(expected_progress) != effective or effective[0] >= effective[1]:
                        return False
                    entry["次数"] = effective[0] + 1
                elif mark is not None:
                    return True
                marks[key] = entry
            else:
                return False

            previous = self.state
            self.state = dict(previous, manual_marks=marks, records_version=previous["records_version"] + 1)
            try:
                self.save()
            except OSError:
                self.state = previous
                raise
            return True

    def should_refresh(self, index):
        with self.lock:
            return requires_refresh(self.state["records"][index])

    def can_resume(self):
        if self.state["status"] not in {"error", "stopped"}:
            return False
        if self.state["mode"] == "pending":
            return bool(self.state["refresh_remaining"])
        count = len(self.state["records"])
        size = self.state.get("roster_count")
        return bool(count) and (size is None or count < size) and (self.limit is None or count < self.limit)

    def can_refresh(self):
        return self.state["status"] == "completed" and any(map(requires_refresh, self.state["records"]))

    def save(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        path = self.data_dir / f"{self.state['scan_id']}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)

    def start(self):
        with self.lock:
            if self.state["status"] in BUSY:
                return False
            scan_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            self.launch(dict(blank_state(), status="running", message="正在连接 MuMu", scan_id=scan_id,
                             manual_marks=self.state["manual_marks"]))
            return True

    def launch(self, state, *, completed=(), refresh_targets=None):
        previous = self.state
        self.state = state
        try:
            self.save()
        except OSError:
            self.state = previous
            raise
        self.cancel.clear()
        threading.Thread(target=self.run, kwargs={"completed": completed, "refresh_targets": refresh_targets},
                         daemon=True).start()

    def resume(self):
        with self.lock:
            if not self.can_resume():
                return False
            state = dict(self.state, status="running", current=None)
            if state["mode"] == "pending":
                state["message"] = "正在核对尚未复扫的英灵。"
                self.launch(state, refresh_targets=self.pending_targets(state))
            else:
                completed = tuple(record["英灵"] for record in state["records"])
                state["message"] = f"正在核对断点，已保存 {len(completed)} 名英灵。"
                self.launch(state, completed=completed)
            return True

    def refresh(self):
        with self.lock:
            if not self.can_refresh():
                return False
            state = copy.deepcopy(self.state)
            remaining = [index for index, record in enumerate(state["records"]) if requires_refresh(record)]
            skipped = len(state["records"]) - len(remaining)
            scan_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            state.update(status="running", current=None, mode="pending", scan_id=scan_id,
                         refresh_total=len(remaining), refresh_remaining=remaining, records_version=0,
                         message=f"准备复扫 {len(remaining)} 名英灵，跳过 {skipped} 名游戏已确认全完成的英灵。")
            self.launch(state, refresh_targets=self.pending_targets(state))
            return True

    @staticmethod
    def pending_targets(state):
        state["warnings"] = [note for note in state["warnings"] if not note.startswith(REFRESH_WARNING)]
        state["refresh_remaining"] = [index for index in state["refresh_remaining"]
                                      if requires_refresh(state["records"][index])]
        return tuple((index, state["records"][index]["英灵"]) for index in state["refresh_remaining"])

    def stop(self):
        with self.lock:
            if self.state["status"] not in BUSY:
                return False
            self.cancel.set()
            self.state.update(status="stopping", message="正在停止，已识别的英灵会保留。")
            return True

    def checkpoint(self):
        if self.cancel.is_set():
            raise Stopped

    def update(self, record=None, warning=None, replace_index=None, skip_index=None, **fields):
        with self.lock:
            if self.state["status"] == "stopping":
                fields.pop("message", None)
            self.state.update(fields)
            if record is not None:
                verified = verified_categories(record)
                if replace_index is None:
                    self.state["records"].append(record)
                else:
                    record = merge_refreshed_record(self.state["records"][replace_index], record, verified)
                    self.state["records"][replace_index] = record
                    self.state["refresh_remaining"].remove(replace_index)
                if verified and self.state["manual_marks"]:
                    name = normalized(record["英灵"])
                    self.state["manual_marks"] = {
                        key: mark for key, mark in self.state["manual_marks"].items()
                        if mark["分类"] not in verified or normalized(mark["英灵"]) != name
                    }
                self.state["records_version"] += 1
            if skip_index is not None:
                self.state["refresh_remaining"].remove(skip_index)
            if warning and warning not in self.state["warnings"]:
                self.state["warnings"].append(warning)
            if record is not None or skip_index is not None or warning:
                self.save()

    def finish(self, status, message):
        with self.lock:
            self.state.update(status=status, current=None, message=message)
            self.save()

    def run(self, completed=(), refresh_targets=None):
        try:
            if refresh_targets == ():
                self.finish("completed", "这轮剩余英灵已由游戏确认全完成。")
                return
            adb, device = connect_mumu(self.adb, self.instance)
            self.checkpoint()
            reached_end = scan_roster(adb, device, notify=self.update, checkpoint=self.checkpoint,
                                      limit=self.limit, completed=completed, refresh_targets=refresh_targets,
                                      should_refresh=self.should_refresh)
            self.checkpoint()
            if refresh_targets is not None:
                remaining = len(self.state["refresh_remaining"])
                updated = self.state["refresh_total"] - remaining
                if remaining:
                    self.finish("stopped", f"已处理 {updated} 名，另有 {remaining} 名待重新定位。")
                else:
                    self.finish("completed", f"待办复扫结束，已处理 {updated} 名英灵。")
            elif reached_end:
                self.finish("completed", "名单已扫描到底。")
            else:
                self.finish("stopped", "已到本次验证的英灵数量上限。")
        except Stopped:
            self.finish("stopped", "扫描已停止，已保存目前结果。")
        except subprocess.CalledProcessError as error:
            detail = (error.stderr or error.stdout or b"").decode("utf-8", errors="replace").strip()
            self.finish("error", f"ADB 或 MuMu 命令执行失败。{detail}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            self.finish("error", str(error))
        except Exception:
            traceback.print_exc()
            self.finish("error", "扫描遇到意外错误。已经识别的结果已保留，详情见启动终端。")


def handler(service):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def send(self, status, body, content_type, **headers):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, value, **headers):
            self.send(status, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"),
                      "application/json; charset=utf-8", **headers)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/status":
                self.send_json(200, service.snapshot())
                return
            if path == "/api/export":
                state = service.snapshot()
                filename = f"liexing-{state['scan_id'] or 'results'}.json"
                self.send_json(200, state, **{"Content-Disposition": f'attachment; filename="{filename}"'})
                return
            files = {"/": ("index.html", "text/html"), "/styles.css": ("styles.css", "text/css"),
                     "/app.js": ("app.js", "application/javascript"),
                     "/task-groups.js": ("task-groups.js", "application/javascript")}
            if path in files:
                file, mime = files[path]
                self.send(200, (ASSETS / file).read_bytes(), f"{mime}; charset=utf-8",
                          **{"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
            else:
                self.send_json(404, {"message": "地址不存在。"})

        def do_POST(self):
            port = self.server.server_port
            origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if self.headers.get("Origin") not in origins or self.headers.get("Content-Type") != "application/json":
                self.send_json(403, {"message": "请从本机页面发起操作。"})
                return
            path = urlsplit(self.path).path
            try:
                if path in {"/api/tasks/complete", "/api/tasks/increment", "/api/tasks/undo"}:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 1024:
                        raise ValueError
                    request = json.loads(self.rfile.read(length))
                    scan_id, key = request["scan_id"], request["task_id"]
                    progress = request.get("progress")
                    if (not isinstance(scan_id, str) or not isinstance(key, str) or
                            (progress is not None and not isinstance(progress, str))):
                        raise ValueError
                    success = service.change_manual_task(scan_id, key, path.rsplit("/", 1)[1], progress)
                    response = service.snapshot()
                    if success:
                        self.send_json(200, response)
                    else:
                        self.send_json(409, {"message": "任务状态已变化，请核对后重试。", "state": response})
                    return
                if self.headers.get("Content-Length", "0") != "0":
                    self.send_json(400, {"message": "此操作无需请求数据。"})
                    return
                action = {"/api/start": service.start, "/api/resume": service.resume,
                          "/api/refresh": service.refresh, "/api/stop": service.stop}.get(path)
                if action is None:
                    self.send_json(404, {"message": "地址不存在。"})
                    return
                success = action()
            except (ValueError, TypeError, KeyError):
                self.send_json(400, {"message": "任务请求格式有误。"})
                return
            except OSError as error:
                self.send_json(500, {"message": f"无法写入扫描结果。{error}"})
                return
            self.send_json(202 if success else 409, service.snapshot())

    return Handler


def main():
    parser = argparse.ArgumentParser(description="启动本机列星任务簿。")
    parser.add_argument("--adb", default=default_adb(), help="MuMu 自带 adb.exe 的路径")
    parser.add_argument("--mumu", type=int, default=0, help="MuMu 实例编号")
    parser.add_argument("--port", type=int, default=8765, help="本机页面端口")
    parser.add_argument("--data-dir", type=Path, default=PROJECT / "data" / "scans", help="扫描结果保存目录")
    parser.add_argument("--limit", type=int, help="限制本次验证的英灵数量")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit 必须大于 0。")
    service = ScanService(args.adb, args.mumu, args.data_dir, args.limit)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(service)) as server:
        print(f"列星任务簿 http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            service.stop()


if __name__ == "__main__":
    main()
