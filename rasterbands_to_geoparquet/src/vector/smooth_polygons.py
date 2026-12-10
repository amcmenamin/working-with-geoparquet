"""Simplify polygon coverage and smooth boundaries."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

import geopandas as gpd
from pyproj import CRS
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapelysmooth import chaikin_smooth

from src.vector.geopackage_processing import (
    GeoPackageProcessResult,
    close_logging,
    configure_logging,
    logger,
    process_geopackage,
)
from src.vector.crs import metric_crs


def smooth_geometry(geometry: BaseGeometry, iterations: int) -> BaseGeometry:
    """Apply Chaikin smoothing to a Polygon or MultiPolygon."""
    if iterations < 1:
        raise ValueError("smoothing_iterations must be at least 1")
    if geometry.is_empty:
        return geometry
    if isinstance(geometry, Polygon):
        return chaikin_smooth(geometry, iters=iterations)
    if isinstance(geometry, MultiPolygon):
        return MultiPolygon(
            [
                chaikin_smooth(polygon, iters=iterations)
                for polygon in geometry.geoms
            ]
        )
    raise ValueError(
        "Chaikin smoothing requires Polygon or MultiPolygon geometries; "
        f"found {geometry.geom_type}"
    )


def smooth_polygons(
    polygons: gpd.GeoDataFrame,
    *,
    tolerance: float = 0.0,
    iterations: int | None = 1,
    processing_crs: str | int = "EPSG:2193",
) -> gpd.GeoDataFrame:
    """Process polygons in a metric CRS and restore their original CRS.

    ``tolerance`` is in metres. ``iterations`` of ``0`` or ``None`` simplifies
    without Chaikin smoothing.
    """
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    if iterations is not None and iterations < 0:
        raise ValueError("smoothing iterations must be 0 or more")
    if polygons.crs is None:
        raise ValueError("Input polygons have no source spatial reference")
    target = metric_crs(processing_crs)

    source = CRS.from_user_input(polygons.crs)
    logger.info(
        "Smoothing source CRS: %s; processing CRS: %s",
        source.to_string(),
        target.to_string(),
    )
    output = polygons.to_crs(target)
    output.geometry = output.geometry.simplify_coverage(tolerance)
    if iterations:
        output.geometry = output.geometry.apply(
            smooth_geometry,
            iterations=iterations,
        )
    return output.to_crs(source)


@dataclass(frozen=True)
class GeoPackagePolygonSmoother:
    """Simplify and smooth selected layers of a GeoPackage."""

    input_path: Path
    output_path: Path
    tolerance: float = 0.0
    iterations: int | None = 1
    processing_crs: str | int = "EPSG:2193"
    overwrite: bool = False
    input_layer: str | None = None
    output_layer: str | None = None

    def smooth(self) -> GeoPackageProcessResult:
        """Smooth selected layers atomically."""
        return process_geopackage(
            self.input_path,
            self.output_path,
            lambda polygons: smooth_polygons(
                polygons,
                tolerance=self.tolerance,
                iterations=self.iterations,
                processing_crs=self.processing_crs,
            ),
            input_layer=self.input_layer,
            output_layer=self.output_layer,
            selected_output_suffix="_smoothed",
            overwrite=self.overwrite,
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Simplify polygon coverage and smooth boundaries."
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
        "--tolerance",
        type=float,
        default=0.0,
        help="Coverage simplification tolerance in metres (default: 0).",
    )
    parser.add_argument(
        "--smoothing-iterations",
        type=int,
        default=1,
        help="Chaikin smoothing passes; 0 simplifies only (default: 1).",
    )
    parser.add_argument(
        "--processing-crs",
        default="EPSG:2193",
        help=(
            "Metric CRS used for simplification and smoothing "
            "(default: EPSG:2193). Output retains each layer's source CRS."
        ),
    )
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path, "smooth_polygons")
    start_time = datetime.now().astimezone()
    start_counter = perf_counter()
    logger.info("Start time: %s", start_time.isoformat(timespec="seconds"))
    print(f"Start time: {start_time.isoformat(timespec='seconds')}")
    try:
        print(f"Processing GeoPackage: {args.input_path}")
        result = GeoPackagePolygonSmoother(
            input_path=args.input_path,
            output_path=args.output_path,
            tolerance=args.tolerance,
            iterations=args.smoothing_iterations,
            processing_crs=args.processing_crs,
            overwrite=args.overwrite,
            input_layer=args.input_layer,
            output_layer=args.output_layer,
        ).smooth()
    except (FileNotFoundError, FileExistsError, ValueError) as error:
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
