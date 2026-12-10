from pathlib import Path

import numpy as np
import pytest
import rasterio

from src.raster.classify_vrt_bands import classify_vrt_bands
from src.raster.create_single_tiff_vrt import create_vrt


def _write_seven_band_vrt(tmp_path: Path) -> Path:
    source = tmp_path / "scores.tif"
    values = np.full((7, 2, 3), 10, dtype=np.uint8)
    values[0, 0, 0] = 200
    values[3, 0, 1] = 220
    values[2, 0, 2] = 250
    values[1, 0, 2] = 150
    values[:, 1, 0] = 99
    values[:, 1, 1] = 255
    values[5, 1, 2] = 255

    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=2,
        width=3,
        count=7,
        dtype=values.dtype,
    ) as dataset:
        dataset.write(values)
    return create_vrt(source)


def test_classify_vrt_bands_uses_original_band_numbers(
    tmp_path: Path,
) -> None:
    source = _write_seven_band_vrt(tmp_path)

    result = classify_vrt_bands(
        source,
        [1, 2, 4, 5, 6, 7],
        minimum_confidence=100,
    )

    assert result.output_path == tmp_path / "scores-class.tif"
    with rasterio.open(result.output_path) as dataset:
        assert dataset.count == 1
        assert dataset.dtypes == ("uint8",)
        assert dataset.nodata == 255
        np.testing.assert_array_equal(
            dataset.read(1),
            np.array(
                [
                    [1, 4, 2],
                    [0, 255, 255],
                ],
                dtype=np.uint8,
            ),
        )


def test_classify_vrt_bands_rejects_unavailable_band(tmp_path: Path) -> None:
    source = _write_seven_band_vrt(tmp_path)

    with pytest.raises(ValueError, match="exceed the VRT's 7 bands"):
        classify_vrt_bands(source, [1, 8])


def test_main_returns_error_for_missing_vrt(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.raster.classify_vrt_bands import main

    assert main([str(tmp_path / "missing.vrt"), "--bands", "1", "2"]) == 1
    assert "VRT file not found" in capsys.readouterr().err
