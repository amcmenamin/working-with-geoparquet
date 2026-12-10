"""Shared atomic processing for GeoPackage layers."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd

from src.common.logging_utils import close_logging as _close_logging
from src.common.logging_utils import configure_logging as _configure_logging


logger = logging.getLogger(__name__)

GEOMETRY_COLUMN = "geometry"


def write_layer(
    frame: gpd.GeoDataFrame,
    path: str | Path,
    layer: str,
    **kwargs: object,
) -> None:
    """Write a GeoPackage layer whose geometry column is named ``geometry``.

    GDAL's GPKG driver names the geometry column ``geom`` unless the
    ``GEOMETRY_NAME`` layer creation option is set.
    """
    if frame.geometry.name != GEOMETRY_COLUMN:
        frame = frame.rename_geometry(GEOMETRY_COLUMN)
    frame.to_file(
        path,
        layer=layer,
        driver="GPKG",
        layer_options={"GEOMETRY_NAME": GEOMETRY_COLUMN},
        **kwargs,
    )


@dataclass(frozen=True)
class LayerProcessResult:
    """Feature counts for one processed GeoPackage layer."""

    input_layer: str
    output_layer: str
    input_feature_count: int
    output_feature_count: int


@dataclass(frozen=True)
class GeoPackageProcessResult:
    """Output path and layer details from a GeoPackage operation."""

    output_path: Path
    layers: tuple[LayerProcessResult, ...]


def configure_logging(output_path: str | Path, operation: str) -> Path:
    """Configure a file log alongside the output GeoPackage."""
    destination = Path(output_path)
    return _configure_logging(
        logger, destination.with_name(f"{destination.stem}_{operation}.log")
    )


def close_logging() -> None:
    """Close and remove handlers configured by this module."""
    _close_logging(logger)


def process_geopackage(
    input_path: str | Path,
    output_path: str | Path,
    process_layer: Callable[[gpd.GeoDataFrame], gpd.GeoDataFrame],
    *,
    input_layer: str | None = None,
    output_layer: str | None = None,
    selected_output_suffix: str,
    overwrite: bool = False,
    skip_layers: Collection[str] = (),
) -> GeoPackageProcessResult:
    """Process selected layers atomically and preserve unrelated output layers.

    In all-layer mode, layers named in ``skip_layers`` are not processed or
    written. An explicit ``input_layer`` is always processed.
    """
    source = Path(input_path)
    destination = Path(output_path)
    if not source.is_file():
        raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")
    if destination.suffix.lower() != ".gpkg":
        raise ValueError(f"Output must be a .gpkg file: {destination}")
    if output_layer is not None and input_layer is None:
        raise ValueError("--output-layer requires --input-layer")

    source_layers = gpd.list_layers(source)["name"].tolist()
    if input_layer is not None:
        if input_layer not in source_layers:
            available = ", ".join(source_layers) if source_layers else "(none)"
            raise ValueError(
                f"Layer '{input_layer}' does not exist in GeoPackage "
                f"{source}. Available layers: {available}"
            )
        layer_pairs = (
            (
                input_layer,
                output_layer or f"{input_layer}{selected_output_suffix}",
            ),
        )
    else:
        if not source_layers:
            raise ValueError(f"GeoPackage contains no layers: {source}")
        skipped = [name for name in source_layers if name in skip_layers]
        for name in skipped:
            logger.info("Skipping layer: %s", name)
        layer_pairs = tuple(
            (name, name) for name in source_layers if name not in skip_layers
        )
        if not layer_pairs:
            raise ValueError(
                f"Every layer in {source} is skipped: {', '.join(skipped)}"
            )

    destination_layers = (
        gpd.list_layers(destination)["name"].tolist()
        if destination.is_file()
        else []
    )
    conflicts = [
        target
        for _, target in layer_pairs
        if target in destination_layers
    ]
    if conflicts and not overwrite:
        names = ", ".join(conflicts)
        raise FileExistsError(
            f"Layer(s) already exist in GeoPackage {destination}: {names}; "
            "pass --overwrite to replace matching layers"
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
    if destination.is_file():
        shutil.copy2(destination, temporary_path)

    results: list[LayerProcessResult] = []
    try:
        for source_layer, target_layer in layer_pairs:
            polygons = gpd.read_file(source, layer=source_layer)
            output = process_layer(polygons)
            write_layer(output, temporary_path, target_layer, mode="w")
            results.append(
                LayerProcessResult(
                    input_layer=source_layer,
                    output_layer=target_layer,
                    input_feature_count=len(polygons),
                    output_feature_count=len(output),
                )
            )
        os.replace(temporary_path, destination)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise

    return GeoPackageProcessResult(
        output_path=destination,
        layers=tuple(results),
    )
