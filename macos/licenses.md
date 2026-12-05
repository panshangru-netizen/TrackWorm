# TrackWorm macOS distribution notices

TrackWorm's code and examples use PolyForm Noncommercial 1.0.0.
See `LICENSE` and `NOTICE` for the project terms and bundled data attribution.
This directory contains the licenses for bundled Python, Tcl/Tk, NumPy, Pillow,
the PyInstaller bootloader, Shapely, truststore, and Leaflet. The Mac package
uses system Cocoa, WebKit, and Accelerate frameworks.

The Shapely wheel links to GEOS 3.13.1 dynamically. Its license is included with
the Shapely notices, and the matching GEOS release archive is in
`third-party-source/` in the repository. Users can debug a build using a
compatible modified GEOS. Build the app with a Shapely wheel linked to the
modified GEOS and rerun the macOS build script to sign the resulting bundle.
