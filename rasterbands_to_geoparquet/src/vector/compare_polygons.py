"""Find where polygons in one GeoPackage do not overlap those in another.

Typical use: compare the same forest layers for two years. For each layer, the
output keeps the parts of year-1 polygons not covered by year 2, and the parts
of year-2 polygons not covered by year 1. Areas present in both are removed.
Each output polygon records which year it came from and its source fid.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

import geopandas as gpd
import pandas as pd
from pyproj import CRS

from src.common.logging_utils import close_logging as _close_logging
from src.common.logging_utils import configure_logging as _configure_logging
from src.vector.crs import is_metric, metric_crs
from src.vector.geopackage_processing import write_layer


logger = logging.getLogger(__name__)

YEAR_FIELD = "year"
SOURCE_FID_FIELD = "source_fid"
AREA_FIELD = "area_m2"
POLYGON_TYPES = ("Polygon", "MultiPolygon")


@dataclass(frozen=True)
class LayerCompareResult:
    """Feature counts for one compared layer."""

    layer: str
    year1_feature_count: int
    year2_feature_count: int
    year1_only_count: int
    year2_only_count: int
    dropped_small_count: int


@dataclass(frozen=True)
class GeoPackageCompareResult:
    """Output path and layer details from a comparison."""

    output_path: Path
    layers: tuple[LayerCompareResult, ...]


def _read_polygons(path: Path, layer: str) -> gpd.GeoDataFrame:
    """Read a layer with its fid kept in a column and invalid shapes repaired."""
    frame = gpd.read_file(path, layer=layer, fid_as_index=True)
    if frame.crs is None:
        raise ValueError(f"Layer '{layer}' in {path} has no spatial reference")
    frame = frame.rename_axis(SOURCE_FID_FIELD).reset_index()
    invalid = ~frame.geometry.is_valid
    if invalid.any():
        logger.info(
            "Repairing %s invalid geometries in %s layer %s",
            invalid.sum(),
            path.name,
            layer,
        )
        frame.loc[invalid, frame.geometry.name] = frame.geometry[invalid].make_valid()
    return frame[frame.geom_type.isin(POLYGON_TYPES)].reset_index(drop=True)


def _only_in(
    source: gpd.GeoDataFrame,
    other: gpd.GeoDataFrame,
    year: str,
) -> gpd.GeoDataFrame:
    """Return the parts of ``source`` not covered by ``other``, single-part."""
    if source.empty:
        remaining = source.copy()
    elif other.empty:
        remaining = source.copy()
    else:
        remaining = gpd.overlay(
            source, other[[other.geometry.name]], how="difference",
            keep_geom_type=True,
        )
    remaining = remaining.explode(index_parts=False).reset_index(drop=True)
    remaining = remaining[
        ~remaining.geometry.is_empty & remaining.geom_type.isin(POLYGON_TYPES)
    ]
    remaining.insert(0, YEAR_FIELD, year)
    return remaining


def compare_layer(
    year1: gpd.GeoDataFrame,
    year2: gpd.GeoDataFrame,
    *,
    year1_label: str,
    year2_label: str,
    working_crs: str | int = "EPSG:2193",
    min_area: float = 0.0,
) -> tuple[gpd.GeoDataFrame, int, int, int]:
    """Compare two polygon layers and return polygons found in only one.

    Both layers are compared in a metric CRS: the year-1 CRS if it is metric,
    otherwise ``working_crs``. The result is returned in the year-1 CRS.

    Returns the output frame, the year-1-only and year-2-only feature counts,
    and the number of parts dropped for being smaller than ``min_area``.
    """
    if min_area < 0:
        raise ValueError("--min-area must be non-negative")
    output_crs = CRS.from_user_input(year1.crs)
    if not is_metric(output_crs):
        working_crs = metric_crs(working_crs, label="working")
    else:
        working_crs = output_crs
    first = year1.to_crs(working_crs)
    second = year2.to_crs(working_crs)

    combined = pd.concat(
        [
            _only_in(first, second, year1_label),
            _only_in(second, first, year2_label),
        ],
        ignore_index=True,
    )
    combined = gpd.GeoDataFrame(combined, geometry=first.geometry.name, crs=working_crs)
    combined[AREA_FIELD] = combined.geometry.area.round(2)

    small = combined[AREA_FIELD] < min_area
    dropped = int(small.sum())
    combined = combined[~small].reset_index(drop=True)
    year1_only = int((combined[YEAR_FIELD] == year1_label).sum())
    year2_only = int((combined[YEAR_FIELD] == year2_label).sum())

    if working_crs != output_crs:
        combined = combined.to_crs(output_crs)
    return combined, year1_only, year2_only, dropped


@dataclass(frozen=True)
class GeoPackageComparer:
    """Compare matching layers in two GeoPackages."""

    year1_path: Path
    year2_path: Path
    output_path: Path
    year1_label: str
    year2_label: str
    input_layer: str | None = None
    working_crs: str | int = "EPSG:2193"
    min_area: float = 0.0
    overwrite: bool = False

    def _layers(self) -> list[str]:
        year1_layers = gpd.list_layers(self.year1_path)["name"].tolist()
        year2_layers = gpd.list_layers(self.year2_path)["name"].tolist()
        if self.input_layer is not None:
            for path, layers in (
                (self.year1_path, year1_layers),
                (self.year2_path, year2_layers),
            ):
                if self.input_layer not in layers:
                    available = ", ".join(layers) or "(none)"
                    raise ValueError(
                        f"Layer '{self.input_layer}' does not exist in "
                        f"GeoPackage {path}. Available layers: {available}"
                    )
            return [self.input_layer]

        common = [name for name in year1_layers if name in year2_layers]
        for name in year1_layers:
            if name not in year2_layers:
                logger.warning("Layer %s is only in %s; skipped", name, self.year1_path)
        for name in year2_layers:
            if name not in year1_layers:
                logger.warning("Layer %s is only in %s; skipped", name, self.year2_path)
        if not common:
            raise ValueError(
                f"No layer names are shared by {self.year1_path} and "
                f"{self.year2_path}"
            )
        return common

    def compare(self) -> GeoPackageCompareResult:
        """Compare layers and write the output atomically."""
        destination = Path(self.output_path)
        for source in (self.year1_path, self.year2_path):
            if not Path(source).is_file():
                raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")
        if destination.suffix.lower() != ".gpkg":
            raise ValueError(f"Output must be a .gpkg file: {destination}")
        resolved = destination.resolve()
        if resolved in (Path(self.year1_path).resolve(), Path(self.year2_path).resolve()):
            raise ValueError("Output GeoPackage must differ from both inputs")
        if self.year1_label == self.year2_label:
            raise ValueError("--year1 and --year2 labels must differ")

        layers = self._layers()
        existing = (
            gpd.list_layers(destination)["name"].tolist()
            if destination.is_file()
            else []
        )
        conflicts = [name for name in layers if name in existing]
        if conflicts and not self.overwrite:
            raise FileExistsError(
                f"Layer(s) already exist in GeoPackage {destination}: "
                f"{', '.join(conflicts)}; pass --overwrite to replace them"
            )

        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            prefix=f"{destination.stem}_compare_",
            suffix=".gpkg",
            dir=destination.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        temporary_path.unlink()
        if destination.is_file():
            shutil.copy2(destination, temporary_path)

        results: list[LayerCompareResult] = []
        try:
            for layer in layers:
                logger.info("Comparing layer: %s", layer)
                print(f"Comparing layer: {layer}")
                year1 = _read_polygons(Path(self.year1_path), layer)
                year2 = _read_polygons(Path(self.year2_path), layer)
                output, year1_only, year2_only, dropped = compare_layer(
                    year1,
                    year2,
                    year1_label=self.year1_label,
                    year2_label=self.year2_label,
                    working_crs=self.working_crs,
                    min_area=self.min_area,
                )
                write_layer(output, temporary_path, layer, mode="w")
                results.append(
                    LayerCompareResult(
                        layer=layer,
                        year1_feature_count=len(year1),
                        year2_feature_count=len(year2),
                        year1_only_count=year1_only,
                        year2_only_count=year2_only,
                        dropped_small_count=dropped,
                    )
                )
            os.replace(temporary_path, destination)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise

        return GeoPackageCompareResult(output_path=destination, layers=tuple(results))


def configure_logging(output_path: str | Path) -> Path:
    """Configure a file log alongside the output GeoPackage."""
    destination = Path(output_path)
    return _configure_logging(
        logger, destination.with_name(f"{destination.stem}_compare_polygons.log")
    )


def close_logging() -> None:
    """Close and remove handlers configured by this module."""
    _close_logging(logger)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Keep polygons that appear in only one of two GeoPackages."
    )
    parser.add_argument("--year1-path", type=Path, required=True,
                        help="Earlier GeoPackage.")
    parser.add_argument("--year2-path", type=Path, required=True,
                        help="Later GeoPackage.")
    parser.add_argument("--year1", required=True,
                        help="Label written to the year field, such as 2017.")
    parser.add_argument("--year2", required=True,
                        help="Label written to the year field, such as 2025.")
    parser.add_argument("--output-path", type=Path, required=True,
                        help="Output GeoPackage; other layers in it are kept.")
    parser.add_argument(
        "--input-layer",
        help="Compare only this layer; by default every layer in both inputs.",
    )
    parser.add_argument(
        "--min-area",
        type=float,
        default=0.0,
        help="Drop output polygons smaller than this many square metres "
        "(default: 0).",
    )
    parser.add_argument(
        "--working-crs",
        "--processing-crs",
        dest="working_crs",
        default="EPSG:2193",
        help="Projected CRS in metres used for the comparison when year 1 is "
        "geographic, such as EPSG:4167 (default: EPSG:2193). --processing-crs "
        "is accepted as an alias.",
    )
    parser.add_argument("--overwrite", action="store_true",
                        help="Replace output layers that already exist.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path)
    start_time = datetime.now().astimezone()
    start_counter = perf_counter()
    logger.info("Start time: %s", start_time.isoformat(timespec="seconds"))
    print(f"Start time: {start_time.isoformat(timespec='seconds')}")
    logger.info("Year 1 (%s): %s", args.year1, args.year1_path)
    logger.info("Year 2 (%s): %s", args.year2, args.year2_path)
    logger.info("Output GeoPackage: %s", Path(args.output_path).resolve())
    logger.info("Minimum area: %s m2", args.min_area)
    try:
        result = GeoPackageComparer(
            year1_path=args.year1_path,
            year2_path=args.year2_path,
            output_path=args.output_path,
            year1_label=args.year1,
            year2_label=args.year2,
            input_layer=args.input_layer,
            working_crs=args.working_crs,
            min_area=args.min_area,
            overwrite=args.overwrite,
        ).compare()
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        logger.error("%s", error)
        print(f"Error: {error}", file=sys.stderr)
        print(f"Log: {log_path}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        logger.error("Interrupted; no output was written")
        print("Interrupted; no output was written", file=sys.stderr)
        return 130
    except Exception as error:
        logger.exception("Failed: %s", error)
        print(f"Error: {error}", file=sys.stderr)
        print(f"Log: {log_path}", file=sys.stderr)
        return 1
    else:
        for layer in result.layers:
            message = (
                f"Layer: {layer.layer}; input features {args.year1}: "
                f"{layer.year1_feature_count}, {args.year2}: "
                f"{layer.year2_feature_count}; only in {args.year1}: "
                f"{layer.year1_only_count}; only in {args.year2}: "
                f"{layer.year2_only_count}; dropped below min area: "
                f"{layer.dropped_small_count}"
            )
            logger.info(message)
            print(message)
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
