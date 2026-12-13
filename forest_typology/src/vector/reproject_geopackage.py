"""Reproject every spatial layer in a GeoPackage."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd
from pyproj import CRS

from src.common.logging_utils import close_logging as _close_logging
from src.common.logging_utils import configure_logging as _configure_logging
from src.vector.geopackage_processing import write_layer


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LayerReprojectionResult:
    """Coordinate reference information for one reprojected layer."""

    layer_name: str
    source_crs: str
    target_crs: str
    feature_count: int


@dataclass(frozen=True)
class GeoPackageReprojectionResult:
    """Output path and layer details from a GeoPackage reprojection."""

    output_path: Path
    layers: tuple[LayerReprojectionResult, ...]


@dataclass(frozen=True)
class GeoPackageReprojector:
    """Reproject every spatial layer from one GeoPackage into another."""

    source_path: Path
    output_path: Path
    target_crs: str | int
    overwrite: bool = False

    def reproject(self) -> GeoPackageReprojectionResult:
        """Reproject all layers atomically and return their CRS details."""
        source = Path(self.source_path)
        destination = Path(self.output_path)
        if not source.is_file():
            raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")
        if destination.exists() and source.resolve() != destination.resolve():
            if not self.overwrite:
                raise FileExistsError(
                    f"Output GeoPackage already exists: {destination}; "
                    "pass --overwrite to replace it"
                )
        elif source.resolve() == destination.resolve() and not self.overwrite:
            raise FileExistsError(
                "Input and output GeoPackage are the same; pass --overwrite "
                "to replace it after successful reprojection"
            )

        try:
            target = CRS.from_user_input(self.target_crs)
        except Exception as error:
            raise ValueError(
                f"Invalid target spatial reference: {self.target_crs}"
            ) from error

        layer_names = gpd.list_layers(source)["name"].tolist()
        if not layer_names:
            raise ValueError(f"GeoPackage contains no layers: {source}")

        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            prefix=f"{destination.stem}_reproject_",
            suffix=".gpkg",
            dir=destination.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        temporary_path.unlink()

        results: list[LayerReprojectionResult] = []
        try:
            for layer_name in layer_names:
                frame = gpd.read_file(source, layer=layer_name)
                if frame.crs is None:
                    raise ValueError(
                        f"Layer '{layer_name}' has no source spatial reference"
                    )
                source_crs = CRS.from_user_input(frame.crs)
                transformed = frame.to_crs(target)
                write_layer(transformed, temporary_path, layer_name, mode="w")
                results.append(
                    LayerReprojectionResult(
                        layer_name=layer_name,
                        source_crs=source_crs.to_string(),
                        target_crs=target.to_string(),
                        feature_count=len(transformed),
                    )
                )
            os.replace(temporary_path, destination)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise

        return GeoPackageReprojectionResult(
            output_path=destination,
            layers=tuple(results),
        )


def configure_logging(output_path: str | Path) -> Path:
    """Configure a file log alongside the output GeoPackage."""
    destination = Path(output_path)
    return _configure_logging(
        logger,
        destination.with_name(f"{destination.stem}_reproject_geopackage.log"),
    )


def close_logging() -> None:
    """Close and remove handlers configured by this module."""
    _close_logging(logger)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument("--output-path", type=Path, required=True)
    parser.add_argument(
        "--target-crs",
        required=True,
        help="Target spatial reference, for example EPSG:4167.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing output after all layers are transformed.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log_path = configure_logging(args.output_path)
    print(f"Processing GeoPackage: {args.input_path}")
    logger.info(
        "Input: %s; output: %s; target CRS: %s",
        args.input_path,
        args.output_path,
        args.target_crs,
    )
    try:
        result = GeoPackageReprojector(
            source_path=args.input_path,
            output_path=args.output_path,
            target_crs=args.target_crs,
            overwrite=args.overwrite,
        ).reproject()
    except (FileNotFoundError, FileExistsError, ValueError) as error:
        logger.error("%s", error)
        print(f"Error: {error}", file=sys.stderr)
        print(f"Log: {log_path}", file=sys.stderr)
        return 1
    else:
        for layer in result.layers:
            message = (
                f"Layer: {layer.layer_name}; features: {layer.feature_count}; "
                f"source CRS: {layer.source_crs}; target CRS: {layer.target_crs}"
            )
            logger.info(message)
            print(message)
        logger.info("GeoPackage: %s", result.output_path)
        print(f"GeoPackage: {result.output_path}")
        print(f"Log: {log_path}")
        return 0
    finally:
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
