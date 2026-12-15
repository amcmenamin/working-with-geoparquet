"""Rasterize topographic vegetation polygons onto the ForTy tile grids.

Reads the ``vegetation`` layer of the NZ topographic GeoPackage and keeps
three classes, chosen by the ``type`` and ``subtype`` fields:

======================  ======  ==============
Class                   type    subtype
======================  ======  ==============
exotic_coniferous       exotic  coniferous
exotic_non_coniferous   exotic  non-coniferous
native                  native  NULL
======================  ======  ==============

For every forest typology tile in the STAC catalog it writes one single-band
``uint8`` GeoTIFF per class, ``<output>/<class>/<tile>_<class>.tif``, on the
tile's own grid: the same CRS (UTM 59S or 60S), transform, size and 10 m
cells, so a cell lines up exactly with the same cell in the ForTy probability
bands. A cell is 1 when its centre falls inside a polygon of that class (or
any part of it, with ``--all-touched``); every other cell is 0, the nodata
value.

The ForTy grids run south to north (row 0 is the southern edge); the output
keeps that transform unchanged rather than flipping it.

Select tiles with ``--bbox`` (WGS84) or ``--aoi-path``; with neither, every
tile in the catalog is rasterized. A tile whose three rasters all exist is
kept unless ``--overwrite`` is given. A per-tile CSV of hectares (10 m cells in UTM, not
true area) is written beside the rasters. Neighbouring tiles overlap, so the
per-tile figures do not add up to a national total.

Example::

    uv run python utils\\vegetation_to_raster.py ^
      --output-folder C:\\Data\\forests\\vegetation-raster ^
      --bbox 177.8 -38.8 178.4 -38.3
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from time import perf_counter


def _use_bundled_proj_data() -> None:
    """Point PROJ at rasterio's own data before rasterio loads it.

    A PROJ_LIB from another install (PostGIS sets one) holds an older
    proj.db that rasterio's PROJ rejects, so EPSG codes fail to resolve.
    PROJ reads the setting once, so this must run before rasterio is imported.
    """
    import importlib.util

    spec = importlib.util.find_spec("rasterio")
    if spec is None or spec.origin is None:
        return
    bundled = Path(spec.origin).parent / "proj_data"
    if bundled.is_dir():
        os.environ["PROJ_DATA"] = str(bundled)
        os.environ.pop("PROJ_LIB", None)


_use_bundled_proj_data()

import geopandas as gpd  # noqa: E402
import numpy as np
import pandas as pd
import pyogrio
import rasterio
import shapely
from rasterio.crs import CRS
from rasterio.features import rasterize
from rasterio.transform import Affine, array_bounds
from pyproj import CRS as ProjCRS
from pyproj import Transformer
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from src.common.logging_utils import close_logging, configure_logging
from src.forest_typology.run_identify_areas_of_change import load_area_of_interest
from src.raster.classify_vrt_bands import rasterio_options

logger = logging.getLogger("vegetation_to_raster")

DEFAULT_GPKG = Path(r"C:\Data\toposource\topographic-data\topographic-data.gpkg")
DEFAULT_LAYER = "vegetation"
DEFAULT_CATALOG = Path(
    r"C:\Data\forests\catalog\nz_mainland"
    r"\forest-typology-catalogs-source_coop\items.parquet"
)
YEAR_FIELD = "forty:year"
TILE_FIELD = "forty:tile_id"
ASSETS_FIELD = "assets"
WGS84 = "EPSG:4326"
PRESENT = 1
NODATA = 0


@dataclass(frozen=True)
class VegetationClass:
    code: int  # internal; the rasters hold PRESENT or NODATA
    name: str
    type: str
    subtype: str | None


CLASSES: tuple[VegetationClass, ...] = (
    VegetationClass(1, "exotic_coniferous", "exotic", "coniferous"),
    VegetationClass(2, "exotic_non_coniferous", "exotic", "non-coniferous"),
    VegetationClass(3, "native", "native", None),
)


@dataclass(frozen=True)
class TileGrid:
    tile: str
    crs: CRS
    transform: Affine
    height: int
    width: int
    footprint: BaseGeometry  # WGS84

    def bounds(self) -> tuple[float, float, float, float]:
        """``(left, bottom, right, top)`` in the tile CRS, min before max."""
        west, south, east, north = array_bounds(self.height, self.width, self.transform)
        return min(west, east), min(south, north), max(west, east), max(south, north)


def transform_bounds(source, target, left, bottom, right, top) -> tuple[float, ...]:
    """Bounds in ``target``, via pyproj (which carries its own PROJ data)."""
    transformer = Transformer.from_crs(
        ProjCRS.from_user_input(source), ProjCRS.from_user_input(target), always_xy=True
    )
    return transformer.transform_bounds(left, bottom, right, top, densify_pts=21)


def read_tile_grids(
    catalog_path: str | Path,
    year: int | None = None,
    pattern: str = "*",
) -> tuple[int, list[TileGrid]]:
    """One grid per tile from the catalog's ``year`` items (default: latest)."""
    path = Path(catalog_path)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog GeoParquet not found: {path}")
    catalog = gpd.read_parquet(path, columns=[YEAR_FIELD, TILE_FIELD, ASSETS_FIELD, "geometry"])
    if catalog.crs is not None and not catalog.crs.equals(WGS84):
        catalog = catalog.to_crs(WGS84)
    years = sorted(int(value) for value in catalog[YEAR_FIELD].dropna().unique())
    if not years:
        raise ValueError(f"Catalog {path} has no {YEAR_FIELD} values")
    chosen = years[-1] if year is None else year
    if chosen not in years:
        raise ValueError(
            f"Year {chosen} is not in the catalog. Available years: "
            + ", ".join(str(value) for value in years)
        )
    grids: list[TileGrid] = []
    seen: set[str] = set()
    for _, row in catalog[catalog[YEAR_FIELD] == chosen].iterrows():
        tile = str(row[TILE_FIELD])
        if not fnmatch(tile, pattern):
            continue
        if tile in seen:
            raise ValueError(f"Catalog has more than one {chosen} item for {tile}")
        seen.add(tile)
        grids.append(_grid_from_asset(tile, row[ASSETS_FIELD], row["geometry"]))
    grids.sort(key=lambda grid: grid.tile)
    return chosen, grids


def _grid_from_asset(tile: str, assets, footprint: BaseGeometry) -> TileGrid:
    try:
        data = assets["data"]
        height, width = (int(value) for value in data["proj:shape"])
        transform = Affine(*(float(value) for value in data["proj:transform"][:6]))
        crs = CRS.from_wkt(ProjCRS.from_user_input(str(data["proj:code"])).to_wkt())
    except (KeyError, TypeError) as error:
        raise ValueError(
            f"Catalog item for {tile} lacks proj:code, proj:shape or proj:transform"
        ) from error
    return TileGrid(tile, crs, transform, height, width, footprint)


def read_vegetation(
    gpkg_path: str | Path,
    layer: str = DEFAULT_LAYER,
    area: BaseGeometry | None = None,
) -> gpd.GeoDataFrame:
    """The three classes' polygons with a ``code`` column, in the layer's CRS.

    ``area`` (WGS84) limits the read to polygons whose bounding box meets it.
    """
    path = Path(gpkg_path)
    if not path.is_file():
        raise FileNotFoundError(f"GeoPackage not found: {path}")
    if layer not in {name for name, _ in pyogrio.list_layers(path)}:
        raise ValueError(f"GeoPackage {path} has no layer {layer!r}")
    types = sorted({item.type for item in CLASSES})
    where = '"type" IN (' + ", ".join(f"'{value}'" for value in types) + ")"
    bbox = None
    if area is not None:
        info_crs = pyogrio.read_info(path, layer=layer)["crs"]
        minx, miny, maxx, maxy = area.bounds
        bbox = transform_bounds(WGS84, info_crs, minx, miny, maxx, maxy)
    frame = pyogrio.read_dataframe(
        path, layer=layer, columns=["type", "subtype"], where=where, bbox=bbox
    )
    frame["code"] = 0
    for item in CLASSES:
        subtype = (
            frame["subtype"].isna()
            if item.subtype is None
            else frame["subtype"] == item.subtype
        )
        frame.loc[(frame["type"] == item.type) & subtype, "code"] = item.code
    frame = frame[(frame["code"] > 0) & frame.geometry.notna() & ~frame.geometry.is_empty]
    return frame.reset_index(drop=True)


def rasterize_tile(
    grid: TileGrid,
    vegetation: gpd.GeoDataFrame,
    *,
    all_touched: bool = False,
) -> dict[str, np.ndarray]:
    """One ``(height, width)`` uint8 array per class name: ``PRESENT`` or ``NODATA``."""
    arrays = {
        item.name: np.full((grid.height, grid.width), NODATA, dtype=np.uint8)
        for item in CLASSES
    }
    if vegetation.empty:
        return arrays
    left, bottom, right, top = grid.bounds()
    # Tile bounds in the vegetation CRS, padded by ~2 cells for the datum shift.
    pad = 2 * abs(grid.transform.a)
    clip = transform_bounds(
        grid.crs.to_wkt(), vegetation.crs, left - pad, bottom - pad, right + pad, top + pad
    )
    candidates = vegetation.iloc[vegetation.sindex.query(box(*clip))]
    if candidates.empty:
        return arrays
    clipped = shapely.clip_by_rect(candidates.geometry.values, *clip)
    pieces = gpd.GeoDataFrame(
        {"code": candidates["code"].to_numpy()}, geometry=clipped, crs=vegetation.crs
    )
    pieces = pieces[~pieces.geometry.is_empty].to_crs(grid.crs)
    for item in CLASSES:
        shapes = pieces.geometry[pieces["code"] == item.code]
        if shapes.empty:
            continue
        rasterize(
            ((geometry, PRESENT) for geometry in shapes),
            out=arrays[item.name],
            transform=grid.transform,
            all_touched=all_touched,
            dtype=np.uint8,
        )
    return arrays


def write_class_raster(
    path: Path,
    grid: TileGrid,
    data: np.ndarray,
    item: VegetationClass,
    *,
    source: str,
) -> None:
    """Write one class as a tiled, zstd-compressed GeoTIFF, atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".partial.tif")
    profile = {
        "driver": "GTiff",
        "height": grid.height,
        "width": grid.width,
        "count": 1,
        "dtype": "uint8",
        "crs": grid.crs,
        "transform": grid.transform,
        "nodata": NODATA,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "zstd",
        "predictor": 2,
    }
    try:
        with rasterio.open(temporary, "w", **profile) as dataset:
            dataset.write(data, 1)
            dataset.set_band_description(1, item.name)
            dataset.update_tags(
                tile=grid.tile,
                source=source,
                vegetation_class=item.name,
                type=item.type,
                subtype=item.subtype or "NULL",
                values=f"{PRESENT} = class present, {NODATA} (nodata) = absent",
            )
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def output_path(output_folder: str | Path, tile: str, class_name: str) -> Path:
    """``<output_folder>/<class_name>/<tile>_<class_name>.tif``."""
    return Path(output_folder) / class_name / f"{tile}_{class_name}.tif"


def _hectares(data: np.ndarray, transform: Affine) -> float:
    cell_ha = abs(transform.a * transform.e) / 10_000
    return round(float(np.count_nonzero(data == PRESENT)) * cell_ha, 2)


def _read_hectares(output_folder: Path, tile: str) -> dict[str, float]:
    hectares = {}
    for item in CLASSES:
        with rasterio.open(output_path(output_folder, tile, item.name)) as dataset:
            hectares[f"{item.name}_ha"] = _hectares(dataset.read(1), dataset.transform)
    return hectares


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Rasterize topographic vegetation (exotic coniferous, exotic "
            "non-coniferous, native) onto the forest typology tile grids."
        )
    )
    parser.add_argument("--output-folder", required=True, type=Path)
    parser.add_argument("--gpkg-path", type=Path, default=DEFAULT_GPKG)
    parser.add_argument("--layer", default=DEFAULT_LAYER)
    parser.add_argument("--catalog-path", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument(
        "--year",
        type=int,
        help="Catalog year whose tile grids to use (default: the latest).",
    )
    parser.add_argument(
        "--tile-pattern",
        default="*",
        help="Glob on the tile id, such as 'raster_60H_*' (default: every tile).",
    )
    parser.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("MINX", "MINY", "MAXX", "MAXY"),
        help="Only tiles meeting this WGS84 box.",
    )
    parser.add_argument("--aoi-path", type=Path, help="Only tiles meeting this vector file's features.")
    parser.add_argument("--aoi-layer", help="Layer to read from --aoi-path.")
    parser.add_argument(
        "--all-touched",
        action="store_true",
        help="Mark every cell a polygon touches, not only cells whose centre is inside.",
    )
    parser.add_argument("--overwrite", action="store_true", help="Replace existing tile rasters.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # rasterio's bundled PROJ data, not a PROJ_LIB left by another install.
    with rasterio.Env(**rasterio_options()):
        return _run(argv)


def _run(argv: Sequence[str] | None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.bbox is not None and arguments.aoi_path is not None:
        parser.error("give --bbox or --aoi-path, not both")
    if arguments.aoi_layer and arguments.aoi_path is None:
        parser.error("--aoi-layer needs --aoi-path")

    output_folder: Path = arguments.output_folder
    log_path = configure_logging(
        logger, output_folder / "vegetation_to_raster.log", stdout=True
    )
    started = perf_counter()
    try:
        area = None
        if arguments.bbox is not None or arguments.aoi_path is not None:
            area = load_area_of_interest(
                arguments.bbox, arguments.aoi_path, arguments.aoi_layer
            )
        year, grids = read_tile_grids(
            arguments.catalog_path, arguments.year, arguments.tile_pattern
        )
        if area is not None:
            grids = [grid for grid in grids if grid.footprint.intersects(area)]
        if not grids:
            logger.error("No catalog tiles match the selection")
            return 1
        logger.info(
            "Rasterizing %s layer %r onto %d tile grid(s) from the %d catalog items",
            arguments.gpkg_path, arguments.layer, len(grids), year,
        )
        logger.info(
            "Classes (one raster each, %d = present, %d = nodata): %s; cells marked by %s",
            PRESENT, NODATA,
            ", ".join(item.name for item in CLASSES),
            "any touch" if arguments.all_touched else "cell centre",
        )

        todo = [
            grid for grid in grids
            if arguments.overwrite
            or not all(
                output_path(output_folder, grid.tile, item.name).exists() for item in CLASSES
            )
        ]
        todo_tiles = {grid.tile for grid in todo}
        vegetation = None
        if todo:
            read_area = shapely.union_all([grid.footprint for grid in todo])
            vegetation = read_vegetation(arguments.gpkg_path, arguments.layer, read_area)
            counts = vegetation["code"].value_counts()
            logger.info(
                "Read %d polygons (%s)",
                len(vegetation),
                ", ".join(f"{item.name} {int(counts.get(item.code, 0))}" for item in CLASSES),
            )

        rows: list[dict[str, object]] = []
        failed = 0
        source = f"{arguments.gpkg_path.name}:{arguments.layer}"
        for number, grid in enumerate(grids, start=1):
            tile_started = perf_counter()
            try:
                if grid.tile in todo_tiles:
                    arrays = rasterize_tile(
                        grid, vegetation, all_touched=arguments.all_touched
                    )
                    hectares = {}
                    for item in CLASSES:
                        data = arrays[item.name]
                        write_class_raster(
                            output_path(output_folder, grid.tile, item.name),
                            grid, data, item, source=source,
                        )
                        hectares[f"{item.name}_ha"] = _hectares(data, grid.transform)
                    status = "written"
                else:
                    hectares = _read_hectares(output_folder, grid.tile)
                    status = "kept"
            except Exception as error:  # keep going; report at the end
                failed += 1
                logger.exception("[%d/%d] %s failed: %s", number, len(grids), grid.tile, error)
                rows.append({"tile": grid.tile, "status": "failed"})
                continue
            rows.append({"tile": grid.tile, "status": status, **hectares})
            logger.info(
                "[%d/%d] %s %s (%s) in %.1fs",
                number, len(grids), grid.tile, status,
                ", ".join(f"{key[:-3]} {value:,.2f} ha" for key, value in hectares.items()),
                perf_counter() - tile_started,
            )

        summary = output_folder / "vegetation_to_raster_summary.csv"
        fields = ["tile", "status", *(f"{item.name}_ha" for item in CLASSES)]
        with summary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        totals = pd.DataFrame(rows).reindex(columns=fields[2:]).sum()
        logger.info(
            "Summed over tiles (UTM cell area; tiles overlap, so shared edges count twice): %s",
            ", ".join(f"{key[:-3]} {value:,.2f} ha" for key, value in totals.items()),
        )
        logger.info("Summary CSV: %s", summary)
        logger.info(
            "Done: %d tile(s), %d failed, in %.1fs; log %s",
            len(grids), failed, perf_counter() - started, log_path,
        )
        return 1 if failed else 0
    except (FileNotFoundError, ValueError) as error:
        logger.error("%s", error)
        return 1
    finally:
        close_logging(logger)


if __name__ == "__main__":
    sys.exit(main())
