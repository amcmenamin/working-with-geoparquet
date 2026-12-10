"""Create and classify local VRT files for one year of forest typology rasters.

The script reads ``items.parquet`` by default, selects TIFF references for
``--year``, and processes them sequentially. Each HTTP(S) TIFF gets a local
VRT followed by a classified ``-class.tif``. The classified TIFF is exported
to a year-specific GeoPackage and then deleted by default.

Example::

    uv run python src\\classify_and_export_forest_typology.py --year 2025 ^
      --output-folder C:\\data\\forest-typology-2025
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yaml
import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq

from src.create_single_tiff_vrt import create_vrt
from src.classify_vrt_bands import classify_vrt_bands
from src.raster_polygonize import RasterPolygonizer


logger = logging.getLogger(__name__)

DEFAULT_HREFS_PATH = Path(__file__).with_name("nz_forest_typology_hrefs.yml")
DEFAULT_CATALOG_PATH = Path("items.parquet")
DEFAULT_CATALOG_YEAR_FIELD = "forty:year"
DEFAULT_CATALOG_HREF_FIELD = "assets"
DEFAULT_LAYERS_PATH = Path(__file__).with_name("forest_typology_layers.yml")
DEFAULT_BANDS = (1, 2, 4, 5, 6, 7)
DEFAULT_MINIMUM_CONFIDENCE = 130.0
DEFAULT_ALLOWED_HOSTS = ("data.source.coop",)


def configure_logging(output_folder: str | Path, year: int) -> Path:
    """Log progress to stdout and a year-specific file in the output folder."""
    folder = Path(output_folder)
    folder.mkdir(parents=True, exist_ok=True)
    log_path = folder / f"classify_and_export_forest_typology_{year}.log"

    close_logging()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return log_path


def close_logging() -> None:
    """Close and remove handlers configured by this module."""
    for handler in tuple(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


@dataclass(frozen=True)
class VrtBatchResult:
    """Local VRT paths created for a selected year."""

    year: int
    output_paths: tuple[Path, ...]


@dataclass(frozen=True)
class ClassificationBatchResult:
    """VRT and intermediate classified TIFF paths created for one year."""

    year: int
    vrt_paths: tuple[Path, ...]
    class_tiff_paths: tuple[Path, ...]
    gpkg_paths: tuple[Path, ...]


@dataclass(frozen=True)
class LayerExportConfig:
    """One GeoPackage layer name and its selected classification values."""

    name: str
    values: tuple[float, ...]


def load_hrefs_for_year(
    hrefs_path: str | Path,
    year: int,
) -> tuple[str, ...]:
    """Load and validate the ordered raster references for one year."""
    path = Path(hrefs_path)
    if not path.is_file():
        raise FileNotFoundError(f"References YAML not found: {path}")

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid references YAML {path}: {error}") from error

    if not isinstance(document, Mapping):
        raise ValueError(f"References YAML must contain a year mapping: {path}")

    references = document.get(year)
    if references is None:
        references = document.get(str(year))
    if references is None:
        available_years = ", ".join(
            str(value) for value in sorted(document, key=lambda value: str(value))
        )
        raise ValueError(
            f"Year {year} is not present in {path}. "
            f"Available years: {available_years}"
        )
    if not isinstance(references, list) or not references:
        raise ValueError(f"Year {year} must contain a non-empty reference list")
    if not all(isinstance(reference, str) and reference for reference in references):
        raise ValueError(f"Year {year} contains an invalid raster reference")

    return tuple(references)


def load_hrefs_from_catalog(
    catalog_path: str | Path,
    year: int,
    *,
    year_field: str = DEFAULT_CATALOG_YEAR_FIELD,
    href_field: str = DEFAULT_CATALOG_HREF_FIELD,
) -> tuple[str, ...]:
    """Load TIFF references for one year without reading catalog geometry."""
    path = Path(catalog_path)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog GeoParquet not found: {path}")

    columns = pq.ParquetFile(path).schema_arrow.names
    missing = [field for field in (year_field, href_field) if field not in columns]
    if missing:
        raise ValueError(
            f"Catalog {path} is missing field(s): {', '.join(missing)}. "
            f"Available fields: {', '.join(columns)}"
        )

    catalog = pd.read_parquet(path, columns=[year_field, href_field])
    numeric_years = pd.to_numeric(catalog[year_field], errors="coerce")
    selected = catalog.loc[numeric_years == year, href_field]
    if selected.empty:
        available_years = sorted(
            {
                int(value)
                for value in numeric_years.dropna().unique()
                if float(value).is_integer()
            }
        )
        available = ", ".join(str(value) for value in available_years) or "(none)"
        raise ValueError(
            f"Year {year} is not present in {path}. Available years: {available}"
        )

    references: list[str] = []
    for value in selected:
        if isinstance(value, Mapping):
            data_asset = value.get("data")
            if not isinstance(data_asset, Mapping):
                raise ValueError(
                    f"Catalog field {href_field!r} must contain a 'data' asset"
                )
            href = data_asset.get("href")
            if not isinstance(href, str) or not href:
                raise ValueError(
                    f"Catalog field {href_field!r} must contain data.href"
                )
            candidates = (href,)
        elif isinstance(value, str):
            candidates = (value,)
        elif value is None:
            continue
        elif pd.api.types.is_list_like(value):
            candidates = tuple(value)
        elif pd.isna(value):
            continue
        else:
            raise ValueError(
                f"Catalog field {href_field!r} contains an unsupported value"
            )

        for candidate in candidates:
            if candidate is None or pd.isna(candidate):
                continue
            if not isinstance(candidate, str):
                raise ValueError(
                    f"Catalog field {href_field!r} contains a non-string value"
                )
            if urlparse(candidate).path.lower().endswith((".tif", ".tiff")):
                references.append(candidate)

    references = list(dict.fromkeys(references))
    if not references:
        raise ValueError(
            f"Year {year} contains no TIFF references in catalog field "
            f"{href_field!r}"
        )
    return tuple(references)


def validate_references(
    references: Sequence[str],
    allowed_hosts: Sequence[str] = DEFAULT_ALLOWED_HOSTS,
) -> None:
    """Require every raster reference to be an HTTPS URL on an allowed host.

    Catalog and YAML references come from data files, so they are checked
    before any of them is opened: this blocks plain HTTP, local file paths,
    GDAL virtual paths (``/vsi...``) and unexpected servers.
    """
    hosts = {host.lower() for host in allowed_hosts}
    for reference in references:
        parsed = urlparse(reference)
        if parsed.scheme.lower() != "https":
            raise ValueError(f"Raster reference must use https: {reference}")
        if (parsed.hostname or "").lower() not in hosts:
            allowed = ", ".join(sorted(hosts)) or "(none)"
            raise ValueError(
                f"Raster reference host is not allowed: {reference}. "
                f"Allowed hosts: {allowed}; add one with --allowed-host"
            )


def load_layer_configs(layers_path: str | Path) -> tuple[LayerExportConfig, ...]:
    """Load and validate ordered GeoPackage layer export definitions."""
    path = Path(layers_path)
    if not path.is_file():
        raise FileNotFoundError(f"Layers YAML not found: {path}")

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid layers YAML {path}: {error}") from error

    if not isinstance(document, Mapping):
        raise ValueError(f"Layers YAML must contain a mapping: {path}")
    layers = document.get("layers")
    if not isinstance(layers, list) or not layers:
        raise ValueError("Layers YAML must contain a non-empty 'layers' list")

    configs: list[LayerExportConfig] = []
    for index, layer in enumerate(layers, start=1):
        if not isinstance(layer, Mapping):
            raise ValueError(f"Layer entry {index} must be a mapping")
        name = layer.get("name")
        values = layer.get("values")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Layer entry {index} must have a non-empty name")
        if not isinstance(values, list) or not values:
            raise ValueError(f"Layer '{name}' must have a non-empty values list")
        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            for value in values
        ):
            raise ValueError(f"Layer '{name}' contains an invalid value")
        configs.append(
            LayerExportConfig(
                name=name,
                values=tuple(float(value) for value in values),
            )
        )

    names = [config.name for config in configs]
    if len(set(names)) != len(names):
        raise ValueError("Layer names must be unique")
    return tuple(configs)


def create_vrts_for_year(
    references: Sequence[str],
    year: int,
    output_folder: str | Path,
    *,
    overwrite: bool = False,
) -> VrtBatchResult:
    """Create one local VRT for each TIFF reference, in input order."""
    destination = Path(output_folder)
    destination.mkdir(parents=True, exist_ok=True)
    output_paths: list[Path] = []

    for index, reference in enumerate(references, start=1):
        source_name = Path(urlparse(reference).path).stem
        if not source_name:
            raise ValueError(f"Cannot determine TIFF name from reference: {reference}")
        output_path = destination / f"{source_name}.vrt"
        logger.info("[%s/%s] Source: %s", index, len(references), reference)
        if output_path.is_file():
            created_path = output_path
            logger.info(
                "[%s/%s] Reusing VRT: %s",
                index,
                len(references),
                output_path,
            )
        else:
            created_path = create_vrt(
                reference,
                output_path,
                overwrite=overwrite,
            )
            logger.info("[%s/%s] VRT: %s", index, len(references), created_path)
        output_paths.append(created_path)

    return VrtBatchResult(
        year=year,
        output_paths=tuple(output_paths),
    )


def classify_references_for_year(
    references: Sequence[str],
    year: int,
    output_folder: str | Path,
    *,
    bands: Sequence[int] = DEFAULT_BANDS,
    minimum_confidence: float = DEFAULT_MINIMUM_CONFIDENCE,
    layer_configs: Sequence[LayerExportConfig] | None = None,
    delete_class_tiffs: bool = True,
    overwrite: bool = False,
) -> ClassificationBatchResult:
    """Create and classify each referenced raster before moving to the next."""
    destination = Path(output_folder)
    destination.mkdir(parents=True, exist_ok=True)
    selected_bands = tuple(bands)
    selected_layer_configs = tuple(
        layer_configs
        if layer_configs is not None
        else load_layer_configs(DEFAULT_LAYERS_PATH)
    )
    if not selected_layer_configs:
        raise ValueError("At least one layer export must be configured")
    vrt_paths: list[Path] = []
    class_tiff_paths: list[Path] = []
    gpkg_paths: list[Path] = []
    initialized_layers: set[tuple[Path, str]] = set()
    checked_layers: set[tuple[Path, str]] = set()
    skipped_existing_layers: set[tuple[Path, str]] = set()

    for index, reference in enumerate(references, start=1):
        source_name = Path(urlparse(reference).path).stem
        if not source_name:
            raise ValueError(f"Cannot determine TIFF name from reference: {reference}")

        vrt_path = destination / f"{source_name}.vrt"
        logger.info("[%s/%s] Source: %s", index, len(references), reference)
        if vrt_path.is_file():
            logger.info(
                "[%s/%s] Reusing VRT: %s",
                index,
                len(references),
                vrt_path,
            )
        else:
            create_vrt(reference, vrt_path, overwrite=overwrite)
            logger.info("[%s/%s] VRT: %s", index, len(references), vrt_path)
        vrt_paths.append(vrt_path)

        class_tiff_path = destination / f"{source_name}-class.tif"
        if class_tiff_path.is_file():
            logger.info(
                "[%s/%s] Reusing class TIFF: %s",
                index,
                len(references),
                class_tiff_path,
            )
        else:
            classify_vrt_bands(
                vrt_path,
                selected_bands,
                minimum_confidence=minimum_confidence,
                output_path=class_tiff_path,
                overwrite=overwrite,
            )
            logger.info(
                "[%s/%s] Class TIFF: %s",
                index,
                len(references),
                class_tiff_path,
            )
        class_tiff_paths.append(class_tiff_path)

        gpkg_path = geopackage_path_for_raster(
            class_tiff_path,
            year,
            destination,
        )
        for layer_config in selected_layer_configs:
            layer_key = (gpkg_path, layer_config.name)
            if layer_key not in checked_layers:
                checked_layers.add(layer_key)
                if geopackage_layer_exists(gpkg_path, layer_config.name):
                    skipped_existing_layers.add(layer_key)
                    logger.info(
                        "[%s/%s] Skipping existing layer: %s (layer: %s)",
                        index,
                        len(references),
                        gpkg_path,
                        layer_config.name,
                    )
            if layer_key in skipped_existing_layers:
                continue

            append = layer_key in initialized_layers
            exported_records = export_classified_raster(
                class_tiff_path,
                gpkg_path,
                output_layer_name=layer_config.name,
                values=layer_config.values,
                append=append,
                overwrite=False,
            )
            if exported_records:
                initialized_layers.add(layer_key)
                if gpkg_path not in gpkg_paths:
                    gpkg_paths.append(gpkg_path)
                logger.info(
                    "[%s/%s] GeoPackage: %s (layer: %s)",
                    index,
                    len(references),
                    gpkg_path,
                    layer_config.name,
                )
            else:
                logger.info(
                    "[%s/%s] No matching polygons for layer: %s",
                    index,
                    len(references),
                    layer_config.name,
                )

        if delete_class_tiffs:
            class_tiff_path.unlink()
            logger.info(
                "[%s/%s] Deleted: %s",
                index,
                len(references),
                class_tiff_path,
            )

    return ClassificationBatchResult(
        year=year,
        vrt_paths=tuple(vrt_paths),
        class_tiff_paths=tuple(class_tiff_paths),
        gpkg_paths=tuple(gpkg_paths),
    )


def geopackage_path_for_raster(
    raster_path: str | Path,
    year: int,
    output_folder: str | Path,
) -> Path:
    """Build ``raster_<map-sheet>_<year>.gpkg`` from a raster filename."""
    source_stem = Path(raster_path).stem
    parts = source_stem.split("_")
    if len(parts) < 2 or parts[0] != "raster" or not parts[1]:
        raise ValueError(
            f"Cannot determine map sheet from raster filename: {raster_path}"
        )
    return Path(output_folder) / f"raster_{parts[1]}_{year}.gpkg"


def geopackage_layer_exists(gpkg_path: str | Path, layer_name: str) -> bool:
    """Return whether a GeoPackage already contains the named layer."""
    path = Path(gpkg_path)
    if not path.is_file():
        return False
    return layer_name in set(gpd.list_layers(path)["name"])


def export_classified_raster(
    class_tiff_path: str | Path,
    gpkg_path: str | Path,
    *,
    output_layer_name: str,
    values: Sequence[float],
    append: bool,
    overwrite: bool,
) -> bool:
    """Export selected classes and report whether any polygons were written."""
    result = RasterPolygonizer(
        output_format="gpkg",
        output_path=Path(gpkg_path),
        output_layer_name=output_layer_name,
        values=tuple(values),
        append=append,
        overwrite=overwrite,
    ).polygonize(class_tiff_path)
    return bool(result.output_layers)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--year",
        type=int,
        required=True,
        help="Year to select from the catalog or references YAML.",
    )
    parser.add_argument(
        "--output-folder",
        type=Path,
        required=True,
        help="Local folder for generated VRT, TIFF, and GeoPackage files.",
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        "--catalog-path",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help=f"Catalog GeoParquet path (default: {DEFAULT_CATALOG_PATH}).",
    )
    source_group.add_argument(
        "--hrefs-path",
        type=Path,
        help=(
            "Use a legacy references YAML instead of the catalog "
            f"(original default: {DEFAULT_HREFS_PATH})."
        ),
    )
    parser.add_argument(
        "--catalog-year-field",
        default=DEFAULT_CATALOG_YEAR_FIELD,
        help=f"Catalog year field (default: {DEFAULT_CATALOG_YEAR_FIELD}).",
    )
    parser.add_argument(
        "--catalog-href-field",
        default=DEFAULT_CATALOG_HREF_FIELD,
        help=f"Catalog TIFF URL field (default: {DEFAULT_CATALOG_HREF_FIELD}).",
    )
    parser.add_argument(
        "--allowed-host",
        dest="allowed_hosts",
        action="append",
        help=(
            "Host that raster references may use, over HTTPS only; repeat "
            "for more than one (default: "
            f"{', '.join(DEFAULT_ALLOWED_HOSTS)})."
        ),
    )
    parser.add_argument(
        "--bands",
        type=int,
        nargs="+",
        default=list(DEFAULT_BANDS),
        help="One-based bands to classify (default: 1 2 4 5 6 7).",
    )
    parser.add_argument(
        "--minimum-confidence",
        type=float,
        default=DEFAULT_MINIMUM_CONFIDENCE,
        help="Minimum winning score (default: 130).",
    )
    parser.add_argument(
        "--layers-path",
        type=Path,
        default=DEFAULT_LAYERS_PATH,
        help=f"Layer export YAML path (default: {DEFAULT_LAYERS_PATH}).",
    )
    parser.add_argument(
        "--keep-class-tiffs",
        action="store_true",
        help="Keep intermediate classified TIFF files after export.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow replacement if an output appears while processing.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    log_path = configure_logging(arguments.output_folder, arguments.year)
    try:
        if arguments.hrefs_path is not None:
            references = load_hrefs_for_year(arguments.hrefs_path, arguments.year)
            references_source = arguments.hrefs_path
        else:
            references = load_hrefs_from_catalog(
                arguments.catalog_path,
                arguments.year,
                year_field=arguments.catalog_year_field,
                href_field=arguments.catalog_href_field,
            )
            references_source = arguments.catalog_path
        validate_references(
            references,
            arguments.allowed_hosts or DEFAULT_ALLOWED_HOSTS,
        )
        layer_configs = load_layer_configs(arguments.layers_path)
    except (FileNotFoundError, ValueError) as error:
        logger.error("%s", error)
        close_logging()
        parser.error(str(error))

    logger.info("Log file: %s", log_path)
    logger.info("References file: %s", references_source)
    logger.info("Selected year: %s", arguments.year)
    logger.info("Reference count: %s", len(references))
    logger.info("Layers file: %s", arguments.layers_path)
    logger.info("Layer count: %s", len(layer_configs))
    try:
        result = classify_references_for_year(
            references,
            arguments.year,
            arguments.output_folder,
            bands=arguments.bands,
            minimum_confidence=arguments.minimum_confidence,
            layer_configs=layer_configs,
            delete_class_tiffs=not arguments.keep_class_tiffs,
            overwrite=arguments.overwrite,
        )
        logger.info("Created VRT count: %s", len(result.vrt_paths))
        logger.info(
            "Created class TIFF count: %s",
            len(result.class_tiff_paths),
        )
        logger.info("GeoPackage count: %s", len(result.gpkg_paths))
    finally:
        close_logging()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
