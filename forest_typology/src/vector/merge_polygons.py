"""Merge polygons by a class field."""

from __future__ import annotations

import argparse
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
import numpy as np
import pandas as pd
import shapely
from pyproj import CRS

from src.vector.geopackage_processing import (
    GeoPackageProcessResult,
    LayerProcessResult,
    close_logging,
    configure_logging,
    logger,
    process_geopackage,
    write_layer,
)
from src.vector.crs import metric_crs, simplify_polygons_metric


# Layers not processed by default in all-layer mode. other_land is the largest
# Forest Typology layer, slowest to merge, and not used downstream.
DEFAULT_SKIP_LAYERS = ("other_land",)


def merge_polygons(
    polygons: gpd.GeoDataFrame,
    class_field: str,
) -> gpd.GeoDataFrame:
    """Merge edge-connected polygons with the same ``class_field`` value."""
    if not class_field:
        raise ValueError("class_field must not be empty")
    if class_field not in polygons.columns:
        raise ValueError(f"Field not found: {class_field}")
    if polygons.geometry.name not in polygons.columns:
        raise ValueError("Input must contain a geometry column")

    geometry_name = polygons.geometry.name
    frame = polygons[[class_field, geometry_name]]
    present = ~shapely.is_missing(frame.geometry.values)
    frame = frame[present & ~frame.geometry.is_empty.to_numpy()]
    invalid = ~frame.geometry.is_valid
    if invalid.any():
        logger.info("Repairing %s invalid geometries before dissolve", invalid.sum())
        frame = frame.copy()
        frame.loc[invalid, geometry_name] = frame.geometry[invalid].make_valid()

    # Polygonised rasters are already one polygon per connected patch inside a
    # tile, so only polygons that meet a neighbour (tile seams, UTM zone
    # overlaps) need a union. Grouping intersecting polygons first avoids one
    # enormous union per class. Exploding each union splits polygons that only
    # touch at a corner, because a valid polygon cannot pinch at a point.
    classes: list[object] = []
    geometries: list[object] = []
    for value, part in frame.groupby(class_field, dropna=False, sort=True):
        merged = _union_touching(np.asarray(part.geometry.values))
        logger.info(
            "Class %s: %s polygons -> %s after union of touching polygons",
            value,
            len(part),
            len(merged),
        )
        classes.extend([value] * len(merged))
        geometries.extend(merged)
    dissolved = gpd.GeoDataFrame(
        {class_field: classes, geometry_name: geometries},
        geometry=geometry_name,
        crs=polygons.crs,
    )
    exploded = dissolved.explode(index_parts=False, ignore_index=True)
    # make_valid can emit lines or points; keep the layer purely polygonal so
    # it matches the POLYGON type declared in the GeoPackage.
    return exploded[exploded.geom_type == "Polygon"].reset_index(drop=True)


def _union_touching(geometries: np.ndarray) -> list[object]:
    """Union each group of intersecting geometries; keep the rest as-is."""
    if len(geometries) < 2:
        return list(geometries)
    # Find bounding-box candidates first, then test only those pairs. Passing
    # predicate="intersects" to the tree query tests each pair twice (a-b and
    # b-a) and prepares every geometry, which is slow for polygons with
    # millions of vertices.
    left, right = shapely.STRtree(geometries).query(geometries)
    candidates = left < right
    left, right = left[candidates], right[candidates]
    pairs = shapely.intersects(geometries[left], geometries[right])
    parent = np.arange(len(geometries))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for a, b in zip(left[pairs], right[pairs]):
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a
    roots = np.array([find(index) for index in range(len(geometries))])

    merged: list[object] = []
    for root in np.unique(roots):
        members = geometries[roots == root]
        merged.append(members[0] if len(members) == 1 else shapely.union_all(members))
    return merged


def _log_vertices(stage: str, polygons: gpd.GeoDataFrame) -> None:
    counts = shapely.get_num_coordinates(polygons.geometry.values)
    logger.info(
        "%s: features: %s; max vertices per polygon: %s; total vertices: %s",
        stage,
        len(polygons),
        int(counts.max()) if len(polygons) else 0,
        int(counts.sum()),
    )


def _require_finite(frame: gpd.GeoDataFrame, operation: str) -> None:
    if len(frame) and not np.isfinite(frame.total_bounds).all():
        raise ValueError(
            f"{operation} produced non-finite coordinates; "
            "check the source spatial reference"
        )


DEFAULT_OUTPUT_FOLDER_NAME = "merge"


def folder_output_path(
    input_folder: str | Path,
    input_layer: str,
    output_path: str | Path | None = None,
) -> Path:
    """Resolve the output GeoPackage for a folder merge.

    ``output_path`` may be a ``.gpkg`` file, or a folder that receives
    ``merged_<input_layer>.gpkg``. Without one, the folder defaults to
    ``<input_folder>/merge``.
    """
    file_name = f"merged_{input_layer}.gpkg"
    if output_path is None:
        return Path(input_folder) / DEFAULT_OUTPUT_FOLDER_NAME / file_name
    path = Path(output_path)
    if path.suffix.lower() == ".gpkg":
        return path
    return path / file_name


def merge_folder_geopackages(
    input_folder: str | Path,
    output_path: str | Path,
    input_layer: str,
    class_field: str,
    *,
    output_layer: str | None = None,
    target_crs: str | int = "EPSG:4167",
    processing_crs: str | int = "EPSG:2193",
    simplify_tolerance: float = 0.0,
    overwrite: bool = False,
) -> GeoPackageProcessResult:
    """Combine one layer from every matching GeoPackage in a folder.

    Each layer is reprojected to the metric ``processing_crs``, merged and
    simplified there (``simplify_tolerance`` is in metres), and only then
    transformed to ``target_crs``.

    The result is written as one layer of ``output_path``. An existing output
    GeoPackage is kept and the layer is added to it, so repeated runs can
    collect several layers in one database. An existing layer of the same
    name is replaced only when ``overwrite`` is true.
    """
    source_folder = Path(input_folder)
    destination = Path(output_path)
    if not source_folder.is_dir():
        raise NotADirectoryError(f"Input folder does not exist: {source_folder}")
    if not input_layer:
        raise ValueError("--input-layer is required when --input-path is a folder")
    target_layer = output_layer or input_layer
    if destination.exists():
        if not destination.is_file():
            raise FileExistsError(
                f"Output path exists and is not a GeoPackage: {destination}"
            )
        if target_layer in gpd.list_layers(destination)["name"].tolist():
            if not overwrite:
                raise FileExistsError(
                    f"Layer '{target_layer}' already exists in GeoPackage "
                    f"{destination}; pass --overwrite to replace it"
                )
            logger.info("Replacing layer %s in %s", target_layer, destination)
        else:
            logger.info("Adding layer %s to %s", target_layer, destination)
    try:
        target = CRS.from_user_input(target_crs)
    except Exception as error:
        raise ValueError(f"Invalid target spatial reference: {target_crs}") from error
    processing = metric_crs(processing_crs)
    if simplify_tolerance < 0:
        raise ValueError("simplify tolerance must be non-negative")

    source_files = sorted(source_folder.glob("*.gpkg"))
    source_files = [
        path
        for path in source_files
        if path.resolve() != destination.resolve()
    ]
    frames: list[gpd.GeoDataFrame] = []
    skipped: list[Path] = []
    for source in source_files:
        layer_names = gpd.list_layers(source)["name"].tolist()
        if input_layer not in layer_names:
            skipped.append(source)
            logger.info("Skipping %s; layer not found: %s", source, input_layer)
            continue
        frame = gpd.read_file(source, layer=input_layer)
        if frame.crs is None:
            raise ValueError(
                f"Layer '{input_layer}' in {source} has no source spatial reference"
            )
        source_crs = CRS.from_user_input(frame.crs)
        logger.info(
            "Reading %s (layer: %s); source CRS: %s; processing CRS: %s",
            source,
            input_layer,
            source_crs.to_string(),
            processing.to_string(),
        )
        transformed = frame.to_crs(processing)
        _require_finite(
            transformed,
            f"Reprojecting {source} from {source_crs.to_string()} to "
            f"{processing.to_string()}",
        )
        logger.info(
            "Reprojected bounds for %s: %s",
            source,
            transformed.total_bounds.round(2).tolist(),
        )
        frames.append(transformed)

    if not frames:
        raise ValueError(
            f"Layer '{input_layer}' was not found in any GeoPackage in "
            f"{source_folder}"
        )

    geometry_name = frames[0].geometry.name
    combined = gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True),
        geometry=geometry_name,
        crs=frames[0].crs,
    )
    merged = merge_polygons(combined, class_field)
    _log_vertices("Merged", merged)
    simplified = simplify_polygons_metric(merged, simplify_tolerance)
    if simplify_tolerance:
        _log_vertices("Simplified", simplified)
    output = simplified.to_crs(target)
    _require_finite(
        output, f"Reprojecting from {processing.to_string()} to {target.to_string()}"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        prefix=f"{destination.stem}_process_",
        suffix=".gpkg",
        dir=destination.parent,
        delete=False,
    ) as temporary_file:
        temporary_path = Path(temporary_file.name)
    temporary_path.unlink()
    try:
        if destination.is_file():
            shutil.copy2(destination, temporary_path)
        write_layer(output, temporary_path, target_layer, mode="w")
        os.replace(temporary_path, destination)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise

    logger.info("Output bounds: %s", output.total_bounds.round(6).tolist())
    logger.info(
        "Combined layer %s from %s GeoPackages; skipped %s; "
        "target CRS: %s; input features: %s; output features: %s",
        input_layer,
        len(frames),
        len(skipped),
        target.to_string(),
        len(combined),
        len(output),
    )
    return GeoPackageProcessResult(
        output_path=destination,
        layers=(
            LayerProcessResult(
                input_layer=input_layer,
                output_layer=target_layer,
                input_feature_count=len(combined),
                output_feature_count=len(output),
            ),
        ),
    )


@dataclass(frozen=True)
class GeoPackagePolygonMerger:
    """Merge polygon classes in selected layers of a GeoPackage."""

    input_path: Path
    output_path: Path
    class_field: str
    overwrite: bool = False
    input_layer: str | None = None
    output_layer: str | None = None
    simplify_tolerance: float = 0.0
    processing_crs: str | int = "EPSG:2193"
    target_crs: str | int | None = None
    skip_layers: tuple[str, ...] = ()

    def _process(self, polygons: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        merged = merge_polygons(polygons, self.class_field)
        _log_vertices("Merged", merged)
        output = merged
        if self.simplify_tolerance:
            output = simplify_polygons_metric(
                merged,
                self.simplify_tolerance,
                processing_crs=self.processing_crs,
            )
            _log_vertices("Simplified", output)
        if self.target_crs is None:
            return output
        source = CRS.from_user_input(output.crs).to_string()
        output = output.to_crs(self.target_crs)
        _require_finite(
            output,
            f"Reprojecting from {source} to {CRS.from_user_input(self.target_crs).to_string()}",
        )
        return output

    def merge(self) -> GeoPackageProcessResult:
        """Merge selected layers atomically."""
        if self.target_crs is not None:
            try:
                CRS.from_user_input(self.target_crs)
            except Exception as error:
                raise ValueError(
                    f"Invalid target spatial reference: {self.target_crs}"
                ) from error
        return process_geopackage(
            self.input_path,
            self.output_path,
            self._process,
            input_layer=self.input_layer,
            output_layer=self.output_layer,
            selected_output_suffix="_merged",
            overwrite=self.overwrite,
            skip_layers=self.skip_layers,
        )


LayerMergeResult = LayerProcessResult
GeoPackageMergeResult = GeoPackageProcessResult


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Merge GeoPackage polygons into classes."
    )
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument(
        "--input-layer",
        help="Process only this layer; all layers are processed by default.",
    )
    parser.add_argument("--class-field", required=True)
    parser.add_argument(
        "--skip-layers",
        nargs="*",
        default=list(DEFAULT_SKIP_LAYERS),
        metavar="LAYER",
        help=(
            "Layers not to process when all layers are processed (default: "
            f"{' '.join(DEFAULT_SKIP_LAYERS)}). Pass --skip-layers with no "
            "names to process every layer."
        ),
    )
    parser.add_argument(
        "--output-path",
        type=Path,
        help=(
            "Output GeoPackage. Required for file input. For folder input, "
            "give a .gpkg file, which is created or has the layer added to "
            "it, or an output folder, which receives "
            "merged_<input-layer>.gpkg (default folder: <input-path>/merge)."
        ),
    )
    parser.add_argument(
        "--output-layer",
        help="Output name for --input-layer; all-layer mode preserves names.",
    )
    parser.add_argument(
        "--target-crs",
        help=(
            "Output CRS, applied after merging and simplifying. Folder "
            "input defaults to EPSG:4167; file input keeps the source CRS "
            "unless this is given."
        ),
    )
    parser.add_argument(
        "--processing-crs",
        default="EPSG:2193",
        help=(
            "Metric CRS used to merge and simplify before transforming to "
            "--target-crs (default: EPSG:2193). File input already in a "
            "metric CRS is simplified in its own CRS."
        ),
    )
    parser.add_argument(
        "--simplify-tolerance",
        type=float,
        default=0.0,
        help=(
            "Coverage simplification tolerance in metres; 0 disables it "
            "(default: 0). The raster pixel size is a sensible starting value."
        ),
    )
    parser.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    output_path = args.output_path
    if args.input_path.is_dir():
        if not args.input_layer:
            print(
                "Error: --input-layer is required when --input-path is a folder",
                file=sys.stderr,
            )
            return 1
        output_path = folder_output_path(
            args.input_path, args.input_layer, output_path
        )
    if output_path is None:
        print("Error: --output-path is required for GeoPackage file input", file=sys.stderr)
        return 1
    log_path = configure_logging(output_path, "merge_polygons")
    start_time = datetime.now().astimezone()
    start_counter = perf_counter()
    logger.info("Start time: %s", start_time.isoformat(timespec="seconds"))
    print(f"Start time: {start_time.isoformat(timespec='seconds')}")
    logger.info("Input path: %s", args.input_path)
    if not args.input_layer:
        logger.info("Skip layers: %s", ", ".join(args.skip_layers) or "(none)")
    logger.info("Output GeoPackage: %s", Path(output_path).resolve())
    try:
        print(f"Processing GeoPackage path: {args.input_path}")
        print(f"Output GeoPackage: {Path(output_path).resolve()}")
        if args.input_path.is_dir():
            if not args.input_layer:
                raise ValueError(
                    "--input-layer is required when --input-path is a folder"
                )
            result = merge_folder_geopackages(
                args.input_path,
                output_path,
                args.input_layer,
                args.class_field,
                output_layer=args.output_layer,
                target_crs=args.target_crs or "EPSG:4167",
                processing_crs=args.processing_crs,
                simplify_tolerance=args.simplify_tolerance,
                overwrite=args.overwrite,
            )
        else:
            result = GeoPackagePolygonMerger(
                input_path=args.input_path,
                output_path=output_path,
                class_field=args.class_field,
                overwrite=args.overwrite,
                input_layer=args.input_layer,
                output_layer=args.output_layer,
                simplify_tolerance=args.simplify_tolerance,
                processing_crs=args.processing_crs,
                target_crs=args.target_crs,
                skip_layers=tuple(args.skip_layers),
            ).merge()
    except (FileNotFoundError, FileExistsError, NotADirectoryError, ValueError) as error:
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
            logger.info(
                "Wrote layer %s to %s; input features: %s; output features: %s",
                layer.output_layer,
                result.output_path.resolve(),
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
        end_time = datetime.now().astimezone()
        elapsed = timedelta(seconds=perf_counter() - start_counter)
        logger.info("End time: %s", end_time.isoformat(timespec="seconds"))
        logger.info("Delta time: %s", elapsed)
        print(f"End time: {end_time.isoformat(timespec='seconds')}")
        print(f"Delta time: {elapsed}")
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
