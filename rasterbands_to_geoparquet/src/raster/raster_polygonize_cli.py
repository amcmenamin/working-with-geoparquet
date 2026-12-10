"""Command-line interface for raster region polygonization.

GeoParquet output requires ``--output-folder``. GeoPackage output accepts an
explicit ``--output-path`` and optional ``--output-layer-name``. Use
``--values`` to include only exact raster values; bands with no matches are
reported without creating an empty file or layer.

Example::

    uv run raster-polygonize --input-path C:\\data\\classes.tif ^
      --output-format gpkg --output-path C:\\data\\classes.gpkg ^
      --output-layer-name natural --values 1 2 7
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from src.raster.raster_polygonize import RasterPolygonizer
from src.common.raster_source import DEFAULT_DATA_PATH, build_raster_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Merge connected equal-value raster cells and write GeoParquet "
            "files or GeoPackage layers."
        ),
    )
    parser.add_argument("--data-path", default=DEFAULT_DATA_PATH)
    parser.add_argument("--version", default="v2_beta")
    parser.add_argument("--year", default="2025")
    parser.add_argument("--location", default="60G")
    parser.add_argument("--tile-name", default="raster_60G_20_16_3.tif")
    parser.add_argument(
        "--input-path",
        help="Direct local path or HTTP(S) TIFF URL; overrides the composed path.",
    )
    parser.add_argument(
        "--output-folder",
        type=Path,
        help=(
            "GeoParquet output folder, or the folder for the default "
            "GeoPackage filename."
        ),
    )
    parser.add_argument("--row-group-size", default=100_000, type=int)
    parser.add_argument(
        "--connectivity",
        choices=(4, 8),
        default=4,
        type=int,
        help="Merge cells sharing edges (4) or edges and corners (8).",
    )
    parser.add_argument(
        "--include-nodata",
        action="store_true",
        help="Include nodata regions; excluded by default.",
    )
    parser.add_argument(
        "--values",
        type=float,
        nargs="+",
        help="Only polygonize pixels exactly matching these values.",
    )
    write_mode = parser.add_mutually_exclusive_group()
    write_mode.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing GeoParquet files or GeoPackage layers.",
    )
    write_mode.add_argument(
        "--append",
        action="store_true",
        help="Append features to existing GeoPackage layers.",
    )
    parser.add_argument(
        "--output-format",
        choices=("geoparquet", "gpkg"),
        default="geoparquet",
        help="Output format (default: geoparquet).",
    )
    parser.add_argument(
        "--output-path",
        type=Path,
        help=(
            "GeoPackage database path; defaults to "
            "<output-folder>/<source>.gpkg."
        ),
    )
    parser.add_argument(
        "--output-layer-name",
        help=(
            "GeoPackage layer name. Multi-band rasters add a _band_N suffix."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.output_format == "geoparquet" and args.output_folder is None:
        parser.error("--output-folder is required for GeoParquet output")
    if (
        args.output_format == "gpkg"
        and args.output_path is None
        and args.output_folder is None
    ):
        parser.error(
            "--output-path or --output-folder is required for GPKG output"
        )
    source = args.input_path or build_raster_path(
        args.data_path,
        args.version,
        args.year,
        args.location,
        args.tile_name,
    )
    print(f"Source: {source}")
    result = RasterPolygonizer(
        output_folder=args.output_folder,
        connectivity=args.connectivity,
        row_group_size=args.row_group_size,
        include_nodata=args.include_nodata,
        values=tuple(args.values) if args.values is not None else None,
        overwrite=args.overwrite,
        output_format=args.output_format,
        output_path=args.output_path,
        output_layer_name=args.output_layer_name,
        append=args.append,
    ).polygonize(source)
    print(f"Exported band count: {result.band_count}")
    if result.output_layers:
        for layer_name in result.output_layers:
            print(f"GeoPackage: {result.output_paths[0]} (layer: {layer_name})")
    else:
        for output_path in result.output_paths:
            print(f"GeoParquet: {output_path}")
    if result.skipped_bands:
        bands = ", ".join(str(band) for band in result.skipped_bands)
        print(f"No records exported for band(s): {bands}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
