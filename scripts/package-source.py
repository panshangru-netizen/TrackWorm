"""Package the original application, bundled data, dependency notices and upstream sources."""

import argparse
import base64
from hashlib import new as hash_new
from pathlib import Path
import sys
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from trackbench import VERSION


UPSTREAM = (
    ("geos-3.13.1.tar.bz2", "https://download.osgeo.org/geos/geos-3.13.1.tar.bz2",
     "sha256", bytes.fromhex("df2c50503295f325e7c8d7b783aca8ba4773919cde984193850cf9e361dfd28c")),
    ("leaflet-1.9.4.tgz", "https://registry.npmjs.org/leaflet/-/leaflet-1.9.4.tgz",
     "sha512", base64.b64decode("nxS1ynzJOmOlHp+iL3FyWqK89GtNL8U8rvlMOsQdTTssxZwCXh8N2NB3GDQOL+YR3XnWyZAxwQixURb+FA74PA==")),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args()
    files = [ROOT / name for name in (".gitignore", "LICENSE", "NOTICE", "README.md", "launch.py",
                                       "requirements-core.txt", "requirements-build.txt",
                                       "requirements-macos.txt", "run-core.cmd")]
    for directory in (".github", "docs", "examples", "macos", "scripts", "tests", "trackbench", "windows"):
        files.extend(path for path in (ROOT / directory).rglob("*")
                     if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}
                     and "studio-host" not in path.relative_to(ROOT).parts)
    args.cache.mkdir(parents=True, exist_ok=True)
    extras = {}
    for name, url, algorithm, digest in UPSTREAM:
        available = [ROOT / "third-party-source" / name, args.cache / name]
        for candidate in available:
            if candidate.is_file() and hash_new(algorithm, candidate.read_bytes()).digest() == digest:
                break
        else:
            candidate = args.cache / name
            with urlopen(url, timeout=45) as response:
                raw = response.read(32 * 1024 * 1024)
            if hash_new(algorithm, raw).digest() != digest:
                raise ValueError(f"Upstream checksum mismatch: {name}")
            candidate.write_bytes(raw)
        extras[name] = candidate
    args.destination.mkdir(parents=True, exist_ok=True)
    output = args.destination / f"TrackWorm-{VERSION}-Source.zip"
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as bundle:
        for path in sorted(files):
            bundle.write(path, path.relative_to(ROOT).as_posix())
        for name, path in extras.items():
            bundle.write(path, "third-party-source/" + name, compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(output) as bundle:
        if bundle.testzip() is not None:
            raise ValueError("Source archive CRC failed")
        for path in files:
            assert bundle.read(path.relative_to(ROOT).as_posix()) == path.read_bytes()
    print(output)


if __name__ == "__main__":
    main()
