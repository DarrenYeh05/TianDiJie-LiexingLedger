import argparse
import json
import subprocess
import sys
from pathlib import Path

from .palace import load_panel, scan, scan_character


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="读取当前英灵的宫宿未完成任务。")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="本地截图路径")
    source.add_argument("--device", help="已连接的 ADB 设备序列号")
    source.add_argument("--mumu", type=int, help="MuMu 实例编号，例如主实例填 0，自动查询端口并连接")
    parser.add_argument("--adb", default="adb", help="adb.exe 的路径")
    parser.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="任务列表在整屏截图中的位置和大小")
    parser.add_argument("--character", help="当前页对应的英灵名")
    parser.add_argument("--all-tabs", action="store_true", help="扫描当前英灵的战斗、成长、游历三个标签并滚动到底")
    parser.add_argument("--capture-dir", type=Path, help="保存 --all-tabs 的实机截图以便核对")
    args = parser.parse_args()
    if args.all_tabs and args.image:
        parser.error("--all-tabs 需要使用 --mumu 或 --device 连接实例。")
    if args.capture_dir and not args.all_tabs:
        parser.error("--capture-dir 需要配合 --all-tabs 使用。")
    try:
        if args.all_tabs:
            data, warnings = scan_character(args)
        else:
            data, warnings = scan(load_panel(args), args.character)
    except subprocess.CalledProcessError as error:
        message = (error.stderr or error.stdout or b"").decode("utf-8", errors="replace").strip()
        detail = message or f"退出代码 {error.returncode}"
        tool = Path(error.cmd[0]).name
        print(f"{tool} 执行失败（{detail}）", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        return 1

    print(json.dumps(data, ensure_ascii=False, indent=2))
    for warning in warnings:
        print(warning, file=sys.stderr)
    return 2 if warnings else 0
