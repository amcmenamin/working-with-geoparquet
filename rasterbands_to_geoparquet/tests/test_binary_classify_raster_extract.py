from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from pytest import MonkeyPatch
from rasterio.transform import from_origin

from utils.binary_classify_raster_extract import classify_and_extract, main


def test_classifies_and_exports_class_one_polygons(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.delenv("PROJ_LIB", raising=False)
    source = tmp_path / "band_6.tif"
    values = np.array(
        [
            [10, 10, 100],
            [10, 80, 80],
            [255, 75, 90],
        ],
        dtype=np.uint8,
    )
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=3,
        width=3,
        count=1,
        dtype=values.dtype,
        nodata=255,
        crs="EPSG:2193",
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(values, 1)

    monkeypatch.setenv("PROJ_LIB", str(tmp_path / "invalid-proj"))
    result = classify_and_extract(
        source,
        output_format="both",
    )
    monkeypatch.delenv("PROJ_LIB")

    assert result.selected_cell_count == 4
    assert result.polygon_count == 2
    assert result.output_paths == (
        tmp_path / "band_6.parquet",
        tmp_path / "band_6.gpkg",
    )
    parquet = gpd.read_parquet(result.output_paths[0])
    geopackage = gpd.read_file(result.output_paths[1], layer="band_6")
    for frame in (parquet, geopackage):
        assert frame["class_value"].tolist() == [1, 1]
        assert sorted(frame.geometry.area.tolist()) == [100.0, 300.0]
        assert frame.crs.to_epsg() == 2193


def test_main_prints_all_effective_arguments(
    tmp_path: Path,
    capsys,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.delenv("PROJ_LIB", raising=False)
    source = tmp_path / "source.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=1,
        width=1,
        count=1,
        dtype=np.uint8,
        crs="EPSG:2193",
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(np.array([[50]], dtype=np.uint8), 1)

    assert main([str(source), "--output-format", "geoparquet"]) == 0

    output = capsys.readouterr().out
    assert "Arguments used:" in output
    assert f"  tiff: {source}" in output
    assert "  threshold: 75" in output
    assert f"  output_folder: {tmp_path}" in output
    assert "  output_name: source" in output
    assert "  output_format: geoparquet" in output
    assert "  overwrite: False" in output
