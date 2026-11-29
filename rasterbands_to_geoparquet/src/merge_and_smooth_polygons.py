"""Merge polygons by a class field and simplify the resulting coverage."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapelysmooth import chaikin_smooth


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LayerMergeResult:
    """Feature counts for one merged GeoPackage layer."""

    input_layer: str
    output_layer: str
    input_feature_count: int
    output_feature_count: int


@dataclass(frozen=True)
class GeoPackageMergeResult:
    """Output path and layer details from a GeoPackage merge."""

    output_path: Path
    layers: tuple[LayerMergeResult, ...]


def configure_logging(output_path: str | Path) -> Path:
    """Configure a file log alongside the output GeoPackage."""
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    log_path = destination.with_name(
        f"{destination.stem}_merge_and_smooth_polygons.log"
    )

    close_logging()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(handler)
    return log_path


def close_logging() -> None:
    """Close and remove handlers configured by this module."""
    for handler in tuple(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def _chaikin_smooth_geometry(
    geometry: BaseGeometry,
    iterations: int,
) -> BaseGeometry:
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


def merge_and_smooth_polygons(
    polygons: gpd.GeoDataFrame,
    class_field: str,
    *,
    tolerance: float = 0.0,
    chaikin_iterations: int | None = None,
) -> gpd.GeoDataFrame:
    """Dissolve by ``class_field``, simplify, and optionally smooth polygons."""
    if not class_field:
        raise ValueError("class_field must not be empty")
    if class_field not in polygons.columns:
        raise ValueError(f"Field not found: {class_field}")
    if polygons.geometry.name not in polygons.columns:
        raise ValueError("Input must contain a geometry column")
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    if chaikin_iterations is not None and chaikin_iterations < 1:
        raise ValueError("chaikin_iterations must be at least 1")

    merged = polygons[[class_field, polygons.geometry.name]].dissolve(
        by=class_field,
        as_index=False,
        dropna=False,
    )
    merged.geometry = merged.geometry.simplify_coverage(tolerance)
    if chaikin_iterations is not None:
        merged.geometry = merged.geometry.apply(
            _chaikin_smooth_geometry,
            iterations=chaikin_iterations,
        )
    return merged


@dataclass(frozen=True)
class GeoPackagePolygonMerger:
    """Merge polygon classes in every layer of a GeoPackage."""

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
        """Merge selected layers atomically and preserve unrelated output layers."""
        source = Path(self.input_path)
        destination = Path(self.output_path)
        if not source.is_file():
            raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")
        if self.output_layer is not None and self.input_layer is None:
            raise ValueError("--output-layer requires --input-layer")
        if self.smooth_only:
            if self.chaikin_iterations is None:
                raise ValueError("smooth-only mode requires Chaikin iterations")
        elif not self.class_field:
            raise ValueError("--class-field is required unless --smooth-only is used")

        source_layers = gpd.list_layers(source)["name"].tolist()
        if self.input_layer is not None:
            if self.input_layer not in source_layers:
                available = ", ".join(source_layers) if source_layers else "(none)"
                raise ValueError(
                    f"Layer '{self.input_layer}' does not exist in GeoPackage "
                    f"{source}. Available layers: {available}"
                )
            layer_pairs = (
                (
                    self.input_layer,
                    self.output_layer
                    or (
                        f"{self.input_layer}_smoothed"
                        if self.smooth_only
                        else f"{self.input_layer}_merged"
                    ),
                ),
            )
        else:
            if not source_layers:
                raise ValueError(f"GeoPackage contains no layers: {source}")
            layer_pairs = tuple((name, name) for name in source_layers)

        destination_layers = (
            gpd.list_layers(destination)["name"].tolist()
            if destination.is_file()
            else []
        )
        conflicts = [
            output_layer
            for _, output_layer in layer_pairs
            if output_layer in destination_layers
        ]
        if conflicts and not self.overwrite:
            names = ", ".join(conflicts)
            raise FileExistsError(
                f"Layer(s) already exist in GeoPackage {destination}: {names}; "
                "pass --overwrite to replace matching layers"
            )

        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            prefix=f"{destination.stem}_merge_",
            suffix=".gpkg",
            dir=destination.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        temporary_path.unlink()
        if destination.is_file():
            shutil.copy2(destination, temporary_path)

        results: list[LayerMergeResult] = []
        try:
            for input_layer, output_layer in layer_pairs:
                polygons = gpd.read_file(source, layer=input_layer)
                if self.smooth_only:
                    output = polygons.copy()
                    output.geometry = output.geometry.apply(
                        _chaikin_smooth_geometry,
                        iterations=self.chaikin_iterations,
                    )
                else:
                    assert self.class_field is not None
                    output = merge_and_smooth_polygons(
                        polygons,
                        self.class_field,
                        tolerance=self.tolerance,
                        chaikin_iterations=self.chaikin_iterations,
                    )
                output.to_file(
                    temporary_path,
                    layer=output_layer,
                    driver="GPKG",
                    mode="w",
                )
                results.append(
                    LayerMergeResult(
                        input_layer=input_layer,
                        output_layer=output_layer,
                        input_feature_count=len(polygons),
                        output_feature_count=len(output),
                    )
                )
            os.replace(temporary_path, destination)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

        return GeoPackageMergeResult(
            output_path=destination,
            layers=tuple(results),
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
        description="Merge GeoPackage polygons into classes and simplify coverage."
    )
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument(
        "--input-layer",
        help="Process only this layer; all layers are processed by default.",
    )
    parser.add_argument(
        "--class-field",
        help="Field used to dissolve classes; not required with --smooth-only.",
    )
    parser.add_argument("--output-path", type=Path, required=True)
    parser.add_argument(
        "--output-layer",
        help="Output name for --input-layer; all-layer mode preserves names.",
    )
    parser.add_argument("--tolerance", type=float, default=10.0)
    smoothing_mode = parser.add_mutually_exclusive_group()
    smoothing_mode.add_argument(
        "--smooth",
        action="store_true",
        help="Apply Chaikin corner-cutting after coverage simplification.",
    )
    smoothing_mode.add_argument(
        "--smooth-only",
        action="store_true",
        help=(
            "Skip dissolve and coverage simplification; preserve all features "
            "and attributes and apply only Chaikin smoothing."
        ),
    )
    parser.add_argument(
        "--smoothing-iterations",
        type=int,
        default=1,
        help="Chaikin iterations when either smoothing mode is enabled (default: 1).",
    )
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path)
    logger.info(
        "Input: %s; layer selection: %s; class field: %s; tolerance: %s; "
        "Chaikin iterations: %s",
        args.input_path,
        args.input_layer or "all layers",
        args.class_field,
        args.tolerance,
        (
            args.smoothing_iterations
            if args.smooth or args.smooth_only
            else "disabled"
        ),
    )
    try:
        print(f"Processing GeoPackage: {args.input_path}")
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