"""Desktop entry point and a repeatable command-line export path."""

import argparse
import json
from pathlib import Path
import sys

from trackbench import VERSION


def make_parser():
    parser = argparse.ArgumentParser(description="TrackWorm")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--licenses", action="store_true", help="Show application and dependency licenses")
    parser.add_argument("--route", type=Path, help="GPX, KML, GeoJSON or CSV input")
    parser.add_argument("--output", type=Path, help="Export to this AC ZIP")
    parser.add_argument("--width", type=float, default=8.0)
    parser.add_argument("--spacing", type=float, default=3.0)
    parser.add_argument("--open-route", action="store_true")
    parser.add_argument("--dem", type=Path, action="append", default=[])
    parser.add_argument("--smoke-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--studio-server", action="store_true", help="Serve the interactive local map studio")
    parser.add_argument("--classic", action="store_true", help="Open the legacy local route editor and height profile")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--core"]:
        from trackbench.backend.cli import main as run_core

        return run_core(argv[1:])

    args = make_parser().parse_args(argv)
    if args.licenses:
        resources = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        licenses = resources / "macos" / "licenses" if sys.platform == "darwin" and getattr(sys, "frozen", False) else resources / "windows" / "licenses"
        paths = [resources / "LICENSE", resources / "NOTICE", licenses / "README.md"]
        paths.extend(path for path in sorted(licenses.rglob("*")) if path.is_file() and path not in paths)
        for path in paths:
            print(path.read_text(encoding="utf-8", errors="replace"))
        return 0
    if args.smoke_dir is not None:
        from trackbench.ui import run

        run(smoke_dir=args.smoke_dir)
        return

    if args.output is not None:
        from trackbench.export import export_ac
        from trackbench.geometry import Settings
        from trackbench.project import Project
        from trackbench.route import demo_route, load_route

        route = load_route(args.route) if args.route else demo_route()
        settings = Settings(width=args.width, spacing=args.spacing, closed=not args.open_route)
        report = export_ac(Project(route, settings, tuple(args.dem)).build(), args.output)
        print(json.dumps(report, ensure_ascii=False, default=str))
        return

    if args.classic:
        from trackbench.ui import run
        return run(route_path=args.route)
    try:
        from trackbench.studio.desktop import run

        return run(route_path=args.route, serve_only=args.studio_server)
    except Exception:
        if not args.studio_server:
            raise
        # Keep headless startup errors visible to terminals and CI.
        import traceback

        traceback.print_exc()
        return 1


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    raise SystemExit(main())
