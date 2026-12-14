"""Find where a forest typology layer changed between two years, tile by tile.

Tiles come from one of two sources:

* ``--catalog-path``: a STAC catalog GeoParquet. Items for ``--year1`` and
  ``--year2`` are paired by tile ID and their TIFF URLs are read directly
  over HTTPS. Pairs whose catalog grids (``proj:code``, ``proj:shape``,
  ``proj:transform``) differ are reported as failed without being read.
* ``--year1-folder`` and ``--year2-folder``: folders of VRTs, paired by file
  name.

``--bbox`` (WGS84 longitude and latitude) or ``--aoi-path`` (any vector file)
limits the run to tiles whose footprint intersects that area. Whole tiles are
processed; they are not clipped to the area.

For each pair the run writes a change raster, a transition raster and a
transitions CSV for one layer (default ``plantation_forest``). A combined
``all_tiles_<layer>_transitions_<year1>_<year2>.csv`` lists every tile's
transitions, and the log ends with totals across all tiles.

``--each-year`` (catalog only) runs every consecutive pair of catalog years
instead of one pair: 2017-2018, 2018-2019 and so on. ``--year1`` and
``--year2`` then limit the range and default to the catalog's first and last
years. Each pair is written to its own ``change-<year1>-<year2>`` subfolder
of ``--output-folder``, with its own log and combined CSV, and a summary of
every pair is logged to ``identify_areas_of_change_each_year_<first>_<last>.log``.

``--merge`` runs ``merge-change-polygons`` on each pair's output folder once
its tiles are done, writing ``forest_change_<layer>_<year1>_<year2>.gpkg``
there. A GeoPackage that exists is kept when no tile was processed, unless
``--overwrite`` is given; otherwise it is rebuilt.

Tiles whose outputs already exist are skipped unless ``--overwrite`` is
given, so an interrupted run can be restarted. A tile that fails is logged
and the run moves on; the exit code is 1 if any tile failed.

Examples::

    uv run identify-areas-of-change ^
      --catalog-path C:\\Data\\forests\\catalog\\nz_mainland\\forest-typology-catalogs-source_coop\\items.parquet ^
      --year1 2017 --year2 2025 ^
      --bbox 176.0 -39.0 177.0 -38.0 ^
      --output-folder C:\\Data\\forests\\change-2017-2025

    uv run identify-areas-of-change ^
      --catalog-path C:\\Data\\forests\\catalog\\nz_mainland\\forest-typology-catalogs-source_coop\\items.parquet ^
      --each-year ^
      --bbox 176.0 -39.0 177.0 -38.0 ^
      --output-folder C:\\Data\\forests\\change-each-year
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq
import rasterio
from rasterio.warp import transform_bounds
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from src.common.logging_utils import close_logging, configure_logging
from src.forest_typology.add_forest_class_name import (
    DEFAULT_CLASSES_PATH,
    load_class_names,
)
from src.forest_typology.classify_and_export_forest_typology import (
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_BANDS,
    DEFAULT_CATALOG_HREF_FIELD,
    DEFAULT_CATALOG_YEAR_FIELD,
    DEFAULT_LAYERS_PATH,
    DEFAULT_MINIMUM_CONFIDENCE,
    load_layer_configs,
    validate_references,
)
from src.forest_typology.identify_areas_of_change import (
    DEFAULT_LAYER,
    TRANSITIONS_CSV_FIELDS,
    identify_areas_of_change,
    layer_code,
    layer_code_lookup,
    logger,
    source_stem,
    tile_output_paths,
)
from src.forest_typology.merge_change_polygons import (
    default_output_path,
    merge_change_polygons,
)
from src.forest_typology.merge_change_polygons import logger as merge_logger
from src.raster.classify_vrt_bands import rasterio_options


DEFAULT_PATTERN = "*"
DEFAULT_CATALOG_TILE_FIELD = "forty:tile_id"
WGS84 = "EPSG:4326"


@dataclass(frozen=True)
class TilePair:
    """The two sources for one tile, and what is known about them up front."""

    tile: str
    year1_source: str | Path
    year2_source: str | Path
    footprint: BaseGeometry | None = None  # WGS84
    grid_mismatch: str | None = None


@dataclass(frozen=True)
class PairRun:
    """What one year pair's run did."""

    year1: int
    year2: int
    output_folder: Path
    tiles: int
    processed: int
    skipped: int
    failed: int
    gained_ha: float
    lost_ha: float
    geopackage: Path | None = None
    merged_gained_ha: float | None = None
    merged_lost_ha: float | None = None
    merge_failed: bool = False


@dataclass(frozen=True)
class TilePairs:
    """Paired tiles, and tiles found in only one year."""

    pairs: list[TilePair]
    only_year1: list[str]
    only_year2: list[str]


def _tile_pattern(pattern: str) -> str:
    """Accept ``raster_59G_*`` or the older ``raster_59G_*.vrt`` form."""
    return pattern[:-4] if pattern.lower().endswith(".vrt") else pattern


def pairs_from_folders(
    year1_folder: str | Path,
    year2_folder: str | Path,
    pattern: str = DEFAULT_PATTERN,
) -> TilePairs:
    """Pair VRTs with the same file name in both folders, sorted by name."""
    folders = (Path(year1_folder), Path(year2_folder))
    for folder in folders:
        if not folder.is_dir():
            raise FileNotFoundError(f"Folder not found: {folder}")
    tile_pattern = _tile_pattern(pattern)
    found = [
        {
            path.stem: path
            for path in folder.iterdir()
            if path.is_file()
            and path.suffix.lower() == ".vrt"
            and fnmatch(path.stem, tile_pattern)
        }
        for folder in folders
    ]
    return _pair(found[0], found[1], lambda tile, a, b: TilePair(tile, a, b))


def pairs_from_catalog(
    catalog_path: str | Path,
    year1: int,
    year2: int,
    *,
    pattern: str = DEFAULT_PATTERN,
    year_field: str = DEFAULT_CATALOG_YEAR_FIELD,
    href_field: str = DEFAULT_CATALOG_HREF_FIELD,
    tile_field: str = DEFAULT_CATALOG_TILE_FIELD,
) -> TilePairs:
    """Pair one catalog item per tile for each year, with footprint and grid.

    The tile is ``tile_field`` when the catalog has it, else the TIFF file
    stem. Footprints are in WGS84.
    """
    path = Path(catalog_path)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog GeoParquet not found: {path}")
    schema = pq.ParquetFile(path).schema_arrow
    missing = [field for field in (year_field, href_field) if field not in schema.names]
    if missing:
        raise ValueError(
            f"Catalog {path} is missing field(s): {', '.join(missing)}. "
            f"Available fields: {', '.join(schema.names)}"
        )
    geometry_field = _primary_geometry_column(schema.metadata)
    columns = [year_field, href_field]
    if tile_field in schema.names:
        columns.append(tile_field)
    if geometry_field:
        catalog = gpd.read_parquet(path, columns=[*columns, geometry_field])
        if catalog.crs is not None and not catalog.crs.equals(WGS84):
            catalog = catalog.to_crs(WGS84)
    else:
        catalog = pd.read_parquet(path, columns=columns)

    years = pd.to_numeric(catalog[year_field], errors="coerce")
    tile_pattern = _tile_pattern(pattern)
    items: list[dict[str, tuple]] = [{}, {}]
    for year, found in zip((year1, year2), items):
        selected = catalog[years == year]
        if selected.empty:
            available = ", ".join(
                str(int(value)) for value in sorted(years.dropna().unique())
            )
            raise ValueError(
                f"Year {year} is not present in {path}. Available years: "
                f"{available or '(none)'}"
            )
        for _, row in selected.iterrows():
            href = _asset_href(row[href_field], href_field)
            tile = (
                str(row[tile_field])
                if tile_field in selected.columns and pd.notna(row[tile_field])
                else source_stem(href)
            )
            if not fnmatch(tile, tile_pattern):
                continue
            if tile in found:
                raise ValueError(f"Catalog has more than one {year} item for {tile}")
            footprint = row[geometry_field] if geometry_field else None
            found[tile] = (href, _asset_grid(row[href_field]), footprint)

    def build(tile: str, first: tuple, second: tuple) -> TilePair:
        (href1, grid1, footprint), (href2, grid2, _) = first, second
        mismatch = None
        if grid1 is not None and grid2 is not None and grid1 != grid2:
            mismatch = f"catalog grids differ: {grid1} and {grid2}"
        return TilePair(tile, href1, href2, footprint, mismatch)

    return _pair(items[0], items[1], build)


def catalog_years(
    catalog_path: str | Path, year_field: str = DEFAULT_CATALOG_YEAR_FIELD
) -> list[int]:
    """The distinct years in a catalog, sorted."""
    path = Path(catalog_path)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog GeoParquet not found: {path}")
    if year_field not in pq.ParquetFile(path).schema_arrow.names:
        raise ValueError(f"Catalog {path} has no {year_field!r} field")
    years = pd.to_numeric(
        pd.read_parquet(path, columns=[year_field])[year_field], errors="coerce"
    )
    return sorted(int(year) for year in years.dropna().unique())


def consecutive_year_pairs(
    years: Sequence[int], first: int | None = None, last: int | None = None
) -> list[tuple[int, int]]:
    """Pair each year with the next, from ``first`` to ``last`` inclusive.

    ``first`` and ``last`` default to the first and last of ``years`` and
    must be among them.
    """
    available = sorted(set(years))
    listed = ", ".join(str(year) for year in available) or "(none)"
    for bound in (first, last):
        if bound is not None and bound not in available:
            raise ValueError(f"Year {bound} is not in the catalog. Available years: {listed}")
    low = available[0] if first is None and available else first
    high = available[-1] if last is None and available else last
    chosen = [year for year in available if low <= year <= high] if available else []
    if len(chosen) < 2:
        raise ValueError(f"Need at least two years for --each-year. Available years: {listed}")
    return list(zip(chosen, chosen[1:]))


def year_pair_folder(output_folder: str | Path, year1: int, year2: int) -> Path:
    """``<output_folder>/change-<year1>-<year2>``."""
    return Path(output_folder) / f"change-{year1}-{year2}"


def _pair(first: Mapping, second: Mapping, build: Callable) -> TilePairs:
    shared = sorted(first.keys() & second.keys())
    return TilePairs(
        pairs=[build(tile, first[tile], second[tile]) for tile in shared],
        only_year1=sorted(first.keys() - second.keys()),
        only_year2=sorted(second.keys() - first.keys()),
    )


def _primary_geometry_column(metadata: Mapping[bytes, bytes] | None) -> str | None:
    if not metadata or b"geo" not in metadata:
        return None
    return json.loads(metadata[b"geo"]).get("primary_column")


def _asset_href(value, field: str) -> str:
    if isinstance(value, Mapping):
        data = value.get("data")
        href = data.get("href") if isinstance(data, Mapping) else None
    else:
        href = value
    if not isinstance(href, str) or not href:
        raise ValueError(f"Catalog field {field!r} must hold data.href or a URL")
    return href


def _asset_grid(value) -> tuple | None:
    """``(proj:code, shape, transform)`` from a STAC data asset, if present."""
    if not isinstance(value, Mapping) or not isinstance(value.get("data"), Mapping):
        return None
    data = value["data"]
    try:
        return (
            str(data["proj:code"]),
            tuple(int(item) for item in data["proj:shape"]),
            tuple(float(item) for item in data["proj:transform"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def load_area_of_interest(
    bbox: Sequence[float] | None = None,
    aoi_path: str | Path | None = None,
    aoi_layer: str | None = None,
) -> BaseGeometry:
    """Return the area of interest in WGS84 from a bbox or a vector file."""
    if bbox is not None:
        minx, miny, maxx, maxy = bbox
        if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
            raise ValueError(
                "--bbox must be MINX MINY MAXX MAXY in WGS84 degrees, with "
                f"min below max: {' '.join(f'{value:g}' for value in bbox)}"
            )
        return box(minx, miny, maxx, maxy)
    if aoi_path is None:
        raise ValueError("Give a bbox or an area-of-interest file")
    path = Path(aoi_path)
    if not path.is_file():
        raise FileNotFoundError(f"Area-of-interest file not found: {path}")
    frame = gpd.read_file(path, layer=aoi_layer)
    if frame.empty:
        raise ValueError(f"Area-of-interest file has no features: {path}")
    if frame.crs is None:
        raise ValueError(f"Area-of-interest file has no coordinate system: {path}")
    area = frame.to_crs(WGS84).union_all()
    if area.is_empty:
        raise ValueError(f"Area-of-interest file has no geometry: {path}")
    return area


def raster_footprint(source: str | Path) -> BaseGeometry:
    """A raster's bounds as a WGS84 polygon, read from its header only."""
    with rasterio.Env(**rasterio_options()), rasterio.open(source) as dataset:
        if dataset.crs is None:
            raise ValueError(f"Raster has no coordinate system: {source}")
        left, bottom, right, top = dataset.bounds
        bounds = (min(left, right), min(bottom, top), max(left, right), max(bottom, top))
        return box(*transform_bounds(dataset.crs, WGS84, *bounds, densify_pts=21))


def select_intersecting(
    pairs: Sequence[TilePair],
    area: BaseGeometry,
    footprint: Callable[[str | Path], BaseGeometry] = raster_footprint,
) -> list[TilePair]:
    """Keep the pairs whose footprint intersects ``area``.

    Pairs without a footprint (folder mode) get one from their year 1 source.
    """
    selected = []
    for pair in pairs:
        if pair.footprint is None:
            pair = replace(pair, footprint=footprint(pair.year1_source))
        if pair.footprint.intersects(area):
            selected.append(pair)
    return selected


def write_combined_csv(
    path: str | Path,
    tile_csvs: Sequence[tuple[str, Path]],
) -> list[dict[str, str]]:
    """Concatenate tile transition CSVs with a leading ``tile`` column."""
    output = Path(path)
    rows: list[dict[str, str]] = []
    for tile, tile_csv in tile_csvs:
        with tile_csv.open(newline="", encoding="utf-8") as file:
            rows.extend({"tile": tile, **row} for row in csv.DictReader(file))

    with NamedTemporaryFile(
        "w",
        newline="",
        encoding="utf-8",
        dir=output.parent,
        prefix=f"{output.stem}-",
        suffix=".csv",
        delete=False,
    ) as file:
        writer = csv.DictWriter(file, fieldnames=("tile", *TRANSITIONS_CSV_FIELDS))
        writer.writeheader()
        writer.writerows(rows)
    os.replace(file.name, output)
    return rows


def log_totals(rows: Sequence[dict[str, str]]) -> None:
    """Log cells and hectares per transition code summed across tiles."""
    totals: dict[tuple[str, str, str, str], list[float]] = defaultdict(
        lambda: [0, 0.0]
    )
    for row in rows:
        key = (row["direction"], row["code"], row["from_layer"], row["to_layer"])
        totals[key][0] += int(row["cells"])
        totals[key][1] += float(row["hectares"])
    logger.info("Totals across tiles:")
    for (direction, code, from_layer, to_layer), (cells, hectares) in sorted(
        totals.items(), key=lambda item: (item[0][0], -item[1][0])
    ):
        logger.info(
            "  %-6s %2s %s -> %s: %s cells, %.2f ha",
            direction,
            code,
            from_layer,
            to_layer,
            int(cells),
            hectares,
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    source = parser.add_argument_group(
        "tile source", "Give --catalog-path, or both --year1-folder and --year2-folder."
    )
    source.add_argument(
        "--catalog-path",
        type=Path,
        help="STAC catalog GeoParquet listing the rasters, such as items.parquet.",
    )
    source.add_argument("--year1-folder", type=Path, help="Folder of VRTs for year 1.")
    source.add_argument("--year2-folder", type=Path, help="Folder of VRTs for year 2.")
    source.add_argument(
        "--catalog-year-field",
        default=DEFAULT_CATALOG_YEAR_FIELD,
        help=f"Catalog year field (default: {DEFAULT_CATALOG_YEAR_FIELD}).",
    )
    source.add_argument(
        "--catalog-href-field",
        default=DEFAULT_CATALOG_HREF_FIELD,
        help=f"Catalog TIFF URL field (default: {DEFAULT_CATALOG_HREF_FIELD}).",
    )
    source.add_argument(
        "--catalog-tile-field",
        default=DEFAULT_CATALOG_TILE_FIELD,
        help=(
            "Catalog tile ID field used to pair years; without it, the TIFF "
            f"file name is used (default: {DEFAULT_CATALOG_TILE_FIELD})."
        ),
    )
    source.add_argument(
        "--allowed-host",
        dest="allowed_hosts",
        action="append",
        help=(
            "Host that catalog URLs may use, over HTTPS only; repeat for more "
            f"than one (default: {', '.join(DEFAULT_ALLOWED_HOSTS)})."
        ),
    )
    parser.add_argument(
        "--year1",
        type=int,
        help="Earlier year. With --each-year: first year of the range (default: the catalog's first).",
    )
    parser.add_argument(
        "--year2",
        type=int,
        help="Later year. With --each-year: last year of the range (default: the catalog's last).",
    )
    parser.add_argument(
        "--each-year",
        action="store_true",
        help=(
            "With --catalog-path: run every consecutive pair of catalog years "
            "(2017-2018, 2018-2019, ...) between --year1 and --year2, each into "
            "a change-<year1>-<year2> subfolder of --output-folder."
        ),
    )
    parser.add_argument(
        "--output-folder",
        type=Path,
        required=True,
        help="Folder for the change outputs and log.",
    )

    selection = parser.add_argument_group("tile selection")
    area = selection.add_mutually_exclusive_group()
    area.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("MINX", "MINY", "MAXX", "MAXY"),
        help="Only tiles intersecting this WGS84 longitude/latitude box.",
    )
    area.add_argument(
        "--aoi-path",
        type=Path,
        help="Only tiles intersecting the features in this vector file.",
    )
    selection.add_argument(
        "--aoi-layer",
        help="Layer to read from --aoi-path, such as a GeoPackage layer.",
    )
    selection.add_argument(
        "--pattern",
        default=DEFAULT_PATTERN,
        help=(
            "Only tiles whose name matches this pattern, such as raster_59G_* "
            f"(default: {DEFAULT_PATTERN})."
        ),
    )

    parser.add_argument(
        "--layer",
        default=DEFAULT_LAYER,
        help=f"Layer name from the layers YAML (default: {DEFAULT_LAYER}).",
    )
    parser.add_argument(
        "--layers-path",
        type=Path,
        default=DEFAULT_LAYERS_PATH,
        help=f"Layers YAML (default: {DEFAULT_LAYERS_PATH}).",
    )
    parser.add_argument(
        "--classes-path",
        type=Path,
        default=DEFAULT_CLASSES_PATH,
        help=f"Class names YAML for the CSVs (default: {DEFAULT_CLASSES_PATH}).",
    )
    parser.add_argument(
        "--bands",
        type=int,
        nargs="+",
        default=list(DEFAULT_BANDS),
        help="One-based bands to classify (default: 1 2 4 5 6 7).",
    )
    parser.add_argument(
        "--minimum-confidence",
        type=float,
        default=DEFAULT_MINIMUM_CONFIDENCE,
        help="Minimum winning score (default: 130).",
    )
    parser.add_argument(
        "--keep-intermediate",
        action="store_true",
        help="Also write each year's class and layer-mask TIFFs.",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help=(
            "After the tiles, merge them with merge-change-polygons into "
            "forest_change_<layer>_<year1>_<year2>.gpkg in the output folder "
            "(each pair's subfolder with --each-year)."
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Rebuild tiles whose outputs already exist, and with --merge the "
            "GeoPackage; they are skipped by default."
        ),
    )
    return parser


def _load_pairs(arguments: argparse.Namespace, year1: int, year2: int) -> TilePairs:
    folders = (arguments.year1_folder, arguments.year2_folder)
    if arguments.catalog_path is not None:
        if any(folders):
            raise ValueError("Give --catalog-path or the year folders, not both")
        tiles = pairs_from_catalog(
            arguments.catalog_path,
            year1,
            year2,
            pattern=arguments.pattern,
            year_field=arguments.catalog_year_field,
            href_field=arguments.catalog_href_field,
            tile_field=arguments.catalog_tile_field,
        )
        validate_references(
            [source for pair in tiles.pairs for source in (pair.year1_source, pair.year2_source)],
            arguments.allowed_hosts or DEFAULT_ALLOWED_HOSTS,
        )
        return tiles
    if not all(folders):
        raise ValueError(
            "Give --catalog-path, or both --year1-folder and --year2-folder"
        )
    return pairs_from_folders(*folders, arguments.pattern)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.each_year:
        return _run_each_year(parser, arguments)
    if arguments.year1 is None or arguments.year2 is None:
        parser.error("--year1 and --year2 are required unless --each-year is given")
    run = _run_pair(
        parser, arguments, arguments.year1, arguments.year2, arguments.output_folder
    )
    return 1 if run.failed or run.merge_failed else 0


def _run_each_year(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> int:
    """Run every consecutive catalog year pair into its own subfolder."""
    if arguments.catalog_path is None or arguments.year1_folder or arguments.year2_folder:
        parser.error("--each-year needs --catalog-path, without the year folders")
    try:
        year_pairs = consecutive_year_pairs(
            catalog_years(arguments.catalog_path, arguments.catalog_year_field),
            arguments.year1,
            arguments.year2,
        )
    except (FileNotFoundError, ValueError) as error:
        parser.error(str(error))

    first, last = year_pairs[0][0], year_pairs[-1][1]
    summary_log = (
        arguments.output_folder / f"identify_areas_of_change_each_year_{first}_{last}.log"
    )
    start_counter = perf_counter()
    configure_logging(logger, summary_log, stdout=True)
    logger.info("Start time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
    logger.info(
        "Each year %s to %s: %s pairs (%s)",
        first,
        last,
        len(year_pairs),
        ", ".join(f"{y1}-{y2}" for y1, y2 in year_pairs),
    )
    close_logging(logger)

    runs = [
        _run_pair(
            parser, arguments, year1, year2, year_pair_folder(arguments.output_folder, year1, year2)
        )
        for year1, year2 in year_pairs
    ]

    configure_logging(logger, summary_log, stdout=True)
    try:
        logger.info("Layer: %s", arguments.layer)
        logger.info("Year pairs (tile sums, before merging):")
        for run in runs:
            logger.info(
                "  %s-%s: gained %.2f ha, lost %.2f ha, net %+.2f ha; tiles %s "
                "(processed %s, skipped %s, failed %s) -> %s",
                run.year1,
                run.year2,
                run.gained_ha,
                run.lost_ha,
                run.gained_ha - run.lost_ha,
                run.tiles,
                run.processed,
                run.skipped,
                run.failed,
                run.output_folder,
            )
            if run.merged_gained_ha is not None:
                logger.info(
                    "    merged: gained %.2f ha, lost %.2f ha, net %+.2f ha -> %s",
                    run.merged_gained_ha,
                    run.merged_lost_ha,
                    run.merged_gained_ha - run.merged_lost_ha,
                    run.geopackage,
                )
            elif run.merge_failed:
                logger.info("    merge failed: see the pair's log")
        failed = sum(run.failed for run in runs)
        merge_failures = sum(run.merge_failed for run in runs)
        logger.info("Failed tiles across all pairs: %s", failed)
        if arguments.merge:
            logger.info("Failed merges: %s", merge_failures)
        failed += merge_failures
        logger.info("End time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", timedelta(seconds=perf_counter() - start_counter))
    finally:
        close_logging(logger)
    return 1 if failed else 0


def _run_pair(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
    year1: int,
    year2: int,
    output_folder: Path,
) -> PairRun:
    """Process every tile pair for one pair of years."""
    layer_name = arguments.layer
    log_path = configure_logging(
        logger,
        output_folder / f"identify_areas_of_change_{year1}_{year2}.log",
        stdout=True,
    )
    start_counter = perf_counter()
    logger.info("Start time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        try:
            if year1 == year2:
                raise ValueError("--year1 and --year2 must differ")
            if arguments.aoi_layer and arguments.aoi_path is None:
                raise ValueError("--aoi-layer needs --aoi-path")
            layer_configs = load_layer_configs(arguments.layers_path)
            layer_code(layer_configs, layer_name)
            layer_code_lookup(layer_configs)
            class_names = load_class_names(arguments.classes_path)
            tiles = _load_pairs(arguments, year1, year2)
            pairs = tiles.pairs
            found_count = len(pairs)
            area = None
            if arguments.bbox is not None or arguments.aoi_path is not None:
                area = load_area_of_interest(
                    arguments.bbox, arguments.aoi_path, arguments.aoi_layer
                )
                pairs = select_intersecting(pairs, area)
            if not pairs:
                raise ValueError(
                    "No tile pairs to process: none are in both years"
                    + (" and intersect the area of interest" if area is not None else "")
                    + (
                        f" and match {arguments.pattern!r}"
                        if arguments.pattern != DEFAULT_PATTERN
                        else ""
                    )
                )
        except (FileNotFoundError, ValueError) as error:
            logger.error("%s", error)
            parser.error(str(error))

        logger.info("Log file: %s", log_path)
        if arguments.catalog_path is not None:
            logger.info("Catalog: %s", arguments.catalog_path)
        else:
            logger.info("Year 1 folder: %s", arguments.year1_folder)
            logger.info("Year 2 folder: %s", arguments.year2_folder)
        logger.info("Years: %s -> %s", year1, year2)
        logger.info("Layer: %s", layer_name)
        if area is not None:
            logger.info(
                "Area of interest: %s (WGS84 bounds %s)",
                f"bbox {' '.join(f'{v:g}' for v in arguments.bbox)}"
                if arguments.bbox is not None
                else arguments.aoi_path,
                ", ".join(f"{value:.4f}" for value in area.bounds),
            )
            logger.info("Tile pairs intersecting it: %s of %s", len(pairs), found_count)
        else:
            logger.info("Tile pairs: %s", len(pairs))
        for tile in tiles.only_year1:
            logger.warning("No %s source for %s; skipped", year2, tile)
        for tile in tiles.only_year2:
            logger.warning("No %s source for %s; skipped", year1, tile)

        tile_csvs: list[tuple[str, Path]] = []
        processed = skipped = failed = 0
        for index, pair in enumerate(pairs, start=1):
            prefix = f"[{index}/{len(pairs)}] {pair.tile}"
            paths = tile_output_paths(output_folder, pair.tile, layer_name, year1, year2)
            done = all(
                path.is_file()
                for path in (paths.change, paths.transition, paths.transitions_csv)
            )
            if done and not arguments.overwrite:
                logger.info("%s: outputs exist; skipped", prefix)
                tile_csvs.append((pair.tile, paths.transitions_csv))
                skipped += 1
                continue
            if pair.grid_mismatch:
                logger.error("%s: failed: %s", prefix, pair.grid_mismatch)
                failed += 1
                continue
            try:
                result = identify_areas_of_change(
                    pair.year1_source,
                    pair.year2_source,
                    year1,
                    year2,
                    output_folder,
                    layer_configs=layer_configs,
                    layer_name=layer_name,
                    class_names=class_names,
                    bands=arguments.bands,
                    minimum_confidence=arguments.minimum_confidence,
                    keep_intermediate=arguments.keep_intermediate,
                    tile=pair.tile,
                )
            except Exception as error:  # keep going: one bad tile is not the run
                logger.error("%s: failed: %s", prefix, error)
                failed += 1
                continue
            summary = result.summary
            logger.info(
                "%s: gained %s, lost %s, unchanged %s, nodata %s cells",
                prefix,
                summary.gained,
                summary.lost,
                summary.unchanged,
                summary.nodata,
            )
            tile_csvs.append((pair.tile, result.transitions_csv_path))
            processed += 1

        combined_path = (
            output_folder / f"all_tiles_{layer_name}_transitions_{year1}_{year2}.csv"
        )
        rows = write_combined_csv(combined_path, tile_csvs)
        logger.info("Combined CSV: %s", combined_path)
        log_totals(rows)
        logger.info(
            "Tiles processed: %s, skipped: %s, failed: %s",
            processed,
            skipped,
            failed,
        )
        hectares = {"gained": 0.0, "lost": 0.0}
        for row in rows:
            hectares[row["direction"]] = hectares.get(row["direction"], 0.0) + float(
                row["hectares"]
            )
        run = PairRun(
            year1=year1,
            year2=year2,
            output_folder=output_folder,
            tiles=len(pairs),
            processed=processed,
            skipped=skipped,
            failed=failed,
            gained_ha=hectares["gained"],
            lost_ha=hectares["lost"],
        )
        if arguments.merge:
            run = _merge_pair(run, arguments, class_names, has_tiles=bool(tile_csvs))
        return run
    finally:
        logger.info("End time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", timedelta(seconds=perf_counter() - start_counter))
        close_logging(logger)


def _sum_merged(rows) -> dict[str, float]:
    merged = {"gained": 0.0, "lost": 0.0}
    for row in rows:
        direction = str(row["direction"])
        merged[direction] = merged.get(direction, 0.0) + float(row["merged_ha"])
    return merged


def _merged_hectares(summary_csv: Path) -> dict[str, float] | None:
    """Merged gained and lost hectares from a merge summary CSV, if readable."""
    try:
        with summary_csv.open(newline="", encoding="utf-8") as file:
            return _sum_merged(csv.DictReader(file))
    except (OSError, KeyError, ValueError):
        return None


def _merge_pair(
    run: PairRun,
    arguments: argparse.Namespace,
    class_names: Mapping[str, str],
    *,
    has_tiles: bool,
) -> PairRun:
    """Merge one pair's tiles into its GeoPackage, logging to the pair's log."""
    output = default_output_path(run.output_folder, arguments.layer, run.year1, run.year2)
    if not has_tiles:
        logger.warning("Merge: no finished tiles to merge")
        return run
    if output.exists() and not run.processed and not arguments.overwrite:
        logger.info("Merge: %s exists and no tile changed; kept", output)
        merged = _merged_hectares(output.with_name(f"{output.stem}_summary.csv"))
        return replace(
            run,
            geopackage=output,
            merged_gained_ha=merged["gained"] if merged else None,
            merged_lost_ha=merged["lost"] if merged else None,
        )
    if run.failed:
        logger.warning("Merge: %s tile(s) failed and are not in the GeoPackage", run.failed)
    logger.info("Merge: merging tiles into %s", output)
    merge_start = perf_counter()
    # Send the merge module's messages to this pair's log as well.
    merge_logger.setLevel(logging.INFO)
    merge_logger.propagate = False
    for handler in logger.handlers:
        merge_logger.addHandler(handler)
    try:
        result = merge_change_polygons(
            run.output_folder,
            run.year1,
            run.year2,
            layer_name=arguments.layer,
            output_path=output,
            class_names=class_names,
            overwrite=True,
        )
    except Exception as error:  # the tiles are still there; report and go on
        logger.error("Merge: failed: %s", error)
        return replace(run, merge_failed=True)
    finally:
        for handler in logger.handlers:
            merge_logger.removeHandler(handler)
    merged = _sum_merged(result.summary)
    logger.info(
        "Merge: %s (%s: %s features, %s: %s features); merged gained %.2f ha, "
        "lost %.2f ha; overlapping tiles disagree on %.2f ha; took %s",
        result.output_path,
        result.layers.change,
        result.change_features,
        result.layers.transition,
        result.transition_features,
        merged["gained"],
        merged["lost"],
        result.disagreement_ha,
        timedelta(seconds=round(perf_counter() - merge_start)),
    )
    logger.info("Merge summary CSV: %s", result.summary_csv_path)
    return replace(
        run,
        geopackage=result.output_path,
        merged_gained_ha=merged["gained"],
        merged_lost_ha=merged["lost"],
    )


if __name__ == "__main__":
    sys.exit(main())
