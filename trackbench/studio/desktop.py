"""Host the desktop studio in a dedicated system WebView window."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from urllib.parse import quote
from urllib.request import Request, urlopen

from .. import VERSION
from ..paths import projects_directory, studio_data
from .server import make_studio


def _documents():
    if sys.platform == "win32":
        import ctypes
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, path) == 0:
            return Path(path.value)
    return Path.home() / "Documents"


def _windows_browsers():
    import winreg
    roots = [os.getenv(key) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    seen = set()
    for relative in (Path("Microsoft/Edge/Application/msedge.exe"), Path("Google/Chrome/Application/chrome.exe")):
        candidates = [Path(root)/relative for root in roots if root]
        key = "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + relative.name
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as registered:
                        value, _type = winreg.QueryValueEx(registered, "")
                    if isinstance(value, str):
                        candidates.append(Path(value.strip().strip('"')))
                except OSError:
                    pass
        for path in candidates:
            if path not in seen and path.is_absolute() and path.name.casefold() == relative.name and path.is_file():
                seen.add(path)
                yield path


def _run_window(arguments):
    try:
        return subprocess.run(arguments).returncode == 0
    except OSError:
        # A missing Windows framework, damaged executable or application policy
        # can prevent the process itself from starting.
        return False


def _desktop_window(url, data_dir):
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        import ctypes

        host = ctypes.CDLL(str(Path(sys._MEIPASS) / "libTrackWormStudio.dylib"))
        run_window = host.trackworm_run_window
        run_window.argtypes = [ctypes.c_char_p]
        run_window.restype = ctypes.c_int
        if run_window(url.encode("ascii")):
            raise RuntimeError("未能打开 TrackWorm 工作台窗口。")
        return
    if sys.platform == "win32":
        import ctypes
        frozen = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        host = frozen / "windows/studio-host/StudioHost.exe"
        while True:
            if host.is_file() and _run_window([str(host), url, str(data_dir / "WebView"), VERSION]):
                return
            for browser in _windows_browsers():
                with tempfile.TemporaryDirectory(dir=data_dir, prefix="window-", ignore_cleanup_errors=True) as profile:
                    if _run_window([str(browser), "--app=" + url, "--user-data-dir=" + profile,
                                    "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                                    "--disk-cache-size=67108864"]):
                        return
            retry = ctypes.windll.user32.MessageBoxW(None,
                "工作台窗口无法启动。可以运行 TrackWorm 安装程序补齐 WebView2，或安装 Edge / Chrome。"
                "\n\n离线电脑可使用微软的 WebView2 x64 独立安装程序。完成后点“重试”。",
                "TrackWorm", 0x10 | 0x5)  # MB_ICONERROR | MB_RETRYCANCEL
            if retry != 4:  # IDRETRY
                raise RuntimeError("未能打开工作台窗口。")
    import webbrowser
    webbrowser.open(url)
    print("TrackWorm " + url + "  ·  Ctrl+C 关闭", flush=True)
    from threading import Event
    Event().wait()


def run(route_path=None, serve_only=False):
    data_dir = studio_data()
    outputs = projects_directory(_documents())
    data_dir.mkdir(parents=True, exist_ok=True)
    with make_studio(data_dir / "cache", outputs) as server:
        server.headless = serve_only
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            if route_path:
                path = Path(route_path)
                request = Request(url + "api/import?name=" + quote(path.name), data=path.read_bytes(),
                                  headers={"Content-Type": "application/octet-stream"}, method="POST")
                with urlopen(request, timeout=60) as response:
                    result = json.load(response)
                if result.get("id"):
                    url += "?job=" + quote(result["id"])
            if serve_only:
                print(url, flush=True)
                thread.join()
            else:
                _desktop_window(url, data_dir)
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            thread.join()
