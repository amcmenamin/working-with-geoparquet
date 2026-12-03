"""Backward-compatible wrapper for the split merge and smooth operations."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd

from src.geopackage_processing import (
    GeoPackageProcessResult,
    LayerProcessResult,
    close_logging,
    configure_logging,
    logger,
    process_geopackage,
)
from src.merge_polygons import merge_polygons
from src.smooth_polygons import smooth_polygons


LayerMergeResult = LayerProcessResult
GeoPackageMergeResult = GeoPackageProcessResult


def merge_and_smooth_polygons(
    polygons: gpd.GeoDataFrame,
    class_field: str,
    *,
    tolerance: float = 0.0,
    chaikin_iterations: int | None = None,
) -> gpd.GeoDataFrame:
    """Merge polygons and optionally smooth the merged coverage."""
    merged = merge_polygons(polygons, class_field)
    return smooth_polygons(
        merged,
        tolerance=tolerance,
        iterations=chaikin_iterations,
    )


@dataclass(frozen=True)
class GeoPackagePolygonMerger:
    """Compatibility facade for the former combined GeoPackage operation."""

    input_path: Path
    output_path: Path
    class_field: str | None = None
    tolerance: float = 0.0
    chaikin_iterations: int | None = None
    smooth_only: bool = False
    overwrite: bool = False
    input_layer: str | None = None
    output_layer: str | None = None

    def merge(self) -> GeoPackageMergeResult:
        """Run the former combined operation atomically."""
        if self.output_layer is not None and self.input_layer is None:
            raise ValueError("--output-layer requires --input-layer")
        if self.smooth_only:
            if self.chaikin_iterations is None:
                raise ValueError("smooth-only mode requires Chaikin iterations")
            operation = lambda polygons: smooth_polygons(
                polygons,
                iterations=self.chaikin_iterations,
            )
            suffix = "_smoothed"
        else:
            if not self.class_field:
                raise ValueError(
                    "--class-field is required unless --smooth-only is used"
                )
            operation = lambda polygons: merge_and_smooth_polygons(
                polygons,
                self.class_field,
                tolerance=self.tolerance,
                chaikin_iterations=self.chaikin_iterations,
            )
            suffix = "_merged"
        return process_geopackage(
            self.input_path,
            self.output_path,
            operation,
            input_layer=self.input_layer,
            output_layer=self.output_layer,
            selected_output_suffix=suffix,
            overwrite=self.overwrite,
        )


def merge_and_smooth_gpkg(
    input_path: str | Path,
    input_layer: str,
    class_field: str,
    output_path: str | Path,
    *,
    output_layer: str | None = None,
    tolerance: float = 0.0,
    chaikin_iterations: int | None = None,
    overwrite: bool = False,
) -> Path:
    """Read a GeoPackage layer, merge its classes, and write a GeoPackage."""
    result = GeoPackagePolygonMerger(
        input_path=Path(input_path),
        output_path=Path(output_path),
        class_field=class_field,
        tolerance=tolerance,
        chaikin_iterations=chaikin_iterations,
        overwrite=overwrite,
        input_layer=input_layer,
        output_layer=output_layer,
    ).merge()
    return result.output_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deprecated combined merge and smoothing operation."
    )
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument("--input-layer")
    parser.add_argument("--class-field")
    parser.add_argument("--output-path", type=Path, required=True)
    parser.add_argument("--output-layer")
    parser.add_argument("--tolerance", type=float, default=10.0)
    smoothing_mode = parser.add_mutually_exclusive_group()
    smoothing_mode.add_argument("--smooth", action="store_true")
    smoothing_mode.add_argument("--smooth-only", action="store_true")
    parser.add_argument("--smoothing-iterations", type=int, default=1)
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path, "merge_and_smooth_polygons")
    try:
        result = GeoPackagePolygonMerger(
            input_path=args.input_path,
            output_path=args.output_path,
            class_field=args.class_field,
            tolerance=args.tolerance,
            chaikin_iterations=(
                args.smoothing_iterations
                if args.smooth or args.smooth_only
                else None
            ),
            smooth_only=args.smooth_only,
            overwrite=args.overwrite,
            input_layer=args.input_layer,
            output_layer=args.output_layer,
        ).merge()
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        logger.error("%s", error)
        print(f"Error: {error}", file=sys.stderr)
        print(f"Log: {log_path}", file=sys.stderr)
        return 1
    else:
        for layer in result.layers:
            logger.info(
                "GeoPackage: %s (layer: %s); input features: %s; "
                "output features: %s",
                result.output_path,
                layer.output_layer,
                layer.input_feature_count,
                layer.output_feature_count,
            )
            print(
                f"Layer: {layer.output_layer}; "
                f"input features: {layer.input_feature_count}; "
                f"output features: {layer.output_feature_count}"
            )
        print(f"GeoPackage: {result.output_path}")
        print(f"Log: {log_path}")
        return 0
    finally:
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
