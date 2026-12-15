from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from shapely.geometry import Polygon, box

from utils.vegetation_to_raster import (
    CLASSES,
    main,
    output_path,
    read_tile_grids,
    read_vegetation,
)

UTM = "EPSG:32760"
# A 6 x 4 cell, 10 m grid that runs south to north, like the ForTy tiles.
WIDTH, HEIGHT = 6, 4
LEFT, SOUTH = 329600.0, 5970880.0
TRANSFORM = [10.0, 0.0, LEFT, 0.0, 10.0, SOUTH]
TO_GEOGRAPHIC = Transformer.from_crs(UTM, "EPSG:4167", always_xy=True)
TO_WGS84 = Transformer.from_crs(UTM, "EPSG:4326", always_xy=True)


def _geographic(transformer: Transformer, *corners: tuple[float, float]) -> Polygon:
    return Polygon([transformer.transform(x, y) for x, y in corners])


def _cells(col0: int, row0: int, col1: int, row1: int) -> Polygon:
    """Cells [col0, col1) x [row0, row1) as an EPSG:4167 polygon (row 0 south)."""
    x0, x1 = LEFT + 10 * col0, LEFT + 10 * col1
    y0, y1 = SOUTH + 10 * row0, SOUTH + 10 * row1
    return _geographic(TO_GEOGRAPHIC, (x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _catalog(tmp_path: Path) -> Path:
    footprint = _geographic(
        TO_WGS84,
        (LEFT, SOUTH),
        (LEFT + 10 * WIDTH, SOUTH),
        (LEFT + 10 * WIDTH, SOUTH + 10 * HEIGHT),
        (LEFT, SOUTH + 10 * HEIGHT),
    )
    assets = {
        "data": {
            "href": "https://example.com/raster_60H_test.tif",
            "proj:code": UTM,
            "proj:shape": [HEIGHT, WIDTH],
            "proj:transform": TRANSFORM,
        }
    }
    rows = [
        {"forty:year": year, "forty:tile_id": tile, "assets": assets, "geometry": geometry}
        for year in (2024, 2025)
        for tile, geometry in (
            ("raster_60H_test", footprint),
            ("raster_60H_far", box(170.0, -45.0, 170.1, -44.9)),
        )
    ]
    path = tmp_path / "items.parquet"
    gpd.GeoDataFrame(rows, crs="EPSG:4326").to_parquet(path)
    return path


def _vegetation(tmp_path: Path) -> Path:
    frame = gpd.GeoDataFrame(
        {
            "type": ["exotic", "exotic", "native", "scrub", "native"],
            "subtype": ["coniferous", "non-coniferous", None, None, "other"],
        },
        geometry=[
            _cells(0, 0, 2, 2),  # south-west 2 x 2
            _cells(4, 2, 6, 4),  # north-east 2 x 2
            _cells(0, 3, 6, 4),  # northern row
            _cells(0, 0, 6, 4),  # scrub: ignored
            _cells(2, 0, 4, 1),  # native with a subtype: ignored
        ],
        crs="EPSG:4167",
    )
    path = tmp_path / "topographic-data.gpkg"
    frame.to_file(path, layer="vegetation", driver="GPKG")
    return path


def _arguments(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--output-folder", str(tmp_path / "out"),
        "--gpkg-path", str(_vegetation(tmp_path)),
        "--catalog-path", str(_catalog(tmp_path)),
        "--tile-pattern", "raster_60H_test",
        *extra,
    ]


def test_read_tile_grids_uses_the_latest_year_and_the_pattern(tmp_path: Path) -> None:
    year, grids = read_tile_grids(_catalog(tmp_path), pattern="*_test")

    assert year == 2025
    assert [grid.tile for grid in grids] == ["raster_60H_test"]
    assert grids[0].transform.e == 10.0
    assert (grids[0].height, grids[0].width) == (HEIGHT, WIDTH)


def test_read_tile_grids_rejects_a_missing_year(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Available years: 2024, 2025"):
        read_tile_grids(_catalog(tmp_path), year=2019)


def test_read_vegetation_keeps_only_the_three_classes(tmp_path: Path) -> None:
    frame = read_vegetation(_vegetation(tmp_path))

    assert sorted(frame["code"]) == [1, 2, 3]


def test_main_writes_one_raster_per_class_on_the_catalog_grid(tmp_path: Path) -> None:
    assert main(_arguments(tmp_path)) == 0

    expected = {item.name: np.zeros((HEIGHT, WIDTH), dtype=np.uint8) for item in CLASSES}
    expected["exotic_coniferous"][0:2, 0:2] = 1  # rows count north from the south
    expected["exotic_non_coniferous"][2:4, 4:6] = 1
    expected["native"][3, :] = 1
    for item in CLASSES:
        path = output_path(tmp_path / "out", "raster_60H_test", item.name)
        assert path == tmp_path / "out" / item.name / f"raster_60H_test_{item.name}.tif"
        with rasterio.open(path) as dataset:
            assert dataset.count == 1
            assert dataset.crs.to_epsg() == 32760
            assert list(dataset.transform)[:6] == TRANSFORM
            assert dataset.shape == (HEIGHT, WIDTH)
            assert dataset.descriptions == (item.name,)
            assert dataset.nodata == 0
            assert dataset.tags()["type"] == item.type
            assert dataset.tags()["subtype"] == (item.subtype or "NULL")
            np.testing.assert_array_equal(dataset.read(1), expected[item.name])

    summary = (tmp_path / "out" / "vegetation_to_raster_summary.csv").read_text()
    assert "raster_60H_test,written,0.04,0.04,0.06" in summary
    assert "raster_60H_far" not in summary


def test_main_keeps_existing_rasters_unless_overwrite(tmp_path: Path) -> None:
    arguments = _arguments(tmp_path)
    assert main(arguments) == 0
    path = output_path(tmp_path / "out", "raster_60H_test", "native")
    first = path.stat().st_mtime_ns

    assert main(arguments) == 0
    assert path.stat().st_mtime_ns == first
    summary = (tmp_path / "out" / "vegetation_to_raster_summary.csv").read_text()
    assert "raster_60H_test,kept,0.04,0.04,0.06" in summary

    assert main([*arguments, "--overwrite"]) == 0
    assert path.stat().st_mtime_ns != first


def test_main_rewrites_a_tile_missing_one_class(tmp_path: Path) -> None:
    arguments = _arguments(tmp_path)
    assert main(arguments) == 0
    missing = output_path(tmp_path / "out", "raster_60H_test", "exotic_non_coniferous")
    missing.unlink()

    assert main(arguments) == 0
    assert missing.exists()
    summary = (tmp_path / "out" / "vegetation_to_raster_summary.csv").read_text()
    assert "raster_60H_test,written,0.04,0.04,0.06" in summary


def test_main_bbox_selects_tiles(tmp_path: Path) -> None:
    arguments = [
        "--output-folder", str(tmp_path / "out"),
        "--gpkg-path", str(_vegetation(tmp_path)),
        "--catalog-path", str(_catalog(tmp_path)),
        "--bbox", "169.9", "-45.1", "170.2", "-44.8",
    ]
    assert main(arguments) == 0

    assert output_path(tmp_path / "out", "raster_60H_far", "native").exists()
    assert not output_path(tmp_path / "out", "raster_60H_test", "native").exists()
