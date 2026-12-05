"""Verify the exact archived macOS build and its offline studio pipeline."""

import argparse
from hashlib import file_digest
from io import BytesIO
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import Request, urlopen
from zipfile import ZipFile


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def verify_bundle(app):
    command("codesign", "--verify", "--deep", "--strict", app)
    with (app / "Contents/Info.plist").open("rb") as file:
        metadata = plistlib.load(file)
    check(metadata["LSMinimumSystemVersion"] == "14.0", "Unexpected macOS deployment target")
    native = []
    # PyInstaller places the actual arm64 libraries in Frameworks.
    for path in (app / "Contents").rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as file:
            magic = file.read(4)
        if magic not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            continue
        architecture = command("lipo", "-archs", path)
        check(architecture == "arm64", f"Non-arm64 binary: {path} ({architecture})")
        builds = command("xcrun", "vtool", "-show-build", path)
        match = re.search(r"(?:minos|version)\s+(\d+(?:\.\d+)+)", builds)
        check(match and tuple(map(int, match[1].split(".")[:2])) <= (14, 0),
              f"Binary requires macOS later than 14.0: {path}\n{builds}")
        native.append(path)
    executable = app / "Contents/MacOS/TrackWorm"
    check(executable in native and any(p.name == "libTrackWormStudio.dylib" for p in native), "Native host missing")
    print(f"Verified {len(native)} signed arm64 Mach-O binaries, app version {command(executable, '--version')}")
    licenses = command(executable, "--licenses")
    check(all(name in licenses for name in ("PolyForm", "GEOS", "truststore")), "Missing bundled licenses")
    return executable


def request(base, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    with urlopen(Request(base.rstrip("/") + path, data=data, headers=headers), timeout=15) as response:
        content = response.read()
        return json.loads(content) if response.headers.get_content_type() == "application/json" else content


def verify_studio(executable, root):
    root.mkdir()
    env = {**os.environ, "TRACKWORM_STUDIO_DATA": str(root / "data"), "TRACKWORM_OUTPUT": str(root / "projects"),
           "TRACKWORM_TILE_URL": "off", "TRACKWORM_PHOTON": "off"}
    log = root / "studio.log"
    with log.open("w") as output, subprocess.Popen([executable, "--studio-server"], env=env,
                                                   stdin=subprocess.DEVNULL,
                                                   stdout=output, stderr=subprocess.STDOUT) as process:
        try:
            deadline = monotonic() + 45
            base = None
            while monotonic() < deadline and process.poll() is None:
                if match := re.search(r"^http://127\.0\.0\.1:\d+/$", log.read_text(), re.M):
                    base = match[0]
                    break
                sleep(.1)
            check(base, f"Packaged studio failed to start (exit={process.poll()}):\n{log.read_text()}")
            check(b"TrackWorm" in request(base, "/"), "Studio UI missing")
            check(b"Leaflet" in request(base, "/assets/vendor/leaflet/leaflet.js"), "Leaflet missing")
            check(request(base, "/api/config")["tile_url"] == "", "Expected offline tile settings")
            job = request(base, "/api/jobs", {
                "name": "Wutong offline smoke",
                "mode": "roundtrip",
                "start": [22.5641988, 114.1725749],
                "end": [22.5609921, 114.1798073],
                "settings": {"road_spacing": 4, "terrain_spacing": 30, "vegetation": False},
                "formats": ["project", "ac", "obj", "fbx"],
            })
            deadline = monotonic() + 120
            while monotonic() < deadline:
                result = request(base, f"/api/jobs/{job['id']}")
                if result["status"] in ("ready", "error", "cancelled"):
                    break
                sleep(.2)
            check(result["status"] == "ready", f"Offline job failed: {result}")
            check(len(result["scene"]["route_lengths_m"]) == 2, "Expected both directions")
            check(request(base, result["preview_url"]).startswith(b"TWBVIEW"), "Invalid preview")
            files = {file["format"]: file["url"] for file in result["files"]}
            check({"project", "ac", "obj", "fbx", "minimap"} <= files.keys(), f"Missing outputs: {files}")
            with ZipFile(BytesIO(request(base, files["ac"]))) as track:
                check(track.testzip() is None, "Invalid AC ZIP")
                names = track.namelist()
                for layout in ("outbound", "return"):
                    check(any(name.endswith(f"/models_{layout}.ini") for name in names), f"Missing {layout} model")
                    check(any(name.endswith(f"/{layout}/map.png") for name in names), f"Missing {layout} minimap")
                models = [name for name in names if name.endswith(".kn5")]
                check(len(models) == 3 and all(track.read(name).startswith(b"sc6969") for name in models),
                      "Invalid KN5 contents")
            with ZipFile(BytesIO(request(base, files["project"]))) as project:
                check(project.testzip() is None and "model.json" in project.namelist(), "Invalid project")
            check(request(base, files["fbx"]).startswith(b"Kaydara FBX Binary"), "Invalid FBX")
            print(f"Offline round trip built in {result['elapsed_s']:.2f}s and produced KN5, TWPROJ, OBJ and FBX")
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    archive = parser.parse_args().archive.resolve()
    with archive.open("rb") as file:
        actual = file_digest(file, "sha256").hexdigest()
    expected = archive.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
    check(actual == expected, "ZIP checksum mismatch")
    with TemporaryDirectory(prefix="trackworm-macos-") as folder:
        root = Path(folder)
        command("ditto", "-x", "-k", archive, root)
        verify_studio(verify_bundle(root / "TrackWorm.app"), root / "studio")


if __name__ == "__main__":
    sys.exit(main())
