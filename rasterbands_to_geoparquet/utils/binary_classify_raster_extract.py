"""Extract polygons for cells at or below a threshold in one raster band.

The utility reads band 1 from a local TIFF, excludes nodata cells, classifies
valid values less than or equal to the threshold as selected, and merges
edge-connected selected cells into polygons. Outputs can be GeoParquet,
GeoPackage, or both.

This is effectively looking for forest areas by processing band 6. 
Looks for lower number values which indicate forest presence rather than higher value that are other land.

By default, output files use the source TIFF's folder and stem. Existing files
are protected unless ``--overwrite`` is supplied.

Example::

    uv run python utils\\binary_classify_raster_extract.py C:\\data\\band.tif ^
      --threshold 75 --output-format both --output-folder C:\\data\\exports
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import shapes
from shapely.geometry import shape


DEFAULT_TIFF = Path(
    r"C:\Data\forests\forest-typology-2025\bands"
    r"\raster_60G_20_16_3_band_6.tif"
)


@dataclass(frozen=True)
class ClassificationResult:
    source_path: Path
    selected_cell_count: int
    polygon_count: int
    output_paths: tuple[Path, ...]


def classify_and_extract(
    source_path: str | Path,
    *,
    threshold: float = 75,
    output_folder: str | Path | None = None,
    output_name: str | None = None,
    output_format: str = "geoparquet",
    overwrite: bool = False,
) -> ClassificationResult:
    """Polygonize valid band-1 cells whose values do not exceed a threshold.

    The returned counts describe selected raster cells and merged polygons.
    Output paths contain the generated GeoParquet and/or GeoPackage files.
    """
    source = Path(source_path)
    if not source.is_file():
        raise FileNotFoundError(f"Raster not found: {source}")
    if output_format not in {"geoparquet", "gpkg", "both"}:
        raise ValueError("output_format must be 'geoparquet', 'gpkg', or 'both'")

    destination_folder = (
        Path(output_folder) if output_folder is not None else source.parent
    )
    destination_folder.mkdir(parents=True, exist_ok=True)
    destination_stem = Path(output_name).stem if output_name else source.stem
    output_paths = _output_paths(
        destination_folder,
        destination_stem,
        output_format,
    )
    existing = [path for path in output_paths if path.exists()]
    if existing and not overwrite:
        paths = ", ".join(str(path) for path in existing)
        raise FileExistsError(f"Output file already exists: {paths}")

    rasterio_options = {}
    bundled_proj_data = Path(rasterio.__file__).parent / "proj_data"
    if bundled_proj_data.is_dir():
        rasterio_options["PROJ_DATA"] = str(bundled_proj_data)

    with rasterio.Env(**rasterio_options):
        with rasterio.open(source) as dataset:
            band = dataset.read(1, masked=True)
            valid_mask = ~np.ma.getmaskarray(band)
            selected_mask = valid_mask & (np.asarray(band.data) <= threshold)
            classified = selected_mask.astype(np.uint8)
            polygon_geometries = [
                shape(geometry)
                for geometry, value in shapes(
                    classified,
                    mask=selected_mask,
                    connectivity=4,
                    transform=dataset.transform,
                )
                if value == 1
            ]
            crs = dataset.crs

        if not polygon_geometries:
            raise ValueError(
                f"No valid raster cells have values less than or equal to {threshold}"
            )

        frame = gpd.GeoDataFrame(
            {
                "class_value": np.ones(
                    len(polygon_geometries),
                    dtype=np.uint8,
                )
            },
            geometry=polygon_geometries,
            crs=crs,
        )
        temporary_outputs = []
        try:
            for output_path in output_paths:
                temporary_path = output_path.with_name(
                    f".{output_path.stem}.tmp{output_path.suffix}"
                )
                temporary_outputs.append((temporary_path, output_path))
                temporary_path.unlink(missing_ok=True)
                if output_path.suffix == ".parquet":
                    frame.to_parquet(
                        temporary_path,
                        engine="pyarrow",
                        compression="zstd",
                        write_covering_bbox=True,
                        index=False,
                    )
                else:
                    frame.to_file(
                        temporary_path,
                        layer=destination_stem,
                        driver="GPKG",
                        index=False,
                    )
            for temporary_path, output_path in temporary_outputs:
                os.replace(temporary_path, output_path)
        finally:
            for temporary_path, _ in temporary_outputs:
                temporary_path.unlink(missing_ok=True)

    return ClassificationResult(
        source_path=source,
        selected_cell_count=int(selected_mask.sum()),
        polygon_count=len(frame),
        output_paths=output_paths,
    )


def _output_paths(
    output_folder: Path,
    output_name: str,
    output_format: str,
) -> tuple[Path, ...]:
    paths = []
    if output_format in {"geoparquet", "both"}:
        paths.append(output_folder / f"{output_name}.parquet")
    if output_format in {"gpkg", "both"}:
        paths.append(output_folder / f"{output_name}.gpkg")
    return tuple(paths)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Classify valid raster cells <= a threshold as 1, merge them into "
            "polygons, and export the class-1 polygons."
        ),
    )
    parser.add_argument(
        "tiff",
        nargs="?",
        type=Path,
        default=DEFAULT_TIFF,
        help=f"Input TIFF (default: {DEFAULT_TIFF}).",
    )
    parser.add_argument("--threshold", default=75, type=float)
    parser.add_argument(
        "--output-folder",
        type=Path,
        help="Output folder; defaults to the TIFF folder.",
    )
    parser.add_argument(
        "--output-name",
        help="Output file stem; defaults to the TIFF file stem.",
    )
    parser.add_argument(
        "--output-format",
        choices=("both", "geoparquet", "gpkg"),
        default="both",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing output files.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    result = classify_and_extract(
        args.tiff,
        threshold=args.threshold,
        output_folder=args.output_folder,
        output_name=args.output_name,
        output_format=args.output_format,
        overwrite=args.overwrite,
    )
    print(f"Source: {result.source_path}")
    print(f"Selected cells: {result.selected_cell_count}")
    print(f"Polygons: {result.polygon_count}")
    for output_path in result.output_paths:
        print(f"Exported: {output_path}")
    effective_output_folder = args.output_folder or args.tiff.parent
    effective_output_name = (
        Path(args.output_name).stem if args.output_name else args.tiff.stem
    )
    print("Arguments used:")
    print(f"  tiff: {args.tiff}")
    print(f"  threshold: {args.threshold}")
    print(f"  output_folder: {effective_output_folder}")
    print(f"  output_name: {effective_output_name}")
    print(f"  output_format: {args.output_format}")
    print(f"  overwrite: {args.overwrite}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())