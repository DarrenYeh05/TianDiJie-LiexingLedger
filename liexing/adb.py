import json
import os
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np


def default_adb():
    configured = os.environ.get("LIEXING_ADB")
    if configured:
        return configured
    path = shutil.which("adb")
    if path and Path(path).with_name("MuMuManager.exe").is_file():
        return path
    if os.name == "nt":
        import winreg

        locations = [
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, key_path in locations:
            try:
                root = winreg.OpenKey(hive, key_path)
            except OSError:
                continue
            with root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                            name = winreg.QueryValueEx(key, "DisplayName")[0]
                            if "mumu" not in name.lower():
                                continue
                            icon = winreg.QueryValueEx(key, "DisplayIcon")[0]
                            folder = Path(icon.split(",", 1)[0].strip('" ')).parent
                            candidate = folder / "adb.exe"
                            if candidate.is_file() and candidate.with_name("MuMuManager.exe").is_file():
                                return str(candidate)
                    except OSError:
                        continue
    return path or "adb"


def connect_mumu(adb, index):
    adb_path = shutil.which(adb)
    if adb_path is None:
        raise ValueError("找不到 adb.exe，请用 --adb 指定 MuMu 自带的 adb.exe。")
    manager = Path(adb_path).with_name("MuMuManager.exe")
    if not manager.is_file():
        raise ValueError("请用 --adb 指定和 MuMuManager.exe 在同一目录的 adb.exe。")

    response = subprocess.run(
        [str(manager), "info", "-v", str(index)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    try:
        info = json.loads(response.stdout)
    except ValueError as error:
        raise ValueError("无法读取 MuMuManager 返回的实例信息。") from error
    if not isinstance(info, dict) or str(info.get("index")) != str(index) or info.get("error_code", 0):
        raise ValueError(f"MuMu 未返回实例 {index} 的有效信息。")
    if not info.get("is_android_started"):
        raise ValueError(f"MuMu 实例 {index} 尚未启动。请打开游戏并停在宫宿任务页后重试。")

    port = str(info.get("adb_port", ""))
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError(f"MuMu 实例 {index} 没有报告 ADB 端口，可以用 --device 指定已连接的设备。")
    host = info.get("adb_host_ip") or "127.0.0.1"
    address = f"{host}:{port}"
    subprocess.run([adb_path, "connect", address], check=True, capture_output=True, timeout=10)
    return adb_path, address


def adb_command(adb, device, *command):
    return subprocess.run(
        [adb, "-s", device, *command], check=True, capture_output=True, timeout=15
    ).stdout


def live_device(args):
    if args.mumu is not None:
        return connect_mumu(args.adb, args.mumu)
    return args.adb, args.device


def decode_screenshot(png):
    if not png:
        raise ValueError("截图为空，请检查文件或 ADB 连接。")
    frame = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("无法读取截图，请检查文件或 ADB 连接。")
    return frame


def capture(adb, device):
    return decode_screenshot(adb_command(adb, device, "exec-out", "screencap", "-p"))


def screen_area(frame, left, top, right, bottom):
    height, width = frame.shape[:2]
    return frame[
        round(top * height / 900) : round(bottom * height / 900),
        round(left * width / 1600) : round(right * width / 1600),
    ]


def input_point(frame, x, y):
    height, width = frame.shape[:2]
    return str(round(x * width / 1600)), str(round(y * height / 900))


def tap(adb, device, frame, x, y):
    adb_command(adb, device, "shell", "input", "tap", *input_point(frame, x, y))


def swipe(adb, device, frame, start, end, duration):
    adb_command(adb, device, "shell", "input", "swipe", *input_point(frame, *start),
                *input_point(frame, *end), str(duration))
