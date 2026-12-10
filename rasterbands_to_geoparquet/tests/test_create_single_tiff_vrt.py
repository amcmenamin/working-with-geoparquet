from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.raster.create_single_tiff_vrt import create_vrt


def test_create_vrt_preserves_each_source_band(tmp_path: Path) -> None:
    source = tmp_path / "source.tiff"
    values = np.array(
        [
            [[1, 2], [3, 4]],
            [[10, 20], [30, 40]],
            [[100, 110], [120, 130]],
        ],
        dtype=np.uint8,
    )
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=3,
        dtype=values.dtype,
        transform=from_origin(100, 200, 10, 10),
    ) as dataset:
        dataset.write(values)

    output = create_vrt(source)

    assert output == source.with_suffix(".vrt")
    with rasterio.open(output) as dataset:
        assert dataset.count == 3
        np.testing.assert_array_equal(dataset.read(), values)

    with pytest.raises(FileExistsError, match="Output file already exists"):
        create_vrt(source)


def test_create_vrt_from_https_source_requires_local_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = (
        "https://data.source.coop/epoch/forest-typology-2020/"
        "v2_beta/2017/60H/raster_60H_20_1_9.tif"
    )
    output = tmp_path / "nested" / "raster_60H_20_1_9.vrt"
    copied_source: str | Path | None = None

    def fake_copy_raster(
        source_path: str | Path,
        destination_path: str | Path,
        *,
        driver: str,
        strict: bool,
    ) -> None:
        nonlocal copied_source
        copied_source = source_path
        assert driver == "VRT"
        assert strict is True
        Path(destination_path).write_text("<VRTDataset />", encoding="utf-8")

    monkeypatch.setattr(
        "src.raster.create_single_tiff_vrt.copy_raster",
        fake_copy_raster,
    )

    result = create_vrt(source, output)

    assert result == output
    assert copied_source == source
    assert output.read_text(encoding="utf-8") == "<VRTDataset />"

    with pytest.raises(ValueError, match="output path is required"):
        create_vrt(source)


def test_main_returns_error_for_missing_source(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.raster.create_single_tiff_vrt import main

    assert main([str(tmp_path / "missing.tif")]) == 1
    assert "TIFF file not found" in capsys.readouterr().err
