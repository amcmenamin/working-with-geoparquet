import csv
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.forest_typology.classify_and_export_forest_typology import (
    DEFAULT_LAYERS_PATH,
    LayerExportConfig,
    load_layer_configs,
)
from src.forest_typology.identify_areas_of_change import (
    CHANGE_NODATA,
    TRANSITION_NODATA,
    ChangeSummary,
    identify_areas_of_change,
    layer_code,
    layer_code_lookup,
)
from src.raster.classify_vrt_bands import rasterio_options
from src.raster.create_single_tiff_vrt import create_vrt


LAYERS = load_layer_configs(DEFAULT_LAYERS_PATH)
CLASS_NAMES = {"plantation_forest": "Plantation forest"}

# Winning band per cell; 0 = every band below confidence; 255 = nodata.
# Layer codes: primary 1 (bands 1, 7), natural regen 2, plantation 3 (band 4),
# crops 4 (band 5), other land 5 (band 6).
YEAR1_WINNERS = np.array([[4, 4, 1, 1], [4, 0, 255, 6]], dtype=np.uint8)
YEAR2_WINNERS = np.array([[4, 5, 4, 1], [0, 4, 4, 4]], dtype=np.uint8)


def _write_year(
    folder: Path,
    winners: np.ndarray,
    transform=None,
    name: str = "raster_59G_20_11_12",
    crs: str | None = None,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    scores = np.full((7, *winners.shape), 10, dtype=np.uint8)
    for row, col in np.ndindex(winners.shape):
        winner = winners[row, col]
        if winner == 255:
            scores[:, row, col] = 255
        elif winner:
            scores[winner - 1, row, col] = 200
    source = folder / f"{name}.tif"
    with rasterio.Env(**rasterio_options()), rasterio.open(
        source,
        "w",
        driver="GTiff",
        height=winners.shape[0],
        width=winners.shape[1],
        count=7,
        dtype="uint8",
        crs=crs,
        transform=transform or from_origin(550880, 5175200, 10, 10),
    ) as dataset:
        dataset.write(scores)
    return create_vrt(source)


def _run(tmp_path: Path, **kwargs):
    year1 = _write_year(tmp_path / "2017", YEAR1_WINNERS)
    year2 = _write_year(tmp_path / "2025", kwargs.pop("year2", YEAR2_WINNERS))
    return identify_areas_of_change(
        year1,
        year2,
        2017,
        2025,
        tmp_path / "out",
        layer_configs=LAYERS,
        class_names=CLASS_NAMES,
        **kwargs,
    )


def test_change_is_year2_minus_year1_for_layer(tmp_path: Path) -> None:
    result = _run(tmp_path)

    assert result.change_path.name == (
        "raster_59G_20_11_12_plantation_forest_change_2017_2025.tif"
    )
    with rasterio.open(result.change_path) as change:
        assert change.dtypes == ("int8",)
        assert change.nodata == CHANGE_NODATA
        np.testing.assert_array_equal(
            change.read(1),
            [[0, -1, 1, 0], [CHANGE_NODATA, CHANGE_NODATA, CHANGE_NODATA, 1]],
        )
    assert result.summary == ChangeSummary(gained=2, lost=1, unchanged=2, nodata=3)


def test_transition_records_what_the_layer_became_and_came_from(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path)

    n = TRANSITION_NODATA
    with rasterio.open(result.transition_path) as transition:
        assert transition.dtypes == ("uint8",)
        np.testing.assert_array_equal(
            transition.read(1), [[0, 34, 13, 0], [n, n, n, 53]]
        )
        assert transition.tags()["layer_code_3"] == "plantation_forest"

    assert [(t.code, t.direction, t.from_layer, t.to_layer, t.cells)
            for t in result.transitions] == [
        (13, "gained", "primary_forest", "plantation_forest", 1),
        (34, "lost", "plantation_forest", "crops_agroforestry", 1),
        (53, "gained", "other_land", "plantation_forest", 1),
    ]
    with result.transitions_csv_path.open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert [row["code"] for row in rows] == ["13", "53", "34"]
    assert rows[2]["from_class_name"] == "Plantation forest"
    assert rows[2]["to_class_name"] == "crops_agroforestry"
    assert rows[2]["hectares"] == "0.01"


def test_intermediate_tiffs_only_written_when_requested(tmp_path: Path) -> None:
    result = _run(tmp_path / "default")
    assert result.intermediate_paths == ()
    assert sorted(p.suffix for p in (tmp_path / "default" / "out").iterdir()) == [
        ".csv",
        ".tif",
        ".tif",
    ]

    kept = _run(tmp_path / "kept", keep_intermediate=True)
    class_2017, _, mask_2017, _ = kept.intermediate_paths
    with rasterio.open(class_2017) as dataset:
        np.testing.assert_array_equal(dataset.read(1), YEAR1_WINNERS)
    with rasterio.open(mask_2017) as dataset:
        np.testing.assert_array_equal(dataset.read(1), [[1, 1, 0, 0], [1, 255, 255, 0]])


def test_rejects_rasters_on_different_grids(tmp_path: Path) -> None:
    year1 = _write_year(tmp_path / "2017", YEAR1_WINNERS)
    year2 = _write_year(
        tmp_path / "2025",
        YEAR2_WINNERS,
        transform=from_origin(550890, 5175200, 10, 10),
    )

    with pytest.raises(ValueError, match="transform"):
        identify_areas_of_change(
            year1, year2, 2017, 2025, tmp_path / "out", layer_configs=LAYERS
        )


def test_layer_lookup_rejects_bad_configs() -> None:
    with pytest.raises(ValueError, match="plantation_forest"):
        layer_code(LAYERS, "missing")
    duplicated = (*LAYERS, LayerExportConfig(name="again", values=(4.0,)))
    with pytest.raises(ValueError, match="more than one layer"):
        layer_code_lookup(duplicated)


def test_primary_forest_bands_are_scored_together(tmp_path: Path) -> None:
    # Mature 100 + regrowing 60 = 160 passes confidence 130 though neither
    # band does alone, so the cell is primary forest in 2017, not nodata.
    def write(folder: Path, scores: np.ndarray) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / "raster_59G_20_11_12.tif"
        with rasterio.open(
            source, "w", driver="GTiff", height=1, width=1, count=7,
            dtype="uint8", transform=from_origin(550880, 5175200, 10, 10),
        ) as dataset:
            dataset.write(scores.reshape(7, 1, 1))
        return create_vrt(source)

    split_primary = np.array([100, 10, 0, 10, 0, 70, 60], dtype=np.uint8)
    plantation = np.array([0, 0, 0, 250, 0, 0, 0], dtype=np.uint8)
    year1 = write(tmp_path / "2017", split_primary)
    year2 = write(tmp_path / "2025", plantation)

    result = identify_areas_of_change(
        year1, year2, 2017, 2025, tmp_path / "out", layer_configs=LAYERS
    )

    with rasterio.open(result.transition_path) as transition:
        assert transition.read(1).tolist() == [[13]]
