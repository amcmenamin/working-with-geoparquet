from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src import RasterPolygonizer
from src.raster.raster_polygonize_cli import main


@pytest.fixture(autouse=True)
def _ignore_external_proj_lib(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROJ_LIB", raising=False)


def _write_source(path: Path) -> None:
    values = np.array(
        [
            [[1, 1, 2], [1, 2, 2], [3, 3, 3]],
            [[5, 0, 5], [0, 5, 0], [5, 0, 5]],
            [[0, 0, 0], [0, 0, 0], [0, 0, 0]],
        ],
        dtype=np.uint8,
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=3,
        width=3,
        count=3,
        dtype=values.dtype,
        nodata=0,
        crs="EPSG:2193",
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(values)


def test_polygonizer_writes_merged_per_band_geoparquet(tmp_path: Path) -> None:
    source = tmp_path / "source.tif"
    _write_source(source)

    result = RasterPolygonizer(
        tmp_path / "polygons",
        row_group_size=2,
    ).polygonize(source)

    assert [path.name for path in result.output_paths] == [
        "source_band_1.parquet",
        "source_band_2.parquet",
    ]
    assert result.skipped_bands == (3,)
    first_band = gpd.read_parquet(result.output_paths[0])
    assert first_band["band"].tolist() == [1, 1, 1]
    assert sorted(first_band["value"].tolist()) == [1, 2, 3]
    assert sorted(first_band.geometry.area.tolist()) == [300.0, 300.0, 300.0]
    assert first_band.crs.to_epsg() == 2193

    second_band = gpd.read_parquet(result.output_paths[1])
    assert second_band["band"].tolist() == [2, 2, 2, 2, 2]
    assert second_band["value"].tolist() == [5, 5, 5, 5, 5]
    assert second_band.geometry.area.tolist() == [100.0] * 5

    assert not (tmp_path / "polygons" / "source_band_3.parquet").exists()


def test_polygonizer_requires_overwrite_for_existing_files(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.tif"
    _write_source(source)
    polygonizer = RasterPolygonizer(tmp_path / "polygons")
    polygonizer.polygonize(source)

    with pytest.raises(FileExistsError, match="Output file already exists"):
        polygonizer.polygonize(source)


def test_polygonizer_only_writes_selected_values(tmp_path: Path) -> None:
    source = tmp_path / "source.tif"
    _write_source(source)

    result = RasterPolygonizer(
        tmp_path / "selected",
        values=(1, 3),
    ).polygonize(source)

    first_band = gpd.read_parquet(result.output_paths[0])
    assert sorted(first_band["value"].tolist()) == [1, 3]
    assert first_band.geometry.area.tolist() == [300.0, 300.0]
    assert result.skipped_bands == (2, 3)
    assert not (tmp_path / "selected" / "source_band_2.parquet").exists()
    assert not (tmp_path / "selected" / "source_band_3.parquet").exists()


def test_polygonizer_adds_named_layers_to_geopackage(tmp_path: Path) -> None:
    source = tmp_path / "source.tif"
    _write_source(source)
    output = tmp_path / "polygons" / "classes.gpkg"

    first = RasterPolygonizer(
        output_format="gpkg",
        output_path=output,
        output_layer_name="first",
        row_group_size=2,
    ).polygonize(source)
    second = RasterPolygonizer(
        output_format="gpkg",
        output_path=output,
        output_layer_name="second",
    ).polygonize(source)

    assert first.output_paths == (output,)
    assert first.output_layers == (
        "first_band_1",
        "first_band_2",
    )
    assert first.skipped_bands == (3,)
    assert second.output_layers == (
        "second_band_1",
        "second_band_2",
    )
    assert second.skipped_bands == (3,)
    assert set(gpd.list_layers(output)["name"]) == {
        "first_band_1",
        "first_band_2",
        "second_band_1",
        "second_band_2",
    }
    first_band = gpd.read_file(output, layer="first_band_1")
    assert sorted(first_band["value"].tolist()) == [1, 2, 3]

    appended = RasterPolygonizer(
        output_format="gpkg",
        output_path=output,
        output_layer_name="first",
        append=True,
    ).polygonize(source)

    assert appended.output_layers == ("first_band_1", "first_band_2")
    appended_first_band = gpd.read_file(output, layer="first_band_1")
    assert sorted(appended_first_band["value"].tolist()) == [
        1,
        1,
        2,
        2,
        3,
        3,
    ]

    with pytest.raises(FileExistsError, match="GeoPackage layer already exists"):
        RasterPolygonizer(
            output_format="gpkg",
            output_path=output,
            output_layer_name="first",
        ).polygonize(source)


def test_polygonize_cli_writes_single_band_to_exact_layer_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "classes.tif"
    output_folder = tmp_path / "polygons"
    output = output_folder / "classes.gpkg"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="uint8",
        nodata=255,
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(
            np.array([[1, 1], [2, 255]], dtype=np.uint8),
            1,
        )

    exit_code = main(
        [
            "--input-path",
            str(source),
            "--output-format",
            "gpkg",
            "--output-path",
            str(output),
            "--output-layer-name",
            "forest_classes",
        ]
    )

    assert exit_code == 0
    assert gpd.list_layers(output)["name"].tolist() == ["forest_classes"]
    frame = gpd.read_file(output, layer="forest_classes")
    assert sorted(frame["value"].tolist()) == [1, 2]

    no_match_exit_code = main(
        [
            "--input-path",
            str(source),
            "--output-format",
            "gpkg",
            "--output-path",
            str(output),
            "--output-layer-name",
            "missing_class",
            "--values",
            "99",
        ]
    )

    assert no_match_exit_code == 0
    assert gpd.list_layers(output)["name"].tolist() == ["forest_classes"]
    assert "No records exported for band(s): 1" in capsys.readouterr().out
