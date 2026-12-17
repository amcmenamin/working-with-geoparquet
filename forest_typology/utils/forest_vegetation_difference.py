"""Compare ForTy forest with topographic vegetation, cell by cell, per tile.

Three steps, each a subcommand that writes one GeoTIFF per tile on the tile's
own ForTy grid (same CRS, transform, size and 10 m cells), so the cells of
every output line up exactly:

``forest``
    Part 1. Reads one band (default 6) from each tile VRT and writes
    ``<output>/<tile>_forest.tif``: 1 where the valid value is less than or
    equal to ``--threshold`` (default 75), 0 where it is above, and 255
    (nodata) where ForTy has no data. This is the raster form of
    ``binary_classify_vrt_extract.py --band 6 --threshold 75``. ForTy has no
    data over the sea and beyond the edge of each UTM zone, where a
    neighbouring tile covers the ground, so 0 and 255 are kept apart.

``vegetation``
    Part 2. Merges the three class rasters from ``vegetation_to_raster.py``
    (exotic coniferous, exotic non-coniferous, native) into one raster per
    tile, ``<vegetation-folder>/vegetation/<tile>_vegetation.tif``: 1 where any
    class is present, otherwise 0 (nodata).

``compare``
    Part 3. Compares the two per tile and writes
    ``<output>/<tile>_difference.tif``:

    ===  ===============================================
    0    neither (nodata)
    1    ForTy forest only (no topo vegetation)
    2    topo vegetation only (no ForTy forest)
    3    both agree
    4    topo vegetation where ForTy has no data
    ===  ===============================================

Every step skips a tile whose output exists unless ``--overwrite`` is given,
and writes a CSV of hectares per tile (10 m UTM cells, not true area;
neighbouring tiles overlap, so the figures do not add up to a national total).

Example::

    uv run python utils\\forest_vegetation_difference.py forest ^
      --vrt-folder C:\\Data\\forests\\forest-typology-2025 ^
      --output-folder C:\\Data\\forests\\forest-nz-2025
    uv run python utils\\forest_vegetation_difference.py vegetation ^
      --vegetation-folder C:\\Data\\forests\\vegetation-raster
    uv run python utils\\forest_vegetation_difference.py compare ^
      --forest-folder C:\\Data\\forests\\forest-nz-2025 ^
      --vegetation-folder C:\\Data\\forests\\vegetation-raster ^
      --output-folder C:\\Data\\forests\\forest-vegetation-difference-2025
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path
from time import perf_counter

# Sets PROJ_DATA before rasterio loads (see _use_bundled_proj_data).
from utils.vegetation_to_raster import CLASSES, output_path  # noqa: I001

import numpy as np  # noqa: E402
import rasterio  # noqa: E402

from src.common.logging_utils import close_logging, configure_logging  # noqa: E402
from src.raster.classify_vrt_bands import rasterio_options  # noqa: E402

logger = logging.getLogger("forest_vegetation_difference")

PRESENT = 1
NODATA = 0
# Forest raster: ForTy's own convention, so "not forest" and "no ForTy data"
# stay apart (ForTy has no data over the sea and beyond its UTM zone edge).
NOT_FOREST = 0
FORTY_NODATA = 255
# Difference raster.
FOREST_ONLY = 1
VEGETATION_ONLY = 2
BOTH = 3
VEGETATION_NO_FORTY = 4
DEFAULT_BAND = 6
DEFAULT_THRESHOLD = 75.0
VEGETATION_NAME = "vegetation"

# Summary CSV column -> raster value it counts, per step.
FOREST_COLUMNS = {"forest_ha": PRESENT, "forty_nodata_ha": FORTY_NODATA}
VEGETATION_COLUMNS = {"vegetation_ha": PRESENT}
DIFFERENCE_COLUMNS = {
    "forest_only_ha": FOREST_ONLY,
    "vegetation_only_ha": VEGETATION_ONLY,
    "both_ha": BOTH,
    "vegetation_no_forty_ha": VEGETATION_NO_FORTY,
}


# ---------------------------------------------------------------- file names


def forest_path(folder: str | Path, tile: str) -> Path:
    return Path(folder) / f"{tile}_forest.tif"


def vegetation_path(vegetation_folder: str | Path, tile: str) -> Path:
    return output_path(vegetation_folder, tile, VEGETATION_NAME)


def difference_path(folder: str | Path, tile: str) -> Path:
    return Path(folder) / f"{tile}_difference.tif"


def _tiles(paths: Sequence[Path], suffix: str, pattern: str) -> list[str]:
    tiles = {path.name[: -len(suffix)] for path in paths if path.name.endswith(suffix)}
    return sorted(tile for tile in tiles if fnmatch(tile, pattern))


# ------------------------------------------------------------------- writing


def write_raster(
    path: Path,
    data: np.ndarray,
    profile_from: rasterio.io.DatasetReader,
    *,
    description: str,
    tags: dict[str, str],
    nodata: int = NODATA,
) -> None:
    """Single-band uint8, tiled, zstd GeoTIFF on ``profile_from``'s grid, atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".partial.tif")
    profile = {
        "driver": "GTiff",
        "height": profile_from.height,
        "width": profile_from.width,
        "count": 1,
        "dtype": "uint8",
        "crs": profile_from.crs,
        "transform": profile_from.transform,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "zstd",
        "predictor": 2,
    }
    try:
        with rasterio.open(temporary, "w", **profile) as dataset:
            dataset.write(data.astype(np.uint8, copy=False), 1)
            dataset.set_band_description(1, description)
            dataset.update_tags(**tags)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _cell_ha(dataset: rasterio.io.DatasetReader) -> float:
    return abs(dataset.transform.a * dataset.transform.e) / 10_000


def hectares(data: np.ndarray, cell_ha: float, columns: dict[str, int]) -> dict[str, float]:
    """Hectares of each raster value named in ``columns``."""
    counts = np.bincount(data.ravel(), minlength=256)
    return {name: round(float(counts[value]) * cell_ha, 2) for name, value in columns.items()}


def _check_same_grid(tile: str, *datasets: rasterio.io.DatasetReader) -> None:
    first = datasets[0]
    for other in datasets[1:]:
        if (other.crs, other.transform, other.shape) != (first.crs, first.transform, first.shape):
            raise ValueError(
                f"{tile}: {other.name} is not on the same grid as {first.name}"
            )


# --------------------------------------------------------------------- steps


def make_forest(
    vrt: Path,
    output: Path,
    *,
    band: int = DEFAULT_BAND,
    threshold: float = DEFAULT_THRESHOLD,
) -> dict[str, float]:
    """Part 1: 1 forest (valid and ``<= threshold``), 0 not forest, 255 no data."""
    with rasterio.open(vrt) as dataset:
        if band > dataset.count:
            raise ValueError(f"{vrt} has {dataset.count} band(s), not band {band}")
        values = dataset.read(band, masked=True)
        valid = ~np.ma.getmaskarray(values)
        forest = np.full(values.shape, FORTY_NODATA, dtype=np.uint8)
        forest[valid] = NOT_FOREST
        forest[valid & (np.asarray(values.data) <= threshold)] = PRESENT
        write_raster(
            output,
            forest,
            dataset,
            description="forest",
            nodata=FORTY_NODATA,
            tags={
                "tile": vrt.stem,
                "source": vrt.name,
                "band": str(band),
                "threshold": f"{threshold:g}",
                "values": f"{PRESENT} = band {band} <= {threshold:g}, "
                f"{NOT_FOREST} = above threshold, "
                f"{FORTY_NODATA} (nodata) = no ForTy data",
            },
        )
        return hectares(forest, _cell_ha(dataset), FOREST_COLUMNS)


def make_vegetation(vegetation_folder: Path, tile: str, output: Path) -> dict[str, float]:
    """Part 2: ``1`` where any of the vegetation classes is present."""
    inputs = [output_path(vegetation_folder, tile, item.name) for item in CLASSES]
    datasets = [rasterio.open(path) for path in inputs]
    try:
        _check_same_grid(tile, *datasets)
        present = np.zeros(datasets[0].shape, dtype=bool)
        for dataset in datasets:
            present |= dataset.read(1) == PRESENT
        merged = present.astype(np.uint8)
        write_raster(
            output,
            merged,
            datasets[0],
            description=VEGETATION_NAME,
            tags={
                "tile": tile,
                "source": ", ".join(path.name for path in inputs),
                "values": f"{PRESENT} = any of "
                + ", ".join(item.name for item in CLASSES)
                + f"; {NODATA} (nodata) = none",
            },
        )
        return hectares(merged, _cell_ha(datasets[0]), VEGETATION_COLUMNS)
    finally:
        for dataset in datasets:
            dataset.close()


def difference_codes(forest: np.ndarray, vegetation: np.ndarray) -> np.ndarray:
    """Per-cell difference code from a forest raster and a 0/1 vegetation raster."""
    has_data = forest != FORTY_NODATA
    is_forest = forest == PRESENT
    is_vegetation = vegetation == PRESENT
    code = np.full(forest.shape, NODATA, dtype=np.uint8)
    code[is_forest & ~is_vegetation] = FOREST_ONLY
    code[has_data & ~is_forest & is_vegetation] = VEGETATION_ONLY
    code[is_forest & is_vegetation] = BOTH
    code[~has_data & is_vegetation] = VEGETATION_NO_FORTY
    return code


def make_difference(
    forest_file: Path, vegetation_file: Path, tile: str, output: Path
) -> dict[str, float]:
    """Part 3: see ``difference_codes`` and the module docstring."""
    with rasterio.open(forest_file) as forest_ds, rasterio.open(vegetation_file) as veg_ds:
        _check_same_grid(tile, forest_ds, veg_ds)
        if forest_ds.nodata != FORTY_NODATA:
            raise ValueError(
                f"{forest_file} has nodata {forest_ds.nodata}, not {FORTY_NODATA}; "
                "rerun the forest step with --overwrite"
            )
        code = difference_codes(forest_ds.read(1), veg_ds.read(1))
        write_raster(
            output,
            code,
            forest_ds,
            description="forest_vegetation_difference",
            tags={
                "tile": tile,
                "forest": forest_file.name,
                "vegetation": vegetation_file.name,
                "values": f"{FOREST_ONLY} = ForTy forest only, "
                f"{VEGETATION_ONLY} = topo vegetation only, {BOTH} = both, "
                f"{VEGETATION_NO_FORTY} = topo vegetation where ForTy has no data, "
                f"{NODATA} (nodata) = neither",
            },
        )
        return hectares(code, _cell_ha(forest_ds), DIFFERENCE_COLUMNS)


def _read_ha(path: Path, columns: dict[str, int]) -> dict[str, float]:
    """Hectares for a kept output, re-read from the raster itself."""
    with rasterio.open(path) as dataset:
        return hectares(dataset.read(1), _cell_ha(dataset), columns)


# ----------------------------------------------------------------- the runner


def _run_tiles(
    tiles: Sequence[str],
    target: Callable[[str], Path],
    work: Callable[[str], dict[str, float]],
    columns: dict[str, int],
    summary: Path,
    *,
    overwrite: bool,
    workers: int,
) -> int:
    """Run ``work`` for each tile in a thread pool and write the summary CSV."""

    def one(tile: str) -> dict[str, object]:
        started = perf_counter()
        path = target(tile)
        try:
            if path.exists() and not overwrite:
                status, areas = "kept", _read_ha(path, columns)
            else:
                status, areas = "written", work(tile)
        except Exception as error:  # keep going; report at the end
            logger.exception("%s failed: %s", tile, error)
            return {"tile": tile, "status": "failed"}
        logger.info(
            "%s %s (%s) in %.1fs",
            tile, status,
            ", ".join(f"{key[:-3]} {value:,.2f} ha" for key, value in areas.items()),
            perf_counter() - started,
        )
        return {"tile": tile, "status": status, **areas}

    with rasterio.Env(**rasterio_options()):
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            rows = list(pool.map(one, tiles))

    header = ["tile", "status", *columns]
    summary.parent.mkdir(parents=True, exist_ok=True)
    with summary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, restval="")
        writer.writeheader()
        writer.writerows(rows)
    totals = {
        field: sum(float(row.get(field, 0) or 0) for row in rows) for field in columns
    }
    failed = sum(row["status"] == "failed" for row in rows)
    logger.info(
        "Summed over tiles (tiles overlap, so shared edges count twice): %s",
        ", ".join(f"{key[:-3]} {value:,.2f} ha" for key, value in totals.items()),
    )
    logger.info("Summary CSV: %s", summary)
    logger.info("Done: %d tile(s), %d failed", len(rows), failed)
    return 1 if failed else 0


def _forest(arguments: argparse.Namespace) -> int:
    vrts = sorted(Path(arguments.vrt_folder).glob("*.vrt"))
    tiles = _tiles(vrts, ".vrt", arguments.tile_pattern)
    if not tiles:
        logger.error("No VRTs matching %r in %s", arguments.tile_pattern, arguments.vrt_folder)
        return 1
    logger.info(
        "Forest (band %d <= %g) for %d tile(s) from %s",
        arguments.band, arguments.threshold, len(tiles), arguments.vrt_folder,
    )
    out = arguments.output_folder
    return _run_tiles(
        tiles,
        lambda tile: forest_path(out, tile),
        lambda tile: make_forest(
            Path(arguments.vrt_folder) / f"{tile}.vrt",
            forest_path(out, tile),
            band=arguments.band,
            threshold=arguments.threshold,
        ),
        FOREST_COLUMNS,
        out / "forest_summary.csv",
        overwrite=arguments.overwrite,
        workers=arguments.workers,
    )


def _vegetation(arguments: argparse.Namespace) -> int:
    folder = arguments.vegetation_folder
    found = [
        set(_tiles(list((folder / item.name).glob("*.tif")), f"_{item.name}.tif", arguments.tile_pattern))
        for item in CLASSES
    ]
    tiles = sorted(set.intersection(*found))
    missing = sorted(set.union(*found) - set(tiles))
    if missing:
        logger.warning("%d tile(s) lack a class raster and are skipped: %s",
                       len(missing), ", ".join(missing[:10]))
    if not tiles:
        logger.error("No tiles with all three class rasters in %s", folder)
        return 1
    logger.info("Vegetation (any of %s) for %d tile(s)",
                ", ".join(item.name for item in CLASSES), len(tiles))
    return _run_tiles(
        tiles,
        lambda tile: vegetation_path(folder, tile),
        lambda tile: make_vegetation(folder, tile, vegetation_path(folder, tile)),
        VEGETATION_COLUMNS,
        folder / VEGETATION_NAME / "vegetation_summary.csv",
        overwrite=arguments.overwrite,
        workers=arguments.workers,
    )


def _compare(arguments: argparse.Namespace) -> int:
    forest_tiles = set(_tiles(list(arguments.forest_folder.glob("*_forest.tif")), "_forest.tif", arguments.tile_pattern))
    veg_folder = arguments.vegetation_folder / VEGETATION_NAME
    veg_tiles = set(_tiles(list(veg_folder.glob("*.tif")), f"_{VEGETATION_NAME}.tif", arguments.tile_pattern))
    tiles = sorted(forest_tiles & veg_tiles)
    for label, only in (("forest", forest_tiles - veg_tiles), ("vegetation", veg_tiles - forest_tiles)):
        if only:
            logger.warning("%d tile(s) only have a %s raster and are skipped: %s",
                           len(only), label, ", ".join(sorted(only)[:10]))
    if not tiles:
        logger.error("No tiles have both a forest and a vegetation raster")
        return 1
    logger.info(
        "Comparing %d tile(s): %d = forest only, %d = vegetation only, %d = both, "
        "%d = vegetation where ForTy has no data",
        len(tiles), FOREST_ONLY, VEGETATION_ONLY, BOTH, VEGETATION_NO_FORTY,
    )
    out = arguments.output_folder
    return _run_tiles(
        tiles,
        lambda tile: difference_path(out, tile),
        lambda tile: make_difference(
            forest_path(arguments.forest_folder, tile),
            vegetation_path(arguments.vegetation_folder, tile),
            tile,
            difference_path(out, tile),
        ),
        DIFFERENCE_COLUMNS,
        out / "difference_summary.csv",
        overwrite=arguments.overwrite,
        workers=arguments.workers,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare ForTy forest with topographic vegetation on the ForTy tile grids."
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--tile-pattern", default="*", help="Glob on the tile id (default: every tile).")
    common.add_argument("--overwrite", action="store_true", help="Replace existing outputs.")
    common.add_argument("--workers", type=int, default=8, help="Tiles processed at once (default: 8).")
    steps = parser.add_subparsers(dest="step", required=True)

    forest = steps.add_parser("forest", parents=[common], help="Part 1: forest raster per tile from a VRT band.")
    forest.add_argument("--vrt-folder", type=Path, required=True)
    forest.add_argument("--output-folder", type=Path, required=True)
    forest.add_argument("--band", type=int, default=DEFAULT_BAND)
    forest.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    forest.set_defaults(run=_forest, log_folder="output_folder")

    vegetation = steps.add_parser("vegetation", parents=[common], help="Part 2: merge the class rasters per tile.")
    vegetation.add_argument("--vegetation-folder", type=Path, required=True)
    vegetation.set_defaults(run=_vegetation, log_folder="vegetation_folder")

    compare = steps.add_parser("compare", parents=[common], help="Part 3: where forest and vegetation differ.")
    compare.add_argument("--forest-folder", type=Path, required=True)
    compare.add_argument("--vegetation-folder", type=Path, required=True)
    compare.add_argument("--output-folder", type=Path, required=True)
    compare.set_defaults(run=_compare, log_folder="output_folder")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    if arguments.step == "forest" and arguments.band < 1:
        _parser().error("--band must be at least 1")
    log_folder = getattr(arguments, arguments.log_folder)
    if arguments.step == "vegetation":
        log_folder = log_folder / VEGETATION_NAME
    log_path = configure_logging(
        logger, log_folder / f"forest_vegetation_{arguments.step}.log", stdout=True
    )
    started = perf_counter()
    try:
        return arguments.run(arguments)
    finally:
        logger.info("Finished in %.1fs; log %s", perf_counter() - started, log_path)
        close_logging(logger)


if __name__ == "__main__":
    sys.exit(main())
