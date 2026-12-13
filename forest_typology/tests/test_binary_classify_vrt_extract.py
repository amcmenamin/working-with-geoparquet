from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pytest import MonkeyPatch
from rasterio.shutil import copy as copy_raster
from rasterio.transform import from_origin

from utils.binary_classify_vrt_extract import classify_and_extract, main


def _create_multiband_vrt(tmp_path: Path) -> Path:
    source = tmp_path / "source.tif"
    values = np.full((7, 3, 3), 100, dtype=np.uint8)
    values[5] = np.array(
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
        count=7,
        dtype=values.dtype,
        nodata=255,
        crs="EPSG:2193",
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(values)

    vrt = tmp_path / "source.vrt"
    copy_raster(source, vrt, driver="VRT")
    return vrt


def test_classifies_selected_vrt_band(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.delenv("PROJ_LIB", raising=False)
    source = _create_multiband_vrt(tmp_path)

    result = classify_and_extract(source, output_format="both")

    assert result.band == 6
    assert result.selected_cell_count == 4
    assert result.polygon_count == 2
    assert result.output_paths == (
        tmp_path / "source_band_6.parquet",
        tmp_path / "source_band_6.gpkg",
    )
    parquet = gpd.read_parquet(result.output_paths[0])
    geopackage = gpd.read_file(result.output_paths[1], layer="source_band_6")
    for frame in (parquet, geopackage):
        assert frame["class_value"].tolist() == [1, 1]
        assert sorted(frame.geometry.area.tolist()) == [100.0, 300.0]
        assert frame.crs.to_epsg() == 2193


def test_rejects_band_outside_vrt(
    tmp_path: Path,
) -> None:
    source = _create_multiband_vrt(tmp_path)

    with pytest.raises(ValueError, match=r"Band 8.*contains 7 band"):
        classify_and_extract(source, band=8)


def test_main_prints_vrt_and_band(
    tmp_path: Path,
    capsys,
) -> None:
    source = _create_multiband_vrt(tmp_path)

    assert main([str(source), "--output-format", "geoparquet"]) == 0

    output = capsys.readouterr().out
    assert "Arguments used:" in output
    assert f"  vrt: {source}" in output
    assert "  band: 6" in output
    assert "  threshold: 75" in output
    assert f"  output_folder: {tmp_path}" in output
    assert "  output_name: source_band_6" in output
    assert "  output_format: geoparquet" in output
    assert "  overwrite: False" in output
