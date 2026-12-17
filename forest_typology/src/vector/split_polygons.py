"""Split polygons with too many vertices into pieces under a limit.

ArcGIS Pro recommends no more than 250,000 vertices per polygon. National
forest polygons can hold millions, so this cuts any feature over
``max_vertices`` in half across its longer side, and again, until every piece
is under the limit (the approach of PostGIS ``ST_Subdivide``).

- The pieces of one half are kept together as a MultiPolygon, so a cut makes
  few features, not one per fragment.
- Pieces keep the source feature's attributes. Area is unchanged and the
  pieces meet edge to edge along the cut lines.
- Features under the limit are passed through untouched.

GEOS slows badly when it clips a polygon with thousands of holes, because it
must match every hole to a piece. So the outer ring and the holes are clipped
separately and each hole piece is put back into the shell piece it lies in.

Smoothed polygons can be slightly invalid (a self-intersection). Each invalid
ring is repaired on its own before cutting, which is quick, whereas
``make_valid`` on the whole polygon with its holes is very slow. A piece that
still comes out invalid is repaired too, and a warning is logged if the pieces'
area differs from the input's.

Example::

    uv run split-polygons ^
      --input-path C:\\Data\\forests\\forest-typology-2025\\smooth\\forests.gpkg ^
      --output-path C:\\Data\\forests\\forest-typology-2025\\smooth\\forests_split.gpkg
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry

from src.vector.geopackage_processing import (
    GeoPackageProcessResult,
    close_logging,
    configure_logging,
    logger,
    process_geopackage,
)

DEFAULT_MAX_VERTICES = 250_000
_POLYGON = 3


def split_geometry(geometry: BaseGeometry, max_vertices: int) -> list[BaseGeometry]:
    """``geometry`` as one or more pieces of at most ``max_vertices`` each.

    A geometry already under the limit is returned unchanged, as the only item.
    """
    if max_vertices < 10:
        raise ValueError("max_vertices must be at least 10")
    if geometry is None or geometry.is_empty:
        return [geometry]
    if shapely.get_num_coordinates(geometry) <= max_vertices:
        return [geometry]
    pieces: list[BaseGeometry] = []
    for polygon in _polygons([geometry]):
        if shapely.get_num_coordinates(polygon) <= max_vertices:
            pieces.append(polygon)
            continue
        # A repaired outer ring can come back with holes of its own; they join
        # the polygon's holes so every shell is a plain outline.
        repaired = _valid_polygons([Polygon(polygon.exterior)])
        shells = np.array([Polygon(part.exterior) for part in repaired], dtype=object)
        holes = _valid_polygons(
            [Polygon(ring) for ring in polygon.interiors]
            + [Polygon(ring) for part in repaired for ring in part.interiors]
        )
        expected = shapely.area(shells).sum() - shapely.area(holes).sum()
        # A repaired hole with an island inside is subtracted, keeping the island.
        cut = shapely.get_num_interior_rings(holes) > 0 if len(holes) else np.zeros(0, bool)
        found: list[BaseGeometry] = []
        _split(shells, holes, cut, max_vertices, found)
        found = [_repair(piece) for piece in found]
        area = sum(piece.area for piece in found)
        if abs(area - expected) > 1e-6 * expected:
            logger.warning(
                "  pieces' area %.6g differs from the input's %.6g by %.2g%%",
                area, expected, 100 * (area - expected) / expected,
            )
        pieces.extend(found)
    return pieces


def split_polygons(
    polygons: gpd.GeoDataFrame,
    max_vertices: int = DEFAULT_MAX_VERTICES,
) -> gpd.GeoDataFrame:
    """Split each feature over ``max_vertices``; keep the rest as they are."""
    if max_vertices < 10:
        raise ValueError("max_vertices must be at least 10")
    vertices = shapely.get_num_coordinates(polygons.geometry.values)
    large = np.flatnonzero(vertices > max_vertices)
    if not len(large):
        logger.info("No features over %s vertices", f"{max_vertices:,}")
        return polygons
    logger.info(
        "Splitting %s feature(s) over %s vertices (largest %s)",
        len(large), f"{max_vertices:,}", f"{int(vertices.max()):,}",
    )
    geometry_name = polygons.geometry.name
    rows: list[gpd.GeoDataFrame] = []
    for position in large:
        started = perf_counter()
        source = polygons.iloc[[position]]
        pieces = split_geometry(source.geometry.iloc[0], max_vertices)
        logger.info(
            "  feature %s: %s vertices -> %s pieces (largest %s) in %.1fs",
            position, f"{int(vertices[position]):,}", len(pieces),
            f"{int(max(shapely.get_num_coordinates(pieces))):,}",
            perf_counter() - started,
        )
        repeated = source.loc[source.index.repeat(len(pieces))].copy()
        repeated[geometry_name] = pieces
        rows.append(repeated)
    keep = polygons.drop(index=polygons.index[large])
    output = pd.concat([keep, *rows])
    # Pieces sit where their source feature was.
    output = output.iloc[np.argsort(output.index.to_numpy(), kind="stable")]
    return gpd.GeoDataFrame(output, geometry=geometry_name, crs=polygons.crs).reset_index(
        drop=True
    )


def _polygons(geometries) -> np.ndarray:
    """The non-empty Polygon parts of ``geometries``."""
    parts = shapely.get_parts(np.asarray(list(geometries), dtype=object))
    if not len(parts):
        return parts
    keep = (shapely.get_type_id(parts) == _POLYGON) & ~shapely.is_empty(parts)
    parts = parts[keep]
    return parts[shapely.area(parts) > 0]


def _valid_polygons(polygons: Sequence[Polygon]) -> np.ndarray:
    """``polygons`` with the invalid ones repaired, as Polygon parts.

    Rings are repaired one at a time, before cutting: a self-intersecting ring
    can make ``clip_by_rect`` return the whole rectangle. Repairing a ring
    alone is far quicker than repairing the polygon with all its holes.
    """
    array = np.asarray(polygons, dtype=object)
    if not len(array):
        return array
    invalid = ~shapely.is_valid(array)
    if invalid.any():
        array = array.copy()
        array[invalid] = shapely.make_valid(array[invalid])
    return _polygons(array)


def _split(
    shells: np.ndarray,
    holes: np.ndarray,
    cut: np.ndarray,
    max_vertices: int,
    out: list[BaseGeometry],
) -> None:
    """Halve the hole-free ``shells`` and their ``holes`` until under the limit.

    ``cut`` marks holes that a cut line passes through; they share an edge
    with their shell, so they are subtracted rather than added as rings.
    """
    count = int(shapely.get_num_coordinates(shells).sum())
    if len(holes):
        count += int(shapely.get_num_coordinates(holes).sum())
    if count <= max_vertices:
        pieces = _assemble(shells, holes, cut)
        if pieces:
            out.append(pieces[0] if len(pieces) == 1 else MultiPolygon(pieces))
        return
    left, bottom, right, top = shapely.total_bounds(shells)
    if right - left >= top - bottom:
        middle = (left + right) / 2
        rectangles = [(left, bottom, middle, top), (middle, bottom, right, top)]
    else:
        middle = (bottom + top) / 2
        rectangles = [(left, bottom, right, middle), (left, middle, right, top)]
    hole_bounds = shapely.bounds(holes) if len(holes) else np.empty((0, 4))
    for rectangle in rectangles:
        x0, y0, x1, y1 = rectangle
        rectangle_shells = _polygons(shapely.clip_by_rect(shells, *rectangle))
        if not len(rectangle_shells):
            continue
        meets = (
            (hole_bounds[:, 0] < x1) & (hole_bounds[:, 2] > x0)
            & (hole_bounds[:, 1] < y1) & (hole_bounds[:, 3] > y0)
        )
        inside = (
            (hole_bounds[:, 0] >= x0) & (hole_bounds[:, 2] <= x1)
            & (hole_bounds[:, 1] >= y0) & (hole_bounds[:, 3] <= y1)
        )
        clipped = _polygons(shapely.clip_by_rect(holes[meets & ~inside], *rectangle))
        _split(
            rectangle_shells,
            np.concatenate([holes[inside], clipped]),
            np.concatenate([cut[inside], np.ones(len(clipped), dtype=bool)]),
            max_vertices,
            out,
        )


def _assemble(shells: np.ndarray, holes: np.ndarray, cut: np.ndarray) -> list[Polygon]:
    """Put each hole back into the shell it lies in.

    A hole a cut passed through shares an edge with its shell, and in an
    invalid source polygon a hole can cross the shell's edge; both are
    subtracted from every shell they overlap rather than added as rings.
    """
    hole_index = shell_index = np.array([], dtype=int)
    loose_hole = loose_shell = np.array([], dtype=int)
    if len(holes):
        tree = shapely.STRtree(shells)
        # Only a hole wholly inside its shell can be a ring; one that crosses
        # the shell's edge would make the piece invalid, and repairing it
        # would fill the overhang in as area.
        hole_index, shell_index = tree.query(holes, predicate="within")
        unplaced = np.setdiff1d(np.arange(len(holes)), hole_index)
        if len(unplaced):
            found_hole, loose_shell = tree.query(holes[unplaced], predicate="intersects")
            loose_hole = unplaced[found_hole]
    pieces: list[Polygon] = []
    for number, shell in enumerate(shells):
        mine = hole_index[shell_index == number]
        piece = Polygon(shell.exterior, [holes[j].exterior for j in mine if not cut[j]])
        sliced = [holes[j] for j in mine if cut[j]]
        sliced += [holes[j] for j in loose_hole[loose_shell == number]]
        if sliced:
            piece = _subtract(piece, sliced)
        pieces.extend(_polygons([piece]))
    return pieces


def _subtract(piece: Polygon, holes: list[Polygon]) -> BaseGeometry:
    """``piece`` minus ``holes``, repairing and then snap-rounding if GEOS fails.

    Smoothed rings can self-intersect, which makes an exact overlay throw.
    The last attempt rounds to a grid of about 1e-12 of the piece's extent
    (0.1 mm in degrees or metres alike for NZ-sized data).
    """
    try:
        return shapely.difference(piece, shapely.union_all(holes))
    except shapely.errors.GEOSException:
        pass
    valid_piece = shapely.make_valid(piece)
    valid_holes = shapely.union_all(shapely.make_valid(np.asarray(holes, dtype=object)))
    try:
        return shapely.difference(valid_piece, valid_holes)
    except shapely.errors.GEOSException:
        pass
    left, bottom, right, top = piece.bounds
    size = max(abs(left), abs(bottom), abs(right), abs(top), 1.0)
    grid = 10 ** np.floor(np.log10(size * 1e-12))
    logger.info("  snap-rounding a piece to %g to subtract %s cut hole(s)", grid, len(holes))
    return shapely.difference(valid_piece, valid_holes, grid_size=grid)


def _repair(geometry: BaseGeometry) -> BaseGeometry:
    """``geometry`` made valid, keeping only its polygons."""
    if shapely.is_valid(geometry):
        return geometry
    parts = _polygons([shapely.make_valid(geometry)])
    return parts[0] if len(parts) == 1 else MultiPolygon(list(parts))


@dataclass(frozen=True)
class GeoPackagePolygonSplitter:
    """Split oversized polygons in selected layers of a GeoPackage."""

    input_path: Path
    output_path: Path
    max_vertices: int = DEFAULT_MAX_VERTICES
    overwrite: bool = False
    input_layer: str | None = None
    output_layer: str | None = None

    def split(self) -> GeoPackageProcessResult:
        return process_geopackage(
            self.input_path,
            self.output_path,
            lambda polygons: split_polygons(polygons, self.max_vertices),
            input_layer=self.input_layer,
            output_layer=self.output_layer,
            selected_output_suffix="_split",
            overwrite=self.overwrite,
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Split polygons with more than --max-vertices vertices into pieces "
            "(ArcGIS Pro recommends at most 250,000 per polygon)."
        )
    )
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument(
        "--input-layer",
        help="Process only this layer; all layers are processed by default.",
    )
    parser.add_argument("--output-path", type=Path, required=True)
    parser.add_argument(
        "--output-layer",
        help="Output name for --input-layer; all-layer mode preserves names.",
    )
    parser.add_argument(
        "--max-vertices",
        type=int,
        default=DEFAULT_MAX_VERTICES,
        help=f"Most vertices per output feature (default: {DEFAULT_MAX_VERTICES:,}).",
    )
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path, "split_polygons")
    start_time = datetime.now().astimezone()
    start_counter = perf_counter()
    logger.info("Start time: %s", start_time.isoformat(timespec="seconds"))
    print(f"Start time: {start_time.isoformat(timespec='seconds')}")
    try:
        print(f"Processing GeoPackage: {args.input_path}")
        result = GeoPackagePolygonSplitter(
            input_path=args.input_path,
            output_path=args.output_path,
            max_vertices=args.max_vertices,
            overwrite=args.overwrite,
            input_layer=args.input_layer,
            output_layer=args.output_layer,
        ).split()
    except (
        FileNotFoundError, FileExistsError, ValueError, shapely.errors.GEOSException
    ) as error:
        logger.error("%s", error)
        print(f"Error: {error}", file=sys.stderr)
        print(f"Log: {log_path}", file=sys.stderr)
        return 1
    else:
        for layer in result.layers:
            print(
                f"Layer: {layer.output_layer}; "
                f"input features: {layer.input_feature_count}; "
                f"output features: {layer.output_feature_count}"
            )
        print(f"GeoPackage: {result.output_path}")
        print(f"Log: {log_path}")
        return 0
    finally:
        end_time = datetime.now().astimezone()
        elapsed = timedelta(seconds=perf_counter() - start_counter)
        logger.info("End time: %s", end_time.isoformat(timespec="seconds"))
        logger.info("Delta time: %s", elapsed)
        print(f"End time: {end_time.isoformat(timespec='seconds')}")
        print(f"Delta time: {elapsed}")
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
