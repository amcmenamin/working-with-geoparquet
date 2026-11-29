"""Extract polygons for cells at or below a threshold in one VRT band.

The utility opens a local VRT whose selected band references a source raster,
including an HTTPS TIFF. It excludes nodata cells, classifies valid values less
than or equal to the threshold as selected, and merges edge-connected selected
cells into polygons. Outputs can be GeoParquet, GeoPackage, or both.

This is effectively looking for forest areas by processing band 6. Lower
values indicate forest presence, while higher values indicate other land.

By default, output files use the VRT's folder and append the selected band
number to its stem. Existing files are protected unless ``--overwrite`` is
supplied.

Example::

    uv run python utils\\binary_classify_vrt_extract.py C:\\data\\source.vrt ^
      --band 6 --threshold 75 --output-format both ^
      --output-folder C:\\data\\exports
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


DEFAULT_VRT = Path(
    r"C:\Data\forests\forest-typology-2024"
    r"\raster_58G_20_1_16.vrt"
)
DEFAULT_BAND = 6


@dataclass(frozen=True)
class ClassificationResult:
    source_path: Path
    band: int
    selected_cell_count: int
    polygon_count: int
    output_paths: tuple[Path, ...]


def classify_and_extract(
    source_path: str | Path,
    *,
    band: int = DEFAULT_BAND,
    threshold: float = 75,
    output_folder: str | Path | None = None,
    output_name: str | None = None,
    output_format: str = "geoparquet",
    overwrite: bool = False,
) -> ClassificationResult:
    """Polygonize valid cells in one VRT band at or below a threshold.

    The returned counts describe selected raster cells and merged polygons.
    Output paths contain the generated GeoParquet and/or GeoPackage files.
    """
    source = Path(source_path)
    if not source.is_file():
        raise FileNotFoundError(f"VRT not found: {source}")
    if band < 1:
        raise ValueError("band must be at least 1")
    if output_format not in {"geoparquet", "gpkg", "both"}:
        raise ValueError("output_format must be 'geoparquet', 'gpkg', or 'both'")

    destination_folder = (
        Path(output_folder) if output_folder is not None else source.parent
    )
    destination_folder.mkdir(parents=True, exist_ok=True)
    destination_stem = (
        Path(output_name).stem
        if output_name
        else f"{source.stem}_band_{band}"
    )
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
            if band > dataset.count:
                raise ValueError(
                    f"Band {band} is not available in {source}; "
                    f"the VRT contains {dataset.count} band(s)"
                )
            band_values = dataset.read(band, masked=True)
            valid_mask = ~np.ma.getmaskarray(band_values)
            selected_mask = valid_mask & (
                np.asarray(band_values.data) <= threshold
            )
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
        band=band,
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
        "vrt",
        nargs="?",
        type=Path,
        default=DEFAULT_VRT,
        help=f"Input VRT (default: {DEFAULT_VRT}).",
    )
    parser.add_argument(
        "--band",
        default=DEFAULT_BAND,
        type=int,
        help=f"One-based VRT band to process (default: {DEFAULT_BAND}).",
    )
    parser.add_argument("--threshold", default=75, type=float)
    parser.add_argument(
        "--output-folder",
        type=Path,
        help="Output folder; defaults to the VRT folder.",
    )
    parser.add_argument(
        "--output-name",
        help="Output file stem; defaults to <VRT stem>_band_<band>.",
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
        args.vrt,
        band=args.band,
        threshold=args.threshold,
        output_folder=args.output_folder,
        output_name=args.output_name,
        output_format=args.output_format,
        overwrite=args.overwrite,
    )
    print(f"Source: {result.source_path}")
    print(f"Band: {result.band}")
    print(f"Selected cells: {result.selected_cell_count}")
    print(f"Polygons: {result.polygon_count}")
    for output_path in result.output_paths:
        print(f"Exported: {output_path}")
    effective_output_folder = args.output_folder or args.vrt.parent
    effective_output_name = (
        Path(args.output_name).stem
        if args.output_name
        else f"{args.vrt.stem}_band_{args.band}"
    )
    print("Arguments used:")
    print(f"  vrt: {args.vrt}")
    print(f"  band: {args.band}")
    print(f"  threshold: {args.threshold}")
    print(f"  output_folder: {effective_output_folder}")
    print(f"  output_name: {effective_output_name}")
    print(f"  output_format: {args.output_format}")
    print(f"  overwrite: {args.overwrite}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())