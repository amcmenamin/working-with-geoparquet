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

from src.geopackage_processing import (
    GeoPackageProcessResult,
    close_logging,
    configure_logging,
    logger,
    process_geopackage,
)


def is_metric(crs: CRS) -> bool:
    """Return whether ``crs`` is a projected CRS with metre axes."""
    return crs.is_projected and all(
        axis.unit_name in ("metre", "meter") for axis in crs.axis_info
    )


def metric_crs(crs: str | int | CRS, *, label: str = "processing") -> CRS:
    """Return ``crs`` as a CRS, requiring a projected CRS in metres."""
    try:
        parsed = CRS.from_user_input(crs)
    except Exception as error:
        raise ValueError(f"Invalid {label} spatial reference: {crs}") from error
    if not is_metric(parsed):
        raise ValueError(
            f"The {label} spatial reference must be projected in metres: "
            f"{parsed.to_string()}"
        )
    return parsed


def simplify_polygons_metric(
    polygons: gpd.GeoDataFrame,
    tolerance: float,
    *,
    processing_crs: str | int = "EPSG:2193",
) -> gpd.GeoDataFrame:
    """Coverage-simplify polygons with ``tolerance`` in metres.

    Data already in a metric projected CRS is simplified in place; otherwise it
    is simplified in ``processing_crs`` and returned in its original CRS.
    Coverage simplification moves each shared boundary once, so neighbouring
    polygons stay free of gaps and overlaps.
    """
    if tolerance < 0:
        raise ValueError("simplify tolerance must be non-negative")
    if tolerance == 0 or polygons.empty:
        return polygons
    if polygons.crs is None:
        raise ValueError("Input polygons have no source spatial reference")

    source = CRS.from_user_input(polygons.crs)
    working_crs = source if is_metric(source) else metric_crs(processing_crs)
    working = polygons if working_crs == source else polygons.to_crs(working_crs)
    logger.info(
        "Simplifying %s polygons with tolerance %s m in %s",
        len(working),
        tolerance,
        working_crs.to_string(),
    )
    simplified = working.geometry.simplify_coverage(tolerance)
    invalid = ~simplified.is_valid
    if invalid.any():
        logger.info("Repairing %s invalid geometries after simplify", invalid.sum())
        simplified[invalid] = simplified[invalid].make_valid()
    output = working.set_geometry(simplified)
    keep = ~output.geometry.is_empty & output.geom_type.isin(
        ("Polygon", "MultiPolygon")
    )
    if not keep.all():
        logger.warning(
            "Dropped %s features that collapsed during simplification",
            (~keep).sum(),
        )
    output = output[keep].reset_index(drop=True)
    return output if working_crs == source else output.to_crs(source)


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
    """Process polygons in a metric CRS and restore their original CRS."""
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    if polygons.crs is None:
        raise ValueError("Input polygons have no source spatial reference")
    try:
        target = CRS.from_user_input(processing_crs)
    except Exception as error:
        raise ValueError(
            f"Invalid processing spatial reference: {processing_crs}"
        ) from error

    source = CRS.from_user_input(polygons.crs)
    logger.info(
        "Smoothing source CRS: %s; processing CRS: %s",
        source.to_string(),
        target.to_string(),
    )
    output = polygons.to_crs(target)
    output.geometry = output.geometry.simplify_coverage(tolerance)
    if iterations is not None:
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
    iterations: int = 1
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
        help="Coverage simplification in processing CRS units (default: 0).",
    )
    parser.add_argument("--smoothing-iterations", type=int, default=1)
    parser.add_argument(
        "--processing-crs",
        default="EPSG:2193",
        help=(
            "Temporary CRS used for simplification and smoothing "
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
