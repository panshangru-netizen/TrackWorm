"""Same-origin desktop map service with asynchronous construction and file export."""

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from logging import getLogger
from math import isfinite
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
from socketserver import TCPServer
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from threading import BoundedSemaphore, Event, Lock
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ..backend.map_backdrop import MapSnapshotStore
from ..backend.pipeline import MODES, area_bounds, coordinates
from ..backend.progress import BuildCancelled, Progress, checkpoint, section, update
from ..backend.osm import RouteLegError
from ..backend.products import FORMATS, export_products, load_project
from ..backend.scene import SceneSettings
from ..backend.selection import SelectionArea
from ..geometry import Settings, build_track
from ..project import CLASSIC_FORMATS, load_project as load_legacy_project
from ..route import load_height_tiles, load_route, looks_closed
from . import assistant_api, project_api
from .ac_link import ACLink
from .catalog import Sources, height_paths, worker_backend
from .jobs import JobResult, Jobs, RequestError
from .planting import PlantEditorStore
from .preview import elevation_profile, write_preview


_log = getLogger(__name__)
_MIB = 1024 * 1024
MAX_JSON = 128 * 1024
_UPLOAD_LIMITS = {
    ".osm": 192 * _MIB, ".osm.json": 192 * _MIB, ".hgt": 26 * _MIB, ".twproj": 256 * _MIB,
    ".gpx": 24 * _MIB, ".kml": 24 * _MIB, ".geojson": 24 * _MIB, ".json": 24 * _MIB, ".csv": 24 * _MIB,
}
_ASSET_TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".webp": "image/webp", ".ico": "image/vnd.microsoft.icon",
    ".woff": "font/woff", ".woff2": "font/woff2",
}
_DOWNLOAD_TYPES = {"poster":"image/png", "minimap":"image/png", "ac": "application/zip", "project": "application/zip", "obj_bundle":"application/zip",
                   "metadata": "application/json", "attribution": "text/plain; charset=utf-8"}
_JOB_PATH = re.compile(r"/api/jobs/([a-f0-9]{32})(?:/(geometry|preview|open-folder|cancel|files/[a-z_]+))?")


def _fields(value, allowed, required=()):
    if not isinstance(value, dict) or value.keys() - set(allowed) or set(required) - value.keys():
        raise ValueError("请求字段无效。")
    return value


def _bool(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label}须为布尔值。")
    return value


def _point_array(value):
    if not isinstance(value, list):
        raise ValueError("请选择地图地点，坐标按纬度、经度提交。")
    return coordinates(value)


def _scene_settings(value, mode):
    aliases = {"road_width": "road_width", "road_spacing": "road_step", "terrain_spacing": "terrain_step",
               **{k:k for k in ("vegetation","guardrails","vegetation_density","vegetation_distribution",
                                "road_profile","road_material","ground_material","max_grade","smoothing","side_blend",
                                "drive_width_min","road_environment","road_markings","width_compensation","scenery_assets","asset_track",
                                "terrain_coverage","corridor_threshold_km","corridor_radius_m","survey",
                                "road_crown_pct","road_offset","drain_depth","drain_width","side_transition",
                                "transverse_markings","session_type","layout_points")}}
    settings = {}
    for key, number in _fields(value, aliases).items():
        if key in ("survey","layout_points","transverse_markings"):
            settings[key] = number
            continue
        if key in ("road_profile","road_material","ground_material","vegetation_distribution","terrain_coverage",
                   "road_environment","road_markings","scenery_assets","asset_track","side_transition","session_type"):
            if not isinstance(number,str):
                raise ValueError("请从选项中选择道路、材质和植被设置。")
            settings[key]=number
            continue
        if key in ("vegetation", "guardrails"):
            checked = _bool(number, "植被选项" if key == "vegetation" else "护栏选项")
            settings[key] = checked and (mode != "terrain" or key != "guardrails")
            continue
        if number is None and key in ("road_width", "width_compensation", "drive_width_min"):
            continue
        try:
            valid = type(number) in (int, float) and isfinite(number)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("道路宽度和采样间距须为实数。")
        if key=="max_grade" and not 0<=number<=1:
            raise ValueError("最大坡度须在 0 至 1 之间。")
        settings[aliases[key]] = number
    return SceneSettings(**settings)


def _selection(request, mode):
    region = mode in ("area", "terrain")
    polygon = request.get("polygon")
    if not region and (polygon is not None or request.get("bounds") is not None):
        raise ValueError("请在区域模式中绘制边界。")
    area = SelectionArea.from_polygon(polygon) if polygon is not None else (
        SelectionArea(area_bounds(request.get("bounds"))) if region else None)
    has_start, has_end = (request.get(k) is not None for k in ("start","end"))
    if has_start != has_end or (not region and not has_start):
        raise ValueError("请同时选择起点 A 和终点 B。")
    if mode == "terrain" and has_start:
        raise ValueError("请切换到区域路网后设置行驶路线。")
    method = request.get("route_mode", "navigation")
    if method not in ("navigation","manual"):
        raise ValueError("请选择导航或自定义路线。")
    if region and has_start:
        method = "manual"
    if method == "manual" and mode == "roundtrip":
        raise ValueError("自定义路线请使用单条 A/B 路线。")
    via = request.get("waypoints", [])
    if not isinstance(via,list) or len(via)>64 or (via and not has_start):
        raise ValueError("选择起终点后可按顺序指定最多 64 个途经点。")
    choice = request.get("route_choice", 0)
    if type(choice) is not int or not 0 <= choice < 6 or (choice and (method != "navigation" or not has_start)):
        raise ValueError("候选路线编号无效。")
    points = [_point_array(p) for p in (request["start"],*via,request["end"])] if has_start else []
    if area and not all(area.includes(p) for p in points):
        raise ValueError("起点、终点和途经点均须位于所选边界内。")
    return area, points, method, via


@dataclass
class _Preview:
    revision: int
    stop: Event | None
    cancelled: bool = False


def _preview_id(request):
    client, revision = request.get("preview_client"), request.get("preview_revision")
    if (not isinstance(client, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", client)
            or type(revision) is not int or not 0 <= revision <= 2**53-1):
        raise ValueError("路线预览标识或版本无效。")
    return client, revision


def _job_result(model, scene, exports, directory, progress):
    files = {name: Path(exports[name]["path"]) for name in FORMATS if name in exports}
    for name in ("minimap", "poster"):
        if name in exports:
            files[name] = Path(exports[name]["path"])
    if "obj_bundle" in exports:
        files["obj_bundle"] = Path(exports["obj_bundle"]["path"])
    metadata = exports.get("metadata")
    if metadata is not None:
        files.update(metadata=Path(metadata["path"]), attribution=Path(metadata["attribution_path"]))
    update(progress, 92, "正在准备 3D 预览")
    preview = directory / "model.twview"
    preview_error = None
    try:
        write_preview(model, preview, progress=section(progress, 92, 98))
    except (OSError, ValueError) as error:
        preview, preview_error = None, str(error)
    update(progress, 98, "正在核对导出内容")
    profile, reference = elevation_profile(model, scene)
    return JobResult(scene, files, preview, preview_error, profile, reference,
                     tuple(exports.get("obj",{}).get("companions",())))


def _import_suffix(name):
    if (not name or len(name) > 220 or any(ch in name for ch in "/\\:\0")
            or any(ord(ch) < 32 for ch in name)):
        raise ValueError("请选择有效的本地文件名。")
    suffix = ".osm.json" if name.casefold().endswith(".osm.json") else Path(name).suffix.casefold()
    if suffix not in _UPLOAD_LIMITS:
        raise ValueError("文件类型须为 GPX、KML、GeoJSON、CSV、TrackWorm 工程、OSM 或 HGT。")
    if suffix == ".hgt" and not re.fullmatch(r"[NS][0-9]{2}[EW][0-9]{3}\.hgt", name, re.IGNORECASE):
        raise ValueError("HGT 文件名须包含瓦片经纬度，例如 N22E114.hgt。")
    return suffix


def _legacy_format(path, name):
    if name.casefold().endswith((".trackworm.json", ".trackbench.json")):
        return True
    if path.suffix != ".json":
        return False
    with path.open(encoding="utf-8-sig") as file:
        data = json.load(file)
    return isinstance(data, dict) and data.get("format") in CLASSIC_FORMATS


def _import_model(path, name, height_uploads, progress):
    update(progress, 0, "正在读取导入文件")
    if path.suffix == ".twproj":
        return load_project(path, progress=progress)

    legacy = _legacy_format(path, name)
    if legacy:
        project = load_legacy_project(path)
        route, settings = project.route, project.settings
    else:
        route = load_route(path)
        route = replace(route, name=Path(name).stem if route.name == path.stem else route.name,
                        source=route.source.replace(path.name, name, 1))
        settings = Settings(closed=looks_closed(route))
    # Legacy projects refer to local paths; only HGT files explicitly uploaded in this session are used.
    tiles = height_paths(route.points, height_uploads)
    checkpoint(progress)
    update(progress, 45, "正在生成道路和地形")
    scene = {"road_profile": "legacy" if legacy else "terrain"}
    model = build_track(route, settings, load_height_tiles(tiles), progress=section(progress, 45, 100),
                        flat=False, elevation_info=scene)
    update(progress, 100, "已读取路线与高程")
    return model, {"imported_file": name, "imported_height_tiles": [tile.name for tile in tiles],
                   "scene": scene, "source": route.source, "elevation_source": model.elevation_source}


def _open_folder(directory):
    if sys.platform == "win32":
        os.startfile(os.fspath(directory))
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, os.fspath(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _build_map(inputs, mode, options, directory, progress):
    backend = worker_backend(*inputs)
    if options["settings"].scenery_assets == "auto":
        backend.ac_root = ACLink(backend.cache_dir / "game-directory.json").root()
    model, result = backend.build_with_model(mode, directory, **options, progress=section(progress, 0, 91))
    return _job_result(model, result["scene"], result["outputs"], directory, progress)


def _build_import(path, name, tile_paths, directory, progress):
    model, metadata = _import_model(path, name, tile_paths, section(progress, 0, 43))
    exports = export_products(model, directory, metadata, progress=section(progress, 43, 91))
    inherited = metadata.get("scene")
    scene = {**(inherited if isinstance(inherited, dict) else {}),
             "mesh_faces": sum(len(mesh.triangles) for mesh in model.meshes),
             "source": model.source, "elevation_source": model.elevation_source}
    scene.setdefault("mode", "import")
    scene.setdefault("route_lengths_m", [model.length] if model.centerline else [])
    return _job_result(model, scene, exports, directory, progress)


class _Studio:
    def __init__(self, cache, output):
        cache.mkdir(parents=True, exist_ok=True)
        self.sources = Sources(cache)
        self.map_snapshots = MapSnapshotStore(cache)
        self.ac = ACLink(cache / "game-directory.json")
        self.plants = PlantEditorStore()
        self.plant_preview_lock = Lock()
        self.artwork_lock = Lock()
        self._upload_workspace = TemporaryDirectory(prefix="trackbench-studio-imports-")
        try:
            self.upload_dir = Path(self._upload_workspace.name).resolve()
            self.jobs = Jobs(output, cache=cache)
            preferences_dir = cache.parent / "settings"
            preferences_dir.mkdir(parents=True, exist_ok=True)
            self.assistant = assistant_api.Assistant(self, preferences_dir)
        except BaseException:
            self._upload_workspace.cleanup()
            raise
        self.uploads = BoundedSemaphore(1)
        self.closing = Event()
        self.route_preview = Lock()
        self.preview_clients = OrderedDict()
        self.preview_slots = BoundedSemaphore(4)

    def close(self):
        self.closing.set()
        with self.route_preview:
            for ticket in self.preview_clients.values():
                if ticket.stop is not None:
                    ticket.stop.set()
        self.ac.search.close()
        self.jobs.close()
        with self.uploads:
            self.sources.close()
            self._upload_workspace.cleanup()

    def release_upload(self, path):
        try:
            path.unlink(missing_ok=True)
            path.parent.rmdir()
        except OSError:
            _log.debug("Upload remains in this instance's temporary directory", exc_info=True)

    def project_artwork(self, ident, fmt):
        library = self.jobs.library
        try:
            return library.file(ident, fmt)
        except FileNotFoundError:
            source = library.file(ident, "project")
        # Preserve the saved revision. Cache artwork only for this running session.
        from ..cartography import render_maps
        stamp = source.stat()
        folder = self.upload_dir / f"{ident}-{stamp.st_mtime_ns}-{stamp.st_size}"
        target = folder / (fmt+".png")
        with self.artwork_lock:
            if not target.is_file():
                model, metadata = load_project(source)
                images = render_maps(model, metadata)
                folder.mkdir(exist_ok=True)
                for key in ("poster","minimap"):
                    (folder/(key+".png")).write_bytes(images[key])
        return target

    def _remember_preview(self, client, ticket):
        self.preview_clients[client] = ticket
        self.preview_clients.move_to_end(client)
        if len(self.preview_clients) > 96:
            for key in list(self.preview_clients):
                if key != client and self.preview_clients[key].stop is None:
                    del self.preview_clients[key]
                    if len(self.preview_clients) <= 96:
                        break

    def cancel_preview(self, request):
        client, revision = _preview_id(_fields(request, ("preview_client","preview_revision")))
        with self.route_preview:
            previous = self.preview_clients.get(client)
            if previous and previous.revision > revision:
                return {"cancelled": False}
            running = bool(previous and previous.stop is not None)
            if running:
                previous.stop.set()
            # The abort request can arrive before the original HTTP request.
            self._remember_preview(client, _Preview(revision, None, cancelled=True))
            return {"cancelled": running}

    @contextmanager
    def _preview_progress(self, request):
        tagged = "preview_client" in request or "preview_revision" in request
        client, revision = _preview_id(request) if tagged else (object(), 0)
        stop = Event()
        ticket = _Preview(revision, stop)
        with self.route_preview:
            if self.closing.is_set():
                raise RequestError(503, "工作台正在关闭。")
            previous = self.preview_clients.get(client)
            if previous:
                if (revision < previous.revision or
                        revision == previous.revision and (previous.cancelled or previous.stop is not None)):
                    raise RequestError(409, "此路线预览已被较新的选点替代。")
                if previous.stop is not None:
                    previous.stop.set()
            self._remember_preview(client, ticket)
        progress = Progress(lambda *_: None, stop)
        try:
            while not self.preview_slots.acquire(timeout=.05):
                progress.check()
            try:
                progress.check()
                yield progress
                progress.check()
            finally:
                self.preview_slots.release()
        except BuildCancelled:
            raise RequestError(409, "此路线预览已被较新的选点替代。") from None
        except (OSError, ValueError):
            if stop.is_set():
                raise RequestError(409, "此路线预览已被较新的选点替代。") from None
            raise
        finally:
            with self.route_preview:
                if self.preview_clients.get(client) is ticket:
                    if tagged:
                        ticket.stop = None
                        self._remember_preview(client, ticket)
                    else:
                        del self.preview_clients[client]

    def route(self, request):
        _fields(request, ("start","end","roundtrip","mode","route_mode","waypoints","bounds","polygon",
                          "route_choice","preview_client","preview_revision"),
                ("start","end"))
        mode = request.get("mode", "area" if request.get("bounds") or request.get("polygon") else "route")
        if mode not in ("area","route","roundtrip"):
            raise ValueError("请选择路线或区域路网。")
        area, points, method, via = _selection(request, mode)
        bounds = area.bounds if area else None
        roundtrip = _bool(request.get("roundtrip", mode=="roundtrip"), "往返选项") and method=="navigation"
        with self._preview_progress(request) as progress:
            backend = self.sources.select(points=points, bounds=bounds)
            alternatives = []
            _, routes, _, preview = backend.plan(request["start"], request["end"], roundtrip=roundtrip,
                bounds=bounds, polygon=request.get("polygon"), route_mode=method, waypoints=via, progress=progress,
                route_choice=request.get("route_choice", 0), alternatives=alternatives)
            return {"map": preview, "lengths_m": [r.length_m for r in routes],
                    "alternatives": alternatives, "route_choice": request.get("route_choice", 0),
                    "provider": preview["features"][0]["properties"].get("route_source",{}).get("provider","OSM")}

    def build(self, request, *, validate_only=False):
        _fields(request, ("mode", "start", "end", "bounds", "polygon", "route_mode", "waypoints", "map_snapshot_id", "name", "terrain", "road_scope", "settings", "formats",
                         "project_id","revision_token","scene_padding","network_padding","route_choice"),
                ("mode",))
        mode = request["mode"]
        if mode not in MODES:
            raise ValueError("请选择路线、往返、路网或纯地形模式。")
        name = request.get("name", "赛道工程")
        if not isinstance(name, str) or not name.strip() or len(name) > 160 or "\0" in name:
            raise ValueError("工程名称须为 1–160 个字符。")
        name = name.strip()
        terrain = _bool(request.get("terrain", True), "地形选项")
        scope = request.get("road_scope", "motor")
        if scope not in ("all", "motor"):
            raise ValueError("请选择全部道路或机动车道。")
        snapshot_id = request.get("map_snapshot_id")
        if snapshot_id is not None and (not isinstance(snapshot_id,str) or not re.fullmatch(r"[0-9a-f]{64}",snapshot_id)):
            raise ValueError("地图快照编号无效。")
        snapshot = self.map_snapshots.load(snapshot_id) if snapshot_id and not validate_only else None
        settings = _scene_settings(request.get("settings", {}), mode)
        padding={}
        for k in ("scene_padding","network_padding"):
            if k in request:
                val=request[k]
                if type(val) not in (int,float) or not 10<=val<=20000:
                    raise ValueError("地图留边须在 10–20,000 米之间。")
                padding[k]=val
        formats = request.get("formats", list(FORMATS))
        if (not isinstance(formats, list) or len(formats) > len(FORMATS)
                or any(not isinstance(fmt, str) or fmt not in FORMATS for fmt in formats)):
            raise ValueError("导出格式须为 project、ac、obj、fbx 的列表。")
        formats = tuple(dict.fromkeys(("project", *formats)))
        area, points, method, via = _selection(request, mode)
        bounds = area.bounds if area else None
        if mode == "terrain" and not terrain:
            raise ValueError("纯地形模式需要启用地形。")
        backend = self.sources.select(points=points, bounds=bounds)

        target=self.jobs.library.writable(request["project_id"]) if "project_id" in request else None
        if target and request.get("revision_token",target["revision_token"])!=target["revision_token"]:
            raise ValueError("工程已更新，请重新打开。")
        if validate_only:
            return {"valid":True,"recipe":request}
        saved_request={k:v for k,v in request.items() if k not in ("project_id","revision_token")}
        content_id=(self.jobs.library.file(target["id"],"project").stem if target and target["has_project"] else None)
        options = dict(name=name, track_id=content_id, bounds=bounds, terrain=terrain, **padding,
                       start=request.get("start"), end=request.get("end"), road_scope=scope, settings=settings,
                       polygon=request.get("polygon"), route_mode=method, waypoints=via, map_snapshot=snapshot,
                       formats=formats, route_choice=request.get("route_choice", 0))

        def run(directory, progress):
            return self.jobs.builder.run(_build_map, (backend.worker_inputs(), mode, options), directory, progress)

        return self.jobs.submit(name, run, request=saved_request,target=target["id"] if target else None,
                                expected=target["revision_token"] if target else None, interrupt_on_close=True)

    def import_file(self, path, name, suffix):
        if suffix in (".osm", ".osm.json"):
            config = self.sources.import_roads(path, name)
            self.release_upload(path)
            return {"config": config}
        if suffix == ".hgt":
            return {"config": self.sources.import_height_tile(path)}

        tile_paths = {key: tile.path for key, tile in self.sources.height_uploads().items()}

        def run(directory, progress):
            return self.jobs.builder.run(_build_import, (path, name, tile_paths), directory, progress)

        return self.jobs.submit(name, run, request={"import_file": name}, cleanup=lambda: self.release_upload(path),
                                interrupt_on_close=True)


def _asset_root():
    candidates = [Path(__file__).resolve().parent / "web"]
    if getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS) / "trackbench" / "studio" / "web")
    for directory in candidates:
        if (directory / "index.html").is_file():
            return directory.resolve()
    raise FileNotFoundError("未找到 TrackWorm 的网页资源。")


class _Handler(BaseHTTPRequestHandler):
    server_version = "TrackWorm"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, format, *args):
        _log.debug(format, *args)

    def _headers(self, status, content_type, length, disposition=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'; object-src 'none'")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()

    def _json(self, status, value):
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(data))
        if self.command != "HEAD":
            self.wfile.write(data)

    def _file(self, path, content_type, attachment=False):
        disposition = None
        if attachment:
            filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", path.name)
            disposition = f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(path.name)}"
        with path.open("rb") as file:
            size = os.fstat(file.fileno()).st_size
            self._headers(200, content_type, size, disposition)
            if self.command != "HEAD":
                shutil.copyfileobj(file, self.wfile, _MIB)

    def _allowed(self):
        hosts, origins = self.headers.get_all("Host", []), self.headers.get_all("Origin", [])
        if len(hosts) != 1 or hosts[0] not in self.server.host_headers or len(origins) > 1:
            return False
        origin = "http://" + hosts[0]
        if origins and origins[0] != origin:
            return False
        if self.headers.get("Sec-Fetch-Site") not in (None, "none", "same-origin"):
            return False
        referer = self.headers.get("Referer")
        return self.command != "POST" or referer is None or referer.startswith(origin + "/")

    def _length(self, maximum):
        values = self.headers.get_all("Content-Length", ())
        if (self.headers.get("Transfer-Encoding") is not None or len(values) != 1
                or not re.fullmatch(r"[0-9]{1,12}", values[0])):
            raise RequestError(400, "请求长度无效。")
        length = int(values[0])
        if length > maximum:
            raise RequestError(413, "请求或导入文件超过大小限制。")
        if length == 0:
            raise RequestError(400, "请求没有数据。")
        return length

    def _json_body(self, limit=MAX_JSON):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请求须使用 application/json。")
        length = self._length(limit)
        data = self.rfile.read(length)
        if len(data) != length:
            raise RequestError(400, "请求提前结束。")
        try:
            result = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError) as error:
            raise RequestError(400, "请求须使用 UTF-8 JSON。") from error
        if not isinstance(result, dict):
            raise RequestError(400, "请求里的 JSON 须为对象。")
        return result

    def _upload(self, query):
        try:
            arguments = parse_qs(query, strict_parsing=True, max_num_fields=1, errors="strict")
        except (ValueError, UnicodeError) as error:
            raise ValueError("上传参数需要文件名。") from error
        if set(arguments) != {"name"} or len(arguments["name"]) != 1:
            raise ValueError("上传参数需要文件名。")
        name = arguments["name"][0]
        suffix = _import_suffix(name)
        remaining = self._length(_UPLOAD_LIMITS[suffix])
        studio = self.server.studio
        if not studio.uploads.acquire(blocking=False):
            raise RequestError(429, "另一项导入正在处理，请稍后重试。")
        try:
            if studio.closing.is_set():
                raise RequestError(503, "工作台正在关闭。")
            directory = Path(mkdtemp(prefix="import-", dir=studio.upload_dir))
            path = directory / (name.upper()[:-4] + ".hgt" if suffix == ".hgt" else "source" + suffix)
            try:
                with path.open("xb") as output:
                    while remaining:
                        block = self.rfile.read(min(remaining, _MIB))
                        if not block:
                            raise ValueError("文件上传提前结束。")
                        output.write(block)
                        remaining -= len(block)
                return studio.import_file(path, name, suffix)
            except Exception:
                studio.release_upload(path)
                raise
        finally:
            studio.uploads.release()

    def _static(self, path):
        root = self.server.assets
        if path == "/":
            target = root / "index.html"
        elif path == "/agent.html":
            target = root / "agent.html"
        elif path.startswith("/assets/"):
            parts = unquote(path[len("/assets/"):], errors="strict").split("/")
            if any(part in ("", ".", "..") or any(ch in part for ch in "\\:\0") for part in parts):
                raise RequestError(404, "没有找到此文件。")
            target = root.joinpath(*PurePosixPath(*parts).parts)
        else:
            raise RequestError(404, "没有找到此页面。")
        target = target.resolve()
        content_type = _ASSET_TYPES.get(target.suffix.casefold())
        if not target.is_relative_to(root) or not target.is_file() or not content_type:
            raise RequestError(404, "没有找到此文件。")
        self._file(target, content_type)

    def _read(self, path, query):
        studio = self.server.studio
        if assistant_api.handle(self,path,query,False):
            return
        if path.startswith(("/api/projects", "/api/ac")) and project_api.read(self,path,query):
            return
        if path == "/api/config":
            self._json(200, studio.sources.config())
        elif path == "/api/materials":
            from ..materials import material_catalog
            catalog = material_catalog()
            self._json(200, {**catalog, "materials": catalog["road"]+catalog["ground"]})
        elif swatch := re.fullmatch(r"/api/materials/([a-z_]+)/preview\.png", path):
            from ..surface_textures import material_preview
            try:
                data = material_preview(swatch[1])
            except KeyError:
                raise RequestError(404, "没有找到此材质。") from None
            self._headers(200, "image/png", len(data))
            if self.command != "HEAD":
                self.wfile.write(data)
        elif path == "/api/map-overlay":
            self._json(200, studio.sources.overlay())
        elif path == "/api/jobs":
            self._json(200, {"jobs": studio.jobs.list()})
        elif match := _JOB_PATH.fullmatch(path):
            identifier, action = match.groups()
            if not action:
                self._json(200, studio.jobs.get(identifier))
            elif action == "geometry":
                self._json(200, studio.jobs.geometry(identifier))
            elif action == "preview" or action.startswith("files/"):
                format_name = action.removeprefix("files/")
                file = studio.jobs.output_file(identifier, format_name)
                content_type = _DOWNLOAD_TYPES.get(format_name, "application/octet-stream")
                self._file(file, content_type, attachment=action != "preview" and format_name not in ("poster","minimap"))
            else:
                raise RequestError(404, "没有找到此接口。")
        else:
            self._static(path)

    def _write(self, path, query):
        studio = self.server.studio
        if assistant_api.handle(self,path,query,True):
            return
        if path.startswith(("/api/projects", "/api/ac")) and project_api.write(self,path):
            return
        if path == "/api/map-snapshots":
            record = self._json_body(2 * _MIB)
            self._json(201, {"id": self.server.studio.map_snapshots.save(record)})
        elif path == "/api/shutdown" and getattr(self.server, "headless", False):
            _fields(self._json_body(), ())
            self._json(200, {"closing": True})
            self.server.shutdown()
        elif path == "/api/search":
            body = _fields(self._json_body(), ("query", "limit"), ("query",))
            self._json(200, {"places": studio.sources.search(body["query"], body.get("limit", 5))})
        elif path == "/api/route":
            self._json(200, studio.route(self._json_body()))
        elif path == "/api/route/cancel":
            self._json(200, studio.cancel_preview(self._json_body()))
        elif path == "/api/jobs":
            self._json(202, studio.build(self._json_body()))
        elif path == "/api/import":
            result = self._upload(query)
            self._json(202 if "id" in result else 200, result)
        elif match := _JOB_PATH.fullmatch(path):
            identifier, action = match.groups()
            if action == "cancel":
                _fields(self._json_body(), ())
                self._json(200, studio.jobs.cancel(identifier))
                return
            if action != "open-folder":
                raise RequestError(404, "没有找到此接口。")
            _fields(self._json_body(), ())
            _open_folder(studio.jobs.folder(identifier))
            self._json(200, {"opened": True})
        else:
            raise RequestError(404, "没有找到此接口。")

    def _handle(self):
        try:
            if not self._allowed():
                raise RequestError(403, "此服务仅由本机工作台访问。")
            target = urlsplit(self.path)
            if target.scheme or target.netloc or target.fragment:
                raise RequestError(400, "请求路径无效。")
            if self.command == "POST":
                self._write(target.path, target.query)
            elif self.command in ("GET", "HEAD"):
                self._read(target.path,target.query)
            else:
                raise RequestError(405, "此接口不接受该请求方法。")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            self.close_connection = True
        except RequestError as error:
            self._error(error.status, str(error))
        except RouteLegError as error:
            self._error(400, str(error), error.details)
        except FileNotFoundError as error:
            self._error(404, str(error))
        except (ValueError, TypeError, UnicodeError) as error:
            self._error(400, str(error))
        except OSError as error:
            _log.debug("Studio I/O failure", exc_info=error)
            self._error(500, "读取或写入本机文件时出错。")
        except Exception:
            _log.exception("Studio request failed")
            self._error(500, "工作台处理请求时出错。")

    def _error(self, status, detail, details=None):
        self.close_connection = True
        try:
            self._json(status, {"error": detail, **({"details":details} if details is not None else {})})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            pass

    do_GET = do_HEAD = do_POST = do_OPTIONS = _handle


class _StudioServer(ThreadingHTTPServer):
    def server_bind(self):
        # Numeric loopback addresses do not need HTTPServer's reverse DNS
        # lookup. An offline studio must be able to bind without a resolver.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self):
        try:
            super().server_close()
        finally:
            if hasattr(self, "studio"):
                self.studio.close()


class _StudioServerV6(_StudioServer):
    address_family = socket.AF_INET6


def make_studio(cache_dir: Path, output_dir: Path, host="127.0.0.1", port=0) -> ThreadingHTTPServer:
    """Bind a workbench to a loopback socket. The caller runs and shuts down its HTTP loop."""
    host = "127.0.0.1" if host == "localhost" else host
    address = ipaddress.ip_address(host)
    if not address.is_loopback:
        raise ValueError("桌面工作台只能监听回环地址。")
    server_type = _StudioServerV6 if address.version == 6 else _StudioServer
    assets = _asset_root()
    server = server_type((str(address), port), _Handler)
    try:
        actual_port = server.server_port
        names = {f"[{address}]", "localhost"} if address.version == 6 else {str(address), "localhost"}
        server.host_headers = {f"{name}:{actual_port}" for name in names}
        if actual_port == 80:
            server.host_headers.update(names)
        server.assets = assets
        server.studio = _Studio(Path(cache_dir).resolve(), Path(output_dir))
    except BaseException:
        server.server_close()
        raise
    return server
