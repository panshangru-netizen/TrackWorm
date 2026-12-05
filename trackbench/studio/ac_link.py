"""Install generated tracks beside existing AC content and open a prepared driving session."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from urllib.parse import quote, urlencode
import zipfile

from ..paths import configured
from .jobs import RequestError
from .game_search import GameSearch


_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,95}")
_ALLOWED = {".kn5", ".ini", ".json", ".png", ".jpg", ".dds", ".txt", ".ai"}
_MARKER = ".trackworm-install.json"
_LEGACY_MARKER = ".trackworkbench-install.json"


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _ready(path):
    executable = path / "acs.exe"
    if not (path / "content" / "tracks").is_dir() or not executable.is_file():
        return False
    try:
        with executable.open("rb") as stream:
            dos = stream.read(64)
            if len(dos) != 64 or dos[:2] != b"MZ":
                return False
            pe_offset = int.from_bytes(dos[60:64], "little")
            size = os.fstat(stream.fileno()).st_size
            if pe_offset < 64 or pe_offset + 26 > size:
                return False
            stream.seek(pe_offset)
            header = stream.read(26)  # Signature, COFF header, and optional-header magic.
    except OSError:
        return False
    if len(header) != 26 or header[:4] != b"PE\0\0":
        return False
    sections = int.from_bytes(header[6:8], "little")
    optional_size = int.from_bytes(header[20:22], "little")
    flags = int.from_bytes(header[22:24], "little")
    return (sections > 0 and optional_size >= 2 and pe_offset + 24 + optional_size + 40 * sections <= size
            and flags & 0x0002 != 0 and flags & 0x2000 == 0 and header[24:26] in (b"\x0b\x01", b"\x0b\x02"))


def _registry(key, name, machine=False):
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER, key
            ) as handle:
                return winreg.QueryValueEx(handle, name)[0]
        except OSError:
            pass
    return ""


def _scheme(name):
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, name + r"\shell\open\command") as key:
                return bool(winreg.QueryValueEx(key, "")[0])
        except OSError:
            pass
    return False


def _steam_roots():
    values = [
        _registry(r"Software\Valve\Steam", "SteamPath"),
        _registry(r"Software\WOW6432Node\Valve\Steam", "InstallPath", True),
    ]
    if os.environ.get("ProgramFiles(x86)"):
        values.append(os.path.join(os.environ["ProgramFiles(x86)"], "Steam"))
    if sys.platform == "darwin":
        values.append(str(Path.home() / "Library/Application Support/Steam"))
    for value in dict.fromkeys(v for v in values if v):
        base = Path(value)
        libraries = [base]
        try:
            contents = (base / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig")
            libraries.extend(
                Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', contents)
            )
        except OSError:
            pass
        for library in libraries:
            folder = library / "steamapps"
            try:
                manifest = (folder / "appmanifest_244210.acf").read_text(encoding="utf-8-sig")
                match = re.search(r'"installdir"\s+"([^"/\\]+)"', manifest)
            except OSError:
                match = None
            yield folder / "common" / (match[1] if match else "assettocorsa")


def _members(package):
    items = package.infolist()
    if len(items) > 4096 or sum(i.file_size for i in items) > 1536 * 1024**2:
        raise ValueError("赛道安装包超过容量限制。")
    track_id, files, seen = None, [], set()
    for item in items:
        raw = item.filename
        parts = raw.rstrip("/").split("/")
        if (
            any(
                not part
                or part in (".", "..")
                or part[-1] in " ."
                or any(ord(ch) < 32 or ch in '<>:"\\|?*' for ch in part)
                or re.fullmatch(r"(?i:con|aux|prn|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
                for part in parts
            )
            or stat.S_ISLNK(item.external_attr >> 16)
            or item.flag_bits & 1
        ):
            raise ValueError("安装包包含无效的路径。")
        if item.is_dir() and parts == ["content", "tracks"][: len(parts)]:
            continue
        if len(parts) < 3 or parts[:2] != ["content", "tracks"] or not _ID.fullmatch(parts[2]):
            raise ValueError("安装包的目录结构无效。")
        track_id = track_id or parts[2]
        if parts[2] != track_id:
            raise ValueError("每个安装包仅支持一条赛道。")
        if item.is_dir():
            continue
        sub = PurePosixPath(*parts[3:])
        key = str(sub).casefold()
        if sub.suffix.lower() not in _ALLOWED or key in seen or key in (_MARKER, _LEGACY_MARKER):
            raise ValueError("安装包存在不支持或重复的文件。")
        seen.add(key)
        files.append((item, str(sub)))
    if not any(name.endswith(".kn5") for name in seen) or not any(
        name.startswith("ui/") and name.endswith("ui_track.json") for name in seen
    ):
        raise ValueError("安装包缺少 KN5 模型或游戏赛道信息。")
    return track_id, files


class ACLink:
    def __init__(self, settings):
        self.settings = Path(settings)
        self.lock = Lock()
        self.search = GameSearch(self.candidates,_ready)

    def candidates(self):
        candidates = []
        try:
            saved = json.loads(self.settings.read_text(encoding="utf-8")).get("root")
            if isinstance(saved, str):
                candidates.append(saved)
        except (OSError, ValueError, AttributeError):
            pass
        override = configured("AC_ROOT", "TRACKWORKBENCH_AC_ROOT")
        if override:
            candidates.insert(0, override)
        return list(dict.fromkeys((*map(Path,candidates), *_steam_roots())))

    def root(self):
        for p in self.candidates():
            if _ready(p):
                return p.resolve()
        return None

    def config(self, value):
        if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
            raise ValueError("请选择 Assetto Corsa 的完整安装目录。")
        root = Path(value).resolve()
        if not _ready(root):
            raise ValueError("此目录需要包含 acs.exe 和 content/tracks。")
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.settings.parent, delete=False) as tmp:
            json.dump({"root": str(root)}, tmp, ensure_ascii=False)
        Path(tmp.name).replace(self.settings)
        return self.status()

    def status(self):
        root = self.root()
        launch = "content-manager" if _scheme("acmanager") else "steam" if _scheme("steam") else None
        return {
            "available": bool(root),
            "root": str(root) if root else None,
            "tracks_dir": str(root / "content/tracks") if root else None,
            "can_launch": bool(root and launch),
            "launch_method": launch,
            "message": "已找到本机 Assetto Corsa。" if root else "请选择 Assetto Corsa 安装目录。",
        }

    def _target(self, tracks, track_id, ident, digest, files):
        unused=None
        for candidate in (track_id, f"{track_id}_tw_{ident[:8]}"):
            folder = tracks / candidate
            if folder.resolve() != folder:
                continue
            if not folder.exists():
                if unused is None:
                    unused=folder
                continue
            try:
                marker = folder / _MARKER
                if not marker.exists():
                    marker = folder / _LEGACY_MARKER
                if marker.resolve() != marker or marker.stat().st_size > 2 * 1024 * 1024:
                    continue
                record = json.loads(marker.read_text(encoding="utf-8"))
                sums = record["files"]
                if record["project"] != ident or not isinstance(sums,dict) or not sums:
                    continue
                def intact(name,value):
                    path=folder/name
                    return (not Path(name).is_absolute() and ".." not in Path(name).parts and path.is_relative_to(folder)
                            and path.resolve()==path and _digest(path)==value)
                if not all(intact(name,value) for name,value in sums.items()):
                    continue
                if record["package"]==digest and sums.keys()=={name for _,name in files}:
                    return folder,"current"
                actual={p.relative_to(folder).as_posix() for p in folder.rglob("*")
                        if p.is_file() or p.is_symlink() or (hasattr(p,"is_junction") and p.is_junction())}
                if actual==set(sums)|{marker.name}:
                    return folder,"update"
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        if unused is not None:
            return unused,"new"
        raise RequestError(409, "赛道目录和备用目录都已被占用，请在游戏中检查同名赛道。")

    def installed(self,ident,package_path):
        status=self.status()
        state="new"
        if status["available"]:
            try:
                with self.lock, zipfile.ZipFile(package_path) as package:
                    track,files=_members(package)
                    _,state=self._target(Path(status["tracks_dir"]).resolve(),track,ident,_digest(package_path),files)
            except (OSError,ValueError,zipfile.BadZipFile):
                state="conflict"
        return {**status,"installed":state in ("current","update"),"current":state=="current","state":state}

    def install(self, ident, package_path, *, open_only=False, layout=None):
        root = self.root()
        if not root:
            raise RequestError(409, "请先选择游戏安装目录。")
        tracks = (root / "content/tracks").resolve()
        digest = _digest(package_path)
        try:
            with self.lock, zipfile.ZipFile(package_path) as package:
                track_id, files = _members(package)
                folder, state = self._target(tracks, track_id, ident, digest, files)
                current=state=="current"
                if open_only:
                    if not current:
                        raise RequestError(409, "请先将这个版本安装到游戏。")
                    return self._open(root, folder, layout)
                if not current:
                    with TemporaryDirectory(dir=tracks, prefix=".tw-install-") as tmp:
                        stage = Path(tmp) / "track"
                        stage.mkdir()
                        sums = {}
                        for item, name in files:
                            path = stage / name
                            path.parent.mkdir(parents=True, exist_ok=True)
                            with package.open(item) as source, path.open("xb") as dest:
                                shutil.copyfileobj(source, dest, 1024 * 1024)
                            sums[name] = _digest(path)
                        (stage / _MARKER).write_text(
                            json.dumps(
                                {"project": ident, "package": digest, "files": sums}, separators=(",", ":")
                            ),
                            encoding="utf-8",
                        )
                        previous=Path(tmp)/"previous"
                        if state=="update":
                            folder.rename(previous)
                        try:
                            stage.rename(folder)
                        except BaseException:
                            if previous.exists():
                                previous.rename(folder)
                            raise
        except zipfile.BadZipFile as error:
            raise ValueError("赛道安装包损坏。") from error
        return {
            "track_id": folder.name,
            "path": str(folder),
            "status": "current" if current else "installed",
            "message": "已核对游戏中的同一版本。" if current else f"赛道已安装到 {folder.name}。",
        }

    def _open(self, root, folder, layout):
        layouts = sorted(p.parent.name for p in (folder / "ui").glob("*/ui_track.json"))
        if layout is not None and (not isinstance(layout, str) or layout not in layouts):
            raise ValueError("这个赛道没有选定的布局。")
        layout = layout or ("outbound" if "outbound" in layouts else layouts[0] if layouts else None)
        selected = folder.name + ("/" + layout if layout else "")
        if _scheme("acmanager"):
            preset = {
                "Mode": "/Pages/Drive/QuickDrive_Practice.xaml",
                "TrackId": selected,
                "Temperature": 22,
                "Time": 43200,
                "WeatherId": "3_clear",
                "TimeMultipler": 1,
            }
            cars = root / "content/cars"
            car = next(
                (p for p in ("abarth500", "ks_toyota_gt86", "bmw_m3_e30") if (cars / p).is_dir()), None
            )
            if car:
                preset["CarId"] = car
            uri = "acmanager://race/quick?" + urlencode(
                {"loadPreset":"1","preset":json.dumps(preset,separators=(",",":"))},quote_via=quote)
            message = f"已向 Content Manager 打开练习预设，所选赛道为 {selected}。"
        elif _scheme("steam"):
            uri = "steam://rungameid/244210"
            message = f"已通过 Steam 打开游戏，请在练习中选择 {selected}。"
        else:
            raise RequestError(409, "本机尚未注册 Content Manager 或 Steam 启动入口。")
        os.startfile(uri)
        return {"track_id": folder.name, "layout": layout, "message": message}
