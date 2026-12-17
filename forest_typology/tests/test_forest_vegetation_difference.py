import csv
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.shutil import copy as copy_raster
from rasterio.transform import Affine

from utils.forest_vegetation_difference import (
    BOTH,
    FOREST_ONLY,
    FORTY_NODATA,
    NODATA,
    VEGETATION_NO_FORTY,
    VEGETATION_ONLY,
    difference_path,
    forest_path,
    main,
    vegetation_path,
)
from utils.vegetation_to_raster import CLASSES, output_path

TILE = "raster_60H_20_1_1"
# A 3 x 3, 10 m grid that runs south to north, like the ForTy tiles.
PROFILE = {
    "driver": "GTiff",
    "height": 3,
    "width": 3,
    "dtype": "uint8",
    "crs": "EPSG:32760",
    "transform": Affine(10, 0, 500000, 0, 10, 5000000),
}
BAND_6 = np.array([[10, 75, 76], [255, 0, 200], [50, 100, 75]], dtype=np.uint8)
EXPECTED_FOREST = np.array([[1, 1, 0], [255, 1, 0], [1, 0, 1]], dtype=np.uint8)


def _vrt(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    values = np.full((7, 3, 3), 200, dtype=np.uint8)
    values[5] = BAND_6
    source = folder / f"{TILE}_source.tif"
    with rasterio.open(source, "w", count=7, nodata=255, **PROFILE) as dataset:
        dataset.write(values)
    vrt = folder / f"{TILE}.vrt"
    copy_raster(source, vrt, driver="VRT")
    return vrt


def _class_rasters(folder: Path, arrays: list[np.ndarray]) -> None:
    for item, array in zip(CLASSES, arrays, strict=True):
        path = output_path(folder, TILE, item.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(path, "w", count=1, nodata=0, **PROFILE) as dataset:
            dataset.write(array.astype(np.uint8), 1)


def _read(path: Path, nodata: int = NODATA) -> np.ndarray:
    with rasterio.open(path) as dataset:
        assert dataset.transform == PROFILE["transform"]
        assert dataset.nodata == nodata
        return dataset.read(1)


def _summary(path: Path) -> dict[str, str]:
    with path.open(newline="", encoding="utf-8") as handle:
        (row,) = list(csv.DictReader(handle))
    return row


@pytest.fixture(autouse=True)
def _no_proj_lib(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROJ_LIB", raising=False)


def test_three_steps(tmp_path: Path) -> None:
    vrts, forest, vegetation, difference = (
        tmp_path / name for name in ("vrts", "forest", "vegetation", "difference")
    )
    _vrt(vrts)
    _class_rasters(
        vegetation,
        [
            np.array([[1, 0, 0], [0, 0, 0], [0, 0, 0]]),
            np.array([[0, 0, 1], [0, 0, 0], [0, 0, 0]]),
            np.array([[1, 0, 0], [1, 0, 0], [0, 1, 0]]),
        ],
    )

    assert main(["forest", "--vrt-folder", str(vrts), "--output-folder", str(forest)]) == 0
    np.testing.assert_array_equal(_read(forest_path(forest, TILE), FORTY_NODATA), EXPECTED_FOREST)
    row = _summary(forest / "forest_summary.csv")
    assert row["forest_ha"] == "0.05"
    assert row["forty_nodata_ha"] == "0.01"

    assert main(["vegetation", "--vegetation-folder", str(vegetation)]) == 0
    np.testing.assert_array_equal(
        _read(vegetation_path(vegetation, TILE)),
        [[1, 0, 1], [1, 0, 0], [0, 1, 0]],
    )

    assert main([
        "compare",
        "--forest-folder", str(forest),
        "--vegetation-folder", str(vegetation),
        "--output-folder", str(difference),
    ]) == 0
    np.testing.assert_array_equal(
        _read(difference_path(difference, TILE)),
        [
            [BOTH, FOREST_ONLY, VEGETATION_ONLY],
            [VEGETATION_NO_FORTY, FOREST_ONLY, NODATA],
            [FOREST_ONLY, VEGETATION_ONLY, FOREST_ONLY],
        ],
    )
    row = _summary(difference / "difference_summary.csv")
    assert (
        row["forest_only_ha"],
        row["vegetation_only_ha"],
        row["both_ha"],
        row["vegetation_no_forty_ha"],
    ) == ("0.04", "0.02", "0.01", "0.01")


def test_existing_outputs_are_kept(tmp_path: Path) -> None:
    vrts, forest = tmp_path / "vrts", tmp_path / "forest"
    _vrt(vrts)
    arguments = ["forest", "--vrt-folder", str(vrts), "--output-folder", str(forest)]
    assert main(arguments) == 0
    written = forest_path(forest, TILE).stat().st_mtime_ns

    assert main(arguments) == 0
    assert forest_path(forest, TILE).stat().st_mtime_ns == written
    row = _summary(forest / "forest_summary.csv")
    assert (row["status"], row["forest_ha"], row["forty_nodata_ha"]) == (
        "kept", "0.05", "0.01",
    )


def test_compare_rejects_old_forest_rasters(tmp_path: Path) -> None:
    forest, vegetation = tmp_path / "forest", tmp_path / "vegetation"
    for path in (forest_path(forest, TILE), vegetation_path(vegetation, TILE)):
        path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(path, "w", count=1, nodata=0, **PROFILE) as dataset:
            dataset.write(np.ones((3, 3), dtype=np.uint8), 1)

    assert main([
        "compare",
        "--forest-folder", str(forest),
        "--vegetation-folder", str(vegetation),
        "--output-folder", str(tmp_path / "difference"),
    ]) == 1
