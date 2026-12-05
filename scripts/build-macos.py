"""Build and archive the native Apple Silicon TrackWorm application."""

import argparse
from importlib.metadata import distribution
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import sysconfig

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from trackbench import VERSION

BUNDLE_ID = "org.trackworm.TrackWorm"
MINIMUM_MACOS = "14.0"


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def copy_licenses(destination):
    destination.mkdir(parents=True, exist_ok=True)
    shared = ROOT / "windows" / "licenses"
    shutil.copyfile(ROOT / "macos" / "licenses.md", destination / "README.md")
    shutil.copyfile(Path(sysconfig.get_path("stdlib")) / "LICENSE.txt", destination / "CPython.txt")
    for name in ("Leaflet-BSD.txt", "OpenStreetMap-ODbL.txt", "TCL.txt", "TK.txt"):
        shutil.copyfile(shared / name, destination / name)
    for package in ("numpy", "Pillow", "PyInstaller", "Shapely", "truststore"):
        metadata = distribution(package)
        for license_name in metadata.metadata.get_all("License-File", []):
            source = Path(metadata.locate_file(next(
                path for path in metadata.files
                if ".dist-info/licenses/" in path.as_posix()
                and path.as_posix().split(".dist-info/licenses/", 1)[1] == license_name
            )))
            target = destination / package / license_name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT / "dist")
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build" / "macos")
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("Use an arm64 Python interpreter on Apple Silicon.")
    if tuple(map(int, platform.mac_ver()[0].split(".")[:2])) < (14, 0):
        parser.error("Building the macOS package requires macOS 14 or later.")

    import numpy
    if numpy.__config__.CONFIG["Build Dependencies"]["blas"]["name"] != "accelerate":
        parser.error("Install the macosx_14_0_arm64 NumPy wheel from requirements-macos.txt.")

    work = args.build_dir.resolve()
    destination = args.destination.resolve()
    work.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=True, exist_ok=True)
    host = work / "libTrackWormStudio.dylib"
    icon = work / "TrackWorm.icns"
    licenses = work / "licenses"
    run("xcrun", "clang", "-arch", "arm64", f"-mmacosx-version-min={MINIMUM_MACOS}",
        "-dynamiclib", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
        "-framework", "Cocoa", "-framework", "WebKit", ROOT / "macos" / "StudioHost.m", "-o", host)

    from PIL import Image
    with Image.open(ROOT / "trackbench/studio/web/brand/trackworm-icon.png") as original:
        original.convert("RGBA").save(icon, format="ICNS")

    copy_licenses(licenses)
    bundle_dist = work / "bundled"
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--target-architecture", "arm64", "--name", "TrackWorm", "--icon", icon,
        "--osx-bundle-identifier", BUNDLE_ID,
        "--distpath", bundle_dist, "--workpath", work / "pyinstaller", "--specpath", work,
        "--add-binary", f"{host}:.",
        "--add-data", f"{licenses}:macos/licenses",
        "--add-data", f"{ROOT / 'LICENSE'}:.", "--add-data", f"{ROOT / 'NOTICE'}:.",
        "--add-data", f"{ROOT / 'trackbench/studio/web'}:trackbench/studio/web",
        "--add-data", f"{ROOT / 'trackbench/studio/data'}:trackbench/studio/data",
        "--runtime-hook", ROOT / "macos/system_trust.py", ROOT / "launch.py")

    built = bundle_dist / "TrackWorm.app"
    info = built / "Contents/Info.plist"
    with info.open("rb") as file:
        metadata = plistlib.load(file)
    metadata.update(CFBundleShortVersionString=VERSION.split("-", 1)[0], CFBundleVersion=VERSION.split("-", 1)[0],
                    LSMinimumSystemVersion=MINIMUM_MACOS, NSHighResolutionCapable=True,
                    LSArchitecturePriority=["arm64"], LSRequiresNativeExecution=True)
    with info.open("wb") as file:
        plistlib.dump(metadata, file)
    run("codesign", "--force", "--sign", "-", built)
    run("codesign", "--verify", "--deep", "--strict", built)

    app = destination / built.name
    if app.exists():
        shutil.rmtree(app)
    run("ditto", built, app)
    archive = destination / f"TrackWorm-{VERSION}-macOS-arm64.zip"
    archive.unlink(missing_ok=True)
    run("ditto", "-c", "-k", "--keepParent", "--sequesterRsrc", app, archive)
    run("unzip", "-tq", archive)

    from hashlib import file_digest
    with archive.open("rb") as file:
        checksum = file_digest(file, "sha256").hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    print(archive)


if __name__ == "__main__":
    main()
