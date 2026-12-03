"""Shared atomic processing for GeoPackage layers."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd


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
    destination.parent.mkdir(parents=True, exist_ok=True)
    log_path = destination.with_name(f"{destination.stem}_{operation}.log")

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


def process_geopackage(
    input_path: str | Path,
    output_path: str | Path,
    process_layer: Callable[[gpd.GeoDataFrame], gpd.GeoDataFrame],
    *,
    input_layer: str | None = None,
    output_layer: str | None = None,
    selected_output_suffix: str,
    overwrite: bool = False,
) -> GeoPackageProcessResult:
    """Process selected layers atomically and preserve unrelated output layers."""
    source = Path(input_path)
    destination = Path(output_path)
    if not source.is_file():
        raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")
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
        layer_pairs = tuple((name, name) for name in source_layers)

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
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise

    return GeoPackageProcessResult(
        output_path=destination,
        layers=tuple(results),
    )
