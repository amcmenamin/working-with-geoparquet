"""Polygonize connected equal-value regions in each raster band.

The polygonizer supports local rasters and HTTP(S) URLs. Nodata is excluded by
default, and an optional value list can restrict polygonization to exact
matches. Connectivity can include shared edges only (4) or shared edges and
corners (8).

Outputs can be one GeoParquet file per non-empty band or named layers in a
GeoPackage. Bands with no matching regions create no output and are reported
in ``PolygonizeResult.skipped_bands``.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import geopandas as gpd
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import rasterio
from rasterio.features import shapes
from shapely.geometry import shape

from src.common.raster_source import normalize_raster_source, set_dataset_bbox


@dataclass(frozen=True)
class PolygonizeResult:
    """Outputs and skipped bands from a polygonization operation."""

    source: str
    output_paths: tuple[Path, ...]
    output_layers: tuple[str, ...] = ()
    skipped_bands: tuple[int, ...] = ()

    @property
    def band_count(self) -> int:
        return len(self.output_layers) or len(self.output_paths)


@dataclass(frozen=True)
class RasterPolygonizer:
    """Configure raster region polygonization and vector output."""

    output_folder: Path | None = None
    connectivity: int = 4
    row_group_size: int = 100_000
    include_nodata: bool = False
    overwrite: bool = False
    output_format: str = "geoparquet"
    output_path: Path | None = None
    output_layer_name: str | None = None
    values: tuple[float, ...] | None = None
    append: bool = False

    def __post_init__(self) -> None:
        if self.connectivity not in {4, 8}:
            raise ValueError("connectivity must be 4 or 8")
        if self.row_group_size < 1:
            raise ValueError("row_group_size must be at least 1")
        if self.values is not None and not self.values:
            raise ValueError("values must contain at least one value")
        if self.values is not None and not all(
            np.isfinite(value) for value in self.values
        ):
            raise ValueError("values must contain only finite numbers")
        if self.output_format not in {"geoparquet", "gpkg"}:
            raise ValueError("output_format must be 'geoparquet' or 'gpkg'")
        if self.output_format == "geoparquet":
            if self.output_folder is None:
                raise ValueError(
                    "output_folder is required for GeoParquet output"
                )
            if self.output_path is not None:
                raise ValueError("output_path is only supported for GPKG output")
            if self.output_layer_name is not None:
                raise ValueError(
                    "output_layer_name is only supported for GPKG output"
                )
            if self.append:
                raise ValueError("append is only supported for GPKG output")
        elif self.output_path is None and self.output_folder is None:
            raise ValueError(
                "output_path or output_folder is required for GPKG output"
            )
        if self.append and self.overwrite:
            raise ValueError("append and overwrite cannot both be enabled")
        if self.output_layer_name is not None and not self.output_layer_name.strip():
            raise ValueError("output_layer_name must not be empty")

    def polygonize(self, source: str | Path) -> PolygonizeResult:
        """Polygonize a local or HTTP(S) raster into configured outputs."""
        source_string = normalize_raster_source(source)
        source_name = Path(urlparse(source_string).path).stem or "raster"

        rasterio_options = {
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
            "GDAL_VRT_ENABLE_PYTHON": "NO",
        }
        bundled_proj_data = Path(rasterio.__file__).parent / "proj_data"
        if bundled_proj_data.is_dir():
            rasterio_options["PROJ_DATA"] = str(bundled_proj_data)

        with rasterio.Env(**rasterio_options):
            with rasterio.open(source_string) as dataset:
                if self.output_format == "geoparquet":
                    output_paths, skipped_bands = self._polygonize_to_geoparquet(
                        dataset,
                        source_name,
                    )
                    output_layers: tuple[str, ...] = ()
                else:
                    (
                        output_path,
                        output_layers,
                        skipped_bands,
                    ) = self._polygonize_to_gpkg(
                        dataset,
                        source_name,
                    )
                    output_paths = (output_path,) if output_layers else ()

        return PolygonizeResult(
            source=source_string,
            output_paths=output_paths,
            output_layers=output_layers,
            skipped_bands=skipped_bands,
        )

    def _polygonize_to_geoparquet(
        self,
        dataset: rasterio.io.DatasetReader,
        source_name: str,
    ) -> tuple[tuple[Path, ...], tuple[int, ...]]:
        if self.output_folder is None:
            raise RuntimeError("GeoParquet output folder was not configured")
        self.output_folder.mkdir(parents=True, exist_ok=True)
        planned_paths = tuple(
            self.output_folder / f"{source_name}_band_{band_number}.parquet"
            for band_number in range(1, dataset.count + 1)
        )

        output_paths: list[Path] = []
        skipped_bands: list[int] = []
        with TemporaryDirectory(
            prefix="raster-polygonize-",
            dir=self.output_folder,
        ) as temporary_directory:
            temporary_folder = Path(temporary_directory)
            for band_number, output_path in enumerate(planned_paths, start=1):
                wrote_records = self._polygonize_band(
                    dataset,
                    band_number,
                    temporary_folder / output_path.name,
                    target_exists=output_path.exists(),
                )
                if wrote_records:
                    output_paths.append(output_path)
                else:
                    skipped_bands.append(band_number)
            for output_path in output_paths:
                os.replace(
                    temporary_folder / output_path.name,
                    output_path,
                )
        return tuple(output_paths), tuple(skipped_bands)

    def _polygonize_to_gpkg(
        self,
        dataset: rasterio.io.DatasetReader,
        source_name: str,
    ) -> tuple[Path, tuple[str, ...], tuple[int, ...]]:
        output_path = (
            self.output_path
            if self.output_path is not None
            else (
                self.output_folder / f"{source_name}.gpkg"
                if self.output_folder is not None
                else None
            )
        )
        if output_path is None:
            raise RuntimeError("GeoPackage output path was not configured")
        if output_path.suffix.lower() != ".gpkg":
            raise ValueError(f"GeoPackage output must end with .gpkg: {output_path}")
        output_path.parent.mkdir(parents=True, exist_ok=True)

        layer_base = self.output_layer_name or source_name
        planned_layers = tuple(
            layer_base
            if dataset.count == 1
            else f"{layer_base}_band_{band_number}"
            for band_number in range(1, dataset.count + 1)
        )
        existing_layers = (
            set(gpd.list_layers(output_path)["name"])
            if output_path.exists()
            else set()
        )

        output_layers: list[str] = []
        skipped_bands: list[int] = []
        with TemporaryDirectory(
            prefix="raster-polygonize-",
            dir=output_path.parent,
        ) as temporary_directory:
            temporary_path = Path(temporary_directory) / output_path.name
            if output_path.exists():
                shutil.copy2(output_path, temporary_path)
            for band_number, layer_name in enumerate(planned_layers, start=1):
                wrote_records = self._polygonize_band(
                    dataset,
                    band_number,
                    temporary_path,
                    layer_name=layer_name,
                    target_exists=layer_name in existing_layers,
                )
                if wrote_records:
                    output_layers.append(layer_name)
                else:
                    skipped_bands.append(band_number)
            if output_layers:
                os.replace(temporary_path, output_path)
        return output_path, tuple(output_layers), tuple(skipped_bands)

    def _polygonize_band(
        self,
        dataset: rasterio.io.DatasetReader,
        band_number: int,
        output_path: Path,
        *,
        layer_name: str | None = None,
        target_exists: bool = False,
    ) -> bool:
        band = dataset.read(band_number, masked=not self.include_nodata)
        source_values = np.asarray(band.data if np.ma.isMaskedArray(band) else band)
        valid_mask = (
            None
            if self.include_nodata
            else ~np.ma.getmaskarray(band)
        )
        if self.values is not None:
            selected_values = self._values_for_dtype(
                self.values,
                dataset.dtypes[band_number - 1],
            )
            selected_mask = np.isin(source_values, selected_values)
            valid_mask = (
                selected_mask
                if valid_mask is None
                else valid_mask & selected_mask
            )
        feature_iterator = shapes(
            source_values,
            mask=valid_mask,
            connectivity=self.connectivity,
            transform=dataset.transform,
        )
        frames = self._frames(
            feature_iterator,
            band_number,
            dataset.dtypes[band_number - 1],
            dataset.crs,
        )
        if layer_name is None:
            return self._write_parquet_frames(
                frames,
                output_path,
                dataset.bounds,
                target_exists=target_exists,
            )
        return self._write_gpkg_frames(
            frames,
            output_path,
            layer_name,
            target_exists=target_exists,
        )

    def _frames(
        self,
        features: Iterator[tuple[dict[str, object], float]],
        band_number: int,
        dtype: str,
        crs: object,
    ) -> Iterator[gpd.GeoDataFrame]:
        values: list[object] = []
        geometries = []
        for geometry, value in features:
            values.append(np.asarray(value).astype(dtype).item())
            geometries.append(shape(geometry))
            if len(values) == self.row_group_size:
                yield self._frame(values, geometries, band_number, dtype, crs)
                values = []
                geometries = []
        if values:
            yield self._frame(values, geometries, band_number, dtype, crs)

    @staticmethod
    def _frame(
        values: list[object],
        geometries: list[object],
        band_number: int,
        dtype: str,
        crs: object,
    ) -> gpd.GeoDataFrame:
        frame = pd.DataFrame(
            {
                "band": np.full(len(values), band_number, dtype=np.int32),
                "value": np.asarray(values, dtype=dtype),
            }
        )
        return gpd.GeoDataFrame(frame, geometry=geometries, crs=crs)

    @staticmethod
    def _values_for_dtype(
        values: tuple[float, ...],
        dtype: str,
    ) -> np.ndarray:
        numpy_dtype = np.dtype(dtype)
        if np.issubdtype(numpy_dtype, np.integer):
            limits = np.iinfo(numpy_dtype)
            invalid = [
                value
                for value in values
                if value != int(value)
                or value < limits.min
                or value > limits.max
            ]
            if invalid:
                formatted = ", ".join(str(value) for value in invalid)
                raise ValueError(
                    f"Selected values are invalid for raster dtype {dtype}: "
                    f"{formatted}"
                )
        return np.asarray(values, dtype=numpy_dtype)

    def _write_parquet_frames(
        self,
        frames: Iterator[gpd.GeoDataFrame],
        output_path: Path,
        bounds: rasterio.coords.BoundingBox,
        *,
        target_exists: bool,
    ) -> bool:
        writer: pq.ParquetWriter | None = None
        try:
            with TemporaryDirectory(
                prefix="polygon-batches-",
                dir=output_path.parent,
            ) as temporary_directory:
                batch_path = Path(temporary_directory) / "batch.parquet"
                for frame in frames:
                    if writer is None and target_exists and not self.overwrite:
                        raise FileExistsError(
                            f"Output file already exists: {output_path.name}"
                        )
                    frame.to_parquet(
                        batch_path,
                        engine="pyarrow",
                        compression="zstd",
                        write_covering_bbox=True,
                        row_group_size=self.row_group_size,
                        index=False,
                    )
                    table = pq.read_table(batch_path)
                    if writer is None:
                        schema = set_dataset_bbox(
                            table.schema,
                            (bounds.left, bounds.bottom, bounds.right, bounds.top),
                        )
                        table = table.cast(schema)
                        writer = pq.ParquetWriter(
                            output_path,
                            schema,
                            compression="zstd",
                        )
                    writer.write_table(
                        table,
                        row_group_size=self.row_group_size,
                    )
        finally:
            if writer is not None:
                writer.close()
        return writer is not None

    def _write_gpkg_frames(
        self,
        frames: Iterator[gpd.GeoDataFrame],
        output_path: Path,
        layer_name: str,
        *,
        target_exists: bool,
    ) -> bool:
        wrote_frame = False
        for frame in frames:
            if (
                not wrote_frame
                and target_exists
                and not self.overwrite
                and not self.append
            ):
                raise FileExistsError(
                    f"GeoPackage layer already exists in {output_path}: "
                    f"{layer_name}"
                )
            frame.to_file(
                output_path,
                layer=layer_name,
                driver="GPKG",
                mode="a" if wrote_frame or (target_exists and self.append) else "w",
                index=False,
            )
            wrote_frame = True
        return wrote_frame
