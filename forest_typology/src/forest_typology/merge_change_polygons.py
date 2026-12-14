"""Merge tile change rasters into national change and transition polygons.

Reads the ``identify-areas-of-change`` outputs for one layer and pair of
years from a folder and writes one GeoPackage, in NZTM2000 (EPSG:2193),
named ``forest_change_<layer>_<year1>_<year2>.gpkg``, with:

* ``forest_change_<layer>``: gained (``value`` 1) and lost (``value`` -1)
  areas.
* ``forest_transition_<layer>``: the same areas split by what they changed
  from or to (``value`` is the transition code, such as 35 for plantation
  forest that became other land), with layer and class names.
* ``forest_transition_summary_<layer>``: a table with one row per transition
  code, comparing the hectares summed from the tile CSVs with the hectares of
  the merged polygons.

``<layer>`` is the forest typology layer, such as ``plantation_forest``.

``area_ha`` is true (ellipsoidal) area. Map projections stretch area: NZTM2000
by -0.08% to +0.56% across New Zealand, and each tile's UTM grid by up to
about 0.1%. Each polygon's NZTM area is divided by NZTM's areal scale factor
at its centroid, and each tile's CSV hectares by its UTM grid's factor at the
tile centre, so the summary's difference shows only the effect of merging.

Each tile is polygonized in its own UTM grid, so polygon edges follow the
cells exactly, keeping only changed cells; then every tile is reprojected to
NZTM2000 and polygons with the same value that touch or overlap are merged.
That joins patches across tile edges and counts the overlap between
neighbouring tiles once where the tiles agree. Where overlapping tiles
disagree, both polygons are kept; the area where gained and lost overlap is
logged. Every patch is kept, however small.

The summary is also written beside the GeoPackage as a CSV.

Example::

    uv run merge-change-polygons ^
      --input-folder C:\\Data\\forests\\change-2017-2025\\change-all ^
      --year1 2017 --year2 2025
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import rasterio
import shapely
from pyproj import CRS, Proj, Transformer
from rasterio.features import shapes
from shapely.geometry import shape

from src.common.logging_utils import close_logging, configure_logging
from src.forest_typology.add_forest_class_name import (
    DEFAULT_CLASSES_PATH,
    load_class_names,
)
from src.forest_typology.identify_areas_of_change import (
    CHANGE_NODATA,
    DEFAULT_LAYER,
    NO_TRANSITION,
    TRANSITION_NODATA,
)
from src.raster.classify_vrt_bands import rasterio_options
from src.vector.crs import simplify_polygons_metric
from src.vector.geopackage_processing import write_layer
from src.vector.merge_polygons import merge_polygons


logger = logging.getLogger(__name__)

NZTM = "EPSG:2193"
CHANGE_LAYER = "forest_change"
TRANSITION_LAYER = "forest_transition"
SUMMARY_LAYER = "forest_transition_summary"
DIRECTIONS = {1: "gained", -1: "lost"}
SUMMARY_FIELDS = (
    "code",
    "direction",
    "from_layer",
    "from_class_name",
    "to_layer",
    "to_class_name",
    "tiles",
    "tile_sum_cells",
    "tile_sum_ha",
    "tile_sum_true_ha",
    "merged_ha",
    "difference_ha",
)


@dataclass(frozen=True)
class OutputLayers:
    """GeoPackage layer names for one forest typology layer."""

    change: str
    transition: str
    summary: str


def output_layers(layer_name: str) -> OutputLayers:
    """Layer names with the forest typology layer appended."""
    return OutputLayers(
        change=f"{CHANGE_LAYER}_{layer_name}",
        transition=f"{TRANSITION_LAYER}_{layer_name}",
        summary=f"{SUMMARY_LAYER}_{layer_name}",
    )


def default_output_path(
    folder: str | Path, layer_name: str, year1: int, year2: int
) -> Path:
    """``<folder>/forest_change_<layer>_<year1>_<year2>.gpkg``."""
    return Path(folder) / f"{CHANGE_LAYER}_{layer_name}_{year1}_{year2}.gpkg"


@dataclass(frozen=True)
class TileRasters:
    """The change outputs found for one tile."""

    tile: str
    change: Path
    transition: Path
    transitions_csv: Path | None


@dataclass(frozen=True)
class MergeResult:
    """What was written, with feature counts and the summary rows."""

    output_path: Path
    summary_csv_path: Path
    layers: OutputLayers
    tile_count: int
    change_features: int
    transition_features: int
    disagreement_ha: float
    summary: tuple[dict[str, object], ...]


def find_tile_rasters(
    input_folder: str | Path,
    layer_name: str,
    year1: int,
    year2: int,
) -> list[TileRasters]:
    """Find every tile with both a change and a transition raster, by name."""
    folder = Path(input_folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"Input folder not found: {folder}")
    suffix = f"_{layer_name}_change_{year1}_{year2}.tif"
    tiles = []
    for change in sorted(folder.glob(f"*{suffix}")):
        tile = change.name[: -len(suffix)]
        stem = f"{tile}_{layer_name}"
        transition = folder / f"{stem}_transition_{year1}_{year2}.tif"
        if not transition.is_file():
            logger.warning("No transition raster for %s; skipped", tile)
            continue
        transitions_csv = folder / f"{stem}_transitions_{year1}_{year2}.csv"
        tiles.append(
            TileRasters(
                tile,
                change,
                transition,
                transitions_csv if transitions_csv.is_file() else None,
            )
        )
    if not tiles:
        found = found_layer_years(folder)
        hint = (
            "; this folder has "
            + ", ".join(f"--layer {name} --year1 {y1} --year2 {y2}" for name, y1, y2 in found)
            if found
            else ""
        )
        raise ValueError(
            f"No {layer_name} change rasters for {year1}-{year2} in {folder} "
            f"(expected names ending {suffix}){hint}"
        )
    return tiles


def found_layer_years(folder: str | Path) -> list[tuple[str, int, int]]:
    """The (layer, year1, year2) runs whose transition rasters are in ``folder``.

    The layer is the one of the raster's ``layer_code_N`` tags that its file
    name ends with, before ``_transition_<year1>_<year2>``.
    """
    found: set[tuple[str, int, int]] = set()
    for path in sorted(Path(folder).glob("*_transition_*_*.tif")):
        match = re.search(r"_transition_(\d{4})_(\d{4})$", path.stem)
        if not match:
            continue
        years = (int(match.group(1)), int(match.group(2)))
        head = path.stem[: match.start()]
        if any(
            (y1, y2) == years and head.endswith(f"_{name}") for name, y1, y2 in found
        ):
            continue  # same run as a tile already read
        try:
            names = read_layer_codes(path).values()
        except Exception:  # not one of ours, or unreadable: no hint from it
            continue
        for name in sorted(names, key=len, reverse=True):
            if head.endswith(f"_{name}"):
                found.add((name, *years))
                break
    return sorted(found)


def read_layer_codes(transition_path: str | Path) -> dict[int, str]:
    """Layer code to layer name, from a transition raster's metadata."""
    with rasterio.open(transition_path) as dataset:
        tags = dataset.tags()
    codes = {
        int(match.group(1)): name
        for key, name in tags.items()
        if (match := re.fullmatch(r"layer_code_(\d+)", key))
    }
    if not codes:
        raise ValueError(f"No layer_code_N tags in {transition_path}")
    return codes


def polygonize_changed(
    raster_path: str | Path,
    skip_values: Sequence[int],
) -> gpd.GeoDataFrame:
    """Polygons of every cell whose value is not in ``skip_values``.

    Polygons are built in the raster's own grid and CRS, with a ``value``
    column. Cells are joined when they share an edge.
    """
    with rasterio.Env(**rasterio_options()), rasterio.open(raster_path) as dataset:
        values = dataset.read(1).astype(np.int16)
        transform = dataset.transform
        crs = dataset.crs
    mask = ~np.isin(values, skip_values)
    records = [
        (int(value), shape(geometry))
        for geometry, value in shapes(values, mask=mask, transform=transform)
    ]
    return gpd.GeoDataFrame(
        {"value": [value for value, _ in records]},
        geometry=[geometry for _, geometry in records],
        crs=crs.to_wkt() if crs else None,
    )


def true_area_ha(frame: gpd.GeoDataFrame) -> np.ndarray:
    """Ellipsoidal area in hectares of NZTM polygons.

    Each polygon's NZTM area is divided by NZTM's areal scale factor at its
    centroid; the factor barely changes across one polygon.
    """
    if not len(frame):
        return np.zeros(0)
    centroids = frame.geometry.centroid
    lon, lat = Transformer.from_crs(NZTM, "EPSG:4326", always_xy=True).transform(
        centroids.x.to_numpy(), centroids.y.to_numpy()
    )
    scale = Proj(NZTM).get_factors(lon, lat).areal_scale
    return frame.area.to_numpy() / np.asarray(scale) / 10_000


def tile_areal_scale(raster_path: str | Path) -> float:
    """Areal scale factor of a tile's own grid at the tile centre."""
    with rasterio.Env(**rasterio_options()), rasterio.open(raster_path) as dataset:
        crs = CRS.from_wkt(dataset.crs.to_wkt())
        left, bottom, right, top = dataset.bounds
    x, y = (left + right) / 2, (bottom + top) / 2
    lon, lat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(x, y)
    return float(Proj(crs).get_factors(lon, lat).areal_scale)


def gained_lost_overlap_ha(change: gpd.GeoDataFrame) -> float:
    """Hectares where a gained polygon overlaps a lost one."""
    gained = change[change["value"] == 1].geometry.values
    lost = change[change["value"] == -1].geometry.values
    if not len(gained) or not len(lost):
        return 0.0
    lost_index, gained_index = shapely.STRtree(gained).query(
        lost, predicate="intersects"
    )
    if not len(lost_index):
        return 0.0
    overlaps = shapely.intersection(lost[lost_index], gained[gained_index])
    return float(shapely.area(overlaps).sum() / 10_000)


def merge_change_polygons(
    input_folder: str | Path,
    year1: int,
    year2: int,
    *,
    layer_name: str = DEFAULT_LAYER,
    output_path: str | Path | None = None,
    class_names: Mapping[str, str] | None = None,
    simplify_tolerance: float = 0.0,
    overwrite: bool = False,
) -> MergeResult:
    """Polygonize, reproject and merge every tile, then write the GeoPackage."""
    folder = Path(input_folder)
    output = (
        Path(output_path)
        if output_path is not None
        else default_output_path(folder, layer_name, year1, year2)
    )
    layers = output_layers(layer_name)
    if output.suffix.lower() != ".gpkg":
        raise ValueError(f"Output must be a .gpkg file: {output}")
    if output.exists() and not overwrite:
        raise FileExistsError(f"Output already exists: {output}; pass --overwrite")
    if simplify_tolerance < 0:
        raise ValueError("Simplify tolerance must not be negative")
    names = class_names or {}

    tiles = find_tile_rasters(folder, layer_name, year1, year2)
    layer_codes = read_layer_codes(tiles[0].transition)
    target_codes = [code for code, name in layer_codes.items() if name == layer_name]
    if not target_codes:
        raise ValueError(f"Layer {layer_name!r} is not in the transition raster tags")
    target = target_codes[0]

    change_parts: list[gpd.GeoDataFrame] = []
    transition_parts: list[gpd.GeoDataFrame] = []
    tile_scales: dict[str, float] = {}
    for index, tile in enumerate(tiles, start=1):
        tile_scales[tile.tile] = tile_areal_scale(tile.change)
        if read_layer_codes(tile.transition) != layer_codes:
            raise ValueError(
                f"{tile.transition} uses different layer codes from "
                f"{tiles[0].transition}; were the tiles run with different "
                "layers files?"
            )
        change = polygonize_changed(tile.change, (0, CHANGE_NODATA))
        transition = polygonize_changed(
            tile.transition, (NO_TRANSITION, TRANSITION_NODATA)
        )
        for frame, parts in ((change, change_parts), (transition, transition_parts)):
            if len(frame):
                parts.append(frame.to_crs(NZTM))
        logger.info(
            "[%s/%s] %s: %s change, %s transition polygons",
            index,
            len(tiles),
            tile.tile,
            len(change),
            len(transition),
        )

    def merged(parts: list[gpd.GeoDataFrame], label: str) -> gpd.GeoDataFrame:
        if not parts:
            return gpd.GeoDataFrame({"value": []}, geometry=[], crs=NZTM)
        combined = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=NZTM)
        result = merge_polygons(combined, "value")
        logger.info("%s: %s tile polygons -> %s merged", label, len(combined), len(result))
        if simplify_tolerance:
            result = simplify_polygons_metric(result, simplify_tolerance)
        return result

    change = merged(change_parts, layers.change)
    transition = merged(transition_parts, layers.transition)
    disagreement_ha = gained_lost_overlap_ha(change)

    change["value"] = change["value"].astype("int16")
    change.insert(1, "direction", change["value"].map(DIRECTIONS))
    change["area_ha"] = true_area_ha(change).round(4)

    transition["value"] = transition["value"].astype("int16")
    codes = transition["value"]
    from_layer = (codes // 10).map(layer_codes)
    to_layer = (codes % 10).map(layer_codes)
    transition = transition.assign(
        direction=np.where(codes % 10 == target, "gained", "lost"),
        from_layer=from_layer,
        from_class_name=from_layer.map(lambda name: names.get(name, name)),
        to_layer=to_layer,
        to_class_name=to_layer.map(lambda name: names.get(name, name)),
        area_ha=true_area_ha(transition).round(4),
    )
    transition = transition[
        ["value", "direction", "from_layer", "from_class_name", "to_layer",
         "to_class_name", "area_ha", transition.geometry.name]
    ]

    summary = summarise(tiles, transition, tile_scales)
    summary_csv = output.with_name(f"{output.stem}_summary.csv")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="merge-change-", dir=output.parent) as scratch:
        temporary = Path(scratch) / output.name
        write_layer(change, temporary, layers.change)
        write_layer(transition, temporary, layers.transition)
        pyogrio.write_dataframe(
            pd.DataFrame(summary, columns=SUMMARY_FIELDS),
            temporary,
            layer=layers.summary,
            driver="GPKG",
        )
        os.replace(temporary, output)
    with summary_csv.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(summary)

    return MergeResult(
        output_path=output,
        summary_csv_path=summary_csv,
        layers=layers,
        tile_count=len(tiles),
        change_features=len(change),
        transition_features=len(transition),
        disagreement_ha=round(disagreement_ha, 2),
        summary=tuple(summary),
    )


def summarise(
    tiles: Sequence[TileRasters],
    transition: gpd.GeoDataFrame,
    tile_scales: Mapping[str, float] | None = None,
) -> list[dict[str, object]]:
    """One row per transition code: tile CSV totals beside merged areas.

    ``tile_sum_ha`` is the CSVs' grid area; ``tile_sum_true_ha`` divides each
    tile's hectares by its grid's areal scale factor (``tile_scales``).
    """
    scales = tile_scales or {}
    rows: dict[int, dict[str, object]] = {}
    tile_counts: dict[int, int] = defaultdict(int)
    for tile in tiles:
        if tile.transitions_csv is None:
            logger.warning("No transitions CSV for %s; not in tile totals", tile.tile)
            continue
        with tile.transitions_csv.open(newline="", encoding="utf-8") as file:
            for record in csv.DictReader(file):
                code = int(record["code"])
                row = rows.setdefault(
                    code,
                    {
                        "code": code,
                        "direction": record["direction"],
                        "from_layer": record["from_layer"],
                        "from_class_name": record["from_class_name"],
                        "to_layer": record["to_layer"],
                        "to_class_name": record["to_class_name"],
                        "tile_sum_cells": 0,
                        "tile_sum_ha": 0.0,
                        "tile_sum_true_ha": 0.0,
                    },
                )
                hectares = float(record["hectares"])
                row["tile_sum_cells"] += int(record["cells"])
                row["tile_sum_ha"] += hectares
                row["tile_sum_true_ha"] += hectares / scales.get(tile.tile, 1.0)
                tile_counts[code] += 1

    merged_ha = transition.groupby("value")["area_ha"].sum()
    for code, row_value in transition.drop_duplicates("value").set_index("value").iterrows():
        rows.setdefault(
            int(code),
            {
                "code": int(code),
                "direction": row_value["direction"],
                "from_layer": row_value["from_layer"],
                "from_class_name": row_value["from_class_name"],
                "to_layer": row_value["to_layer"],
                "to_class_name": row_value["to_class_name"],
                "tile_sum_cells": 0,
                "tile_sum_ha": 0.0,
                "tile_sum_true_ha": 0.0,
            },
        )
    summary = []
    for code, row in rows.items():
        merged = float(merged_ha.get(code, 0.0))
        summary.append(
            {
                **row,
                "tiles": tile_counts.get(code, 0),
                "tile_sum_ha": round(float(row["tile_sum_ha"]), 2),
                "tile_sum_true_ha": round(float(row["tile_sum_true_ha"]), 2),
                "merged_ha": round(merged, 2),
                "difference_ha": round(merged - float(row["tile_sum_true_ha"]), 2),
            }
        )
    summary.sort(key=lambda row: (row["direction"], -float(row["tile_sum_ha"])))
    return [{field: row[field] for field in SUMMARY_FIELDS} for row in summary]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--input-folder",
        type=Path,
        required=True,
        help="Folder of identify-areas-of-change outputs.",
    )
    parser.add_argument("--year1", type=int, required=True, help="Earlier year.")
    parser.add_argument("--year2", type=int, required=True, help="Later year.")
    parser.add_argument(
        "--layer",
        default=DEFAULT_LAYER,
        help=f"Layer the change was tracked for (default: {DEFAULT_LAYER}).",
    )
    parser.add_argument(
        "--output-path",
        type=Path,
        help=(
            "Output GeoPackage (default: <input-folder>/"
            "forest_change_<layer>_<year1>_<year2>.gpkg)."
        ),
    )
    parser.add_argument(
        "--classes-path",
        type=Path,
        default=DEFAULT_CLASSES_PATH,
        help=f"Class names YAML (default: {DEFAULT_CLASSES_PATH}).",
    )
    parser.add_argument(
        "--simplify-tolerance",
        type=float,
        default=0.0,
        help=(
            "Coverage-simplify the merged polygons by this many metres; areas "
            "are then of the simplified shapes (default: 0, exact cell edges)."
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing output GeoPackage.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if not arguments.input_folder.is_dir():
        parser.error(f"Input folder not found: {arguments.input_folder}")
    log_path = configure_logging(
        logger,
        arguments.input_folder
        / f"merge_change_polygons_{arguments.layer}_{arguments.year1}_{arguments.year2}.log",
        stdout=True,
    )
    start = perf_counter()
    logger.info("Start time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
    try:
        try:
            result = merge_change_polygons(
                arguments.input_folder,
                arguments.year1,
                arguments.year2,
                layer_name=arguments.layer,
                output_path=arguments.output_path,
                class_names=load_class_names(arguments.classes_path),
                simplify_tolerance=arguments.simplify_tolerance,
                overwrite=arguments.overwrite,
            )
        except (FileNotFoundError, FileExistsError, ValueError) as error:
            logger.error("%s", error)
            parser.error(str(error))

        logger.info("Log file: %s", log_path)
        logger.info("Tiles: %s", result.tile_count)
        logger.info(
            "GeoPackage: %s (%s: %s features, %s: %s features, %s)",
            result.output_path,
            result.layers.change,
            result.change_features,
            result.layers.transition,
            result.transition_features,
            result.layers.summary,
        )
        logger.info("Summary CSV: %s", result.summary_csv_path)
        logger.info(
            "Area where overlapping tiles disagree (gained overlaps lost): %.2f ha",
            result.disagreement_ha,
        )
        logger.info(
            "Transitions, true area (tile CSV sum -> merged polygons, difference):"
        )
        for row in result.summary:
            logger.info(
                "  %-6s %2s %s -> %s: %.2f ha -> %.2f ha (%+.2f)",
                row["direction"],
                row["code"],
                row["from_layer"],
                row["to_layer"],
                row["tile_sum_true_ha"],
                row["merged_ha"],
                row["difference_ha"],
            )
        return 0
    finally:
        logger.info("End time: %s", datetime.now().astimezone().isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", timedelta(seconds=perf_counter() - start))
        close_logging(logger)


if __name__ == "__main__":
    raise SystemExit(main())
