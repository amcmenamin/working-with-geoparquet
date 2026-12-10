"""Create and classify local VRT files for one year of forest typology rasters.

The script reads ``items.parquet`` by default, selects TIFF references for
``--year``, and processes them sequentially. Each HTTP(S) TIFF gets a local
VRT followed by a classified ``-class.tif``. The classified TIFF is exported
to a year-specific GeoPackage and then deleted by default.

References must use HTTPS on an allowed host (``data.source.coop`` by
default); add more hosts with ``--allowed-host``.

Example::

    uv run python src\\run_classify_and_export.py --year 2025 ^
      --output-folder C:\\data\\forest-typology-2025
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

from src.classify_and_export_forest_typology import (
    DEFAULT_ALLOWED_HOSTS,
    DEFAULT_BANDS,
    DEFAULT_CATALOG_HREF_FIELD,
    DEFAULT_CATALOG_PATH,
    DEFAULT_CATALOG_YEAR_FIELD,
    DEFAULT_HREFS_PATH,
    DEFAULT_LAYERS_PATH,
    DEFAULT_MINIMUM_CONFIDENCE,
    classify_references_for_year,
    load_hrefs_for_year,
    load_hrefs_from_catalog,
    load_layer_configs,
    logger,
    validate_references,
)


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
    start_time = datetime.now().astimezone()
    start_counter = perf_counter()
    logger.info("Start time: %s", start_time.isoformat(timespec="seconds"))
    try:
        try:
            if arguments.hrefs_path is not None:
                references = load_hrefs_for_year(
                    arguments.hrefs_path,
                    arguments.year,
                )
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
            parser.error(str(error))

        logger.info("Log file: %s", log_path)
        logger.info("References file: %s", references_source)
        logger.info("Selected year: %s", arguments.year)
        logger.info("Reference count: %s", len(references))
        logger.info("Layers file: %s", arguments.layers_path)
        logger.info("Layer count: %s", len(layer_configs))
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
        return 0
    finally:
        end_time = datetime.now().astimezone()
        elapsed = timedelta(seconds=perf_counter() - start_counter)
        logger.info("End time: %s", end_time.isoformat(timespec="seconds"))
        logger.info("Elapsed time: %s", elapsed)
        close_logging()


if __name__ == "__main__":
    raise SystemExit(main())
