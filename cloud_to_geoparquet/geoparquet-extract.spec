"""Build the command-line tools into one PyInstaller onedir folder.

Each entry in TOOLS becomes its own executable. COLLECT gathers them into
dist/geoparquet-extract, where they share one set of libraries and one
config folder.
"""

from pathlib import Path

from PyInstaller.building.build_main import Analysis, COLLECT, EXE, PYZ


project_root = Path(SPECPATH)

# (executable name, entry-point script in src)
TOOLS = (
    ("geoparquet-extract", "run_extract_geoparquet.py"),
    ("stac-geoparquet-extract", "run_extract_stac_geoparquet.py"),
    ("create-parquet-stac", "run_create_stac.py"),
)

collected = []
for name, script in TOOLS:
    analysis = Analysis(
        [str(project_root / "src" / script)],
        pathex=[str(project_root), str(project_root / "src")],
        binaries=[],
        datas=[(str(project_root / "src" / "config"), "config")],
        hiddenimports=[],
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=[],
        noarchive=False,
    )
    pyz = PYZ(analysis.pure)
    executable = EXE(
        pyz,
        analysis.scripts,
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=True,
        console=True,
        contents_directory=".",
    )
    collected += [executable, analysis.binaries, analysis.datas]

COLLECT(
    *collected,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="geoparquet-extract",
)
