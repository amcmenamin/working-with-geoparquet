import csv
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
from rasterio.transform import from_origin

from src.forest_typology.classify_and_export_forest_typology import (
    DEFAULT_LAYERS_PATH,
    load_layer_configs,
)
from src.forest_typology.identify_areas_of_change import identify_areas_of_change
from src.forest_typology.merge_change_polygons import (
    output_layers,
    find_tile_rasters,
    main,
    merge_change_polygons,
)
from test_identify_areas_of_change import YEAR1_WINNERS, YEAR2_WINNERS, _write_year


LAYERS = load_layer_configs(DEFAULT_LAYERS_PATH)
NAMES = output_layers("plantation_forest")
CHANGE_LAYER = NAMES.change
TRANSITION_LAYER = NAMES.transition
SUMMARY_LAYER = NAMES.summary
UTM59S = "+proj=utm +zone=59 +south +datum=WGS84 +units=m +no_defs"
CLASS_NAMES = {"plantation_forest": "Plantation forest", "other_land": "OtherLand"}


def _change_outputs(tmp_path: Path) -> Path:
    """Two side-by-side 4 x 2 tiles of change outputs in UTM zone 59S.

    Each tile: plantation gained from primary (13) and from other land (53)
    and lost to crops (34), one cell each.
    """
    output = tmp_path / "out"
    for column, tile in enumerate(("raster_59G_20_11_12", "raster_59G_20_11_13")):
        transform = from_origin(550880 + column * 40, 5175200, 10, 10)
        year1 = _write_year(tmp_path / "2017", YEAR1_WINNERS, transform, tile, UTM59S)
        year2 = _write_year(tmp_path / "2025", YEAR2_WINNERS, transform, tile, UTM59S)
        identify_areas_of_change(
            year1, year2, 2017, 2025, output, layer_configs=LAYERS, class_names=CLASS_NAMES
        )
    return output


def test_merge_writes_change_transition_and_summary(tmp_path: Path) -> None:
    folder = _change_outputs(tmp_path)

    result = merge_change_polygons(folder, 2017, 2025, class_names=CLASS_NAMES)

    assert result.output_path == folder / "forest_change_plantation_forest_2017_2025.gpkg"
    assert result.layers == NAMES
    assert CHANGE_LAYER == "forest_change_plantation_forest"
    assert TRANSITION_LAYER == "forest_transition_plantation_forest"
    assert SUMMARY_LAYER == "forest_transition_summary_plantation_forest"
    layers = dict(pyogrio.list_layers(result.output_path))
    assert layers == {CHANGE_LAYER: "Polygon", TRANSITION_LAYER: "Polygon", SUMMARY_LAYER: None}

    change = gpd.read_file(result.output_path, layer=CHANGE_LAYER)
    assert change.crs.to_epsg() == 2193
    assert sorted(change["direction"].unique()) == ["gained", "lost"]
    # gained cells: two per tile, 100 m2 each
    assert change.loc[change["value"] == 1, "area_ha"].sum() == pytest.approx(0.04, rel=0.01)

    transition = gpd.read_file(result.output_path, layer=TRANSITION_LAYER)
    row = transition[transition["value"] == 53].iloc[0]
    assert (row["direction"], row["from_layer"], row["to_layer"]) == (
        "gained", "other_land", "plantation_forest"
    )
    assert row["to_class_name"] == "Plantation forest"
    assert row["from_class_name"] == "OtherLand"

    summary = {row["code"]: row for row in result.summary}
    assert set(summary) == {13, 34, 53}
    assert summary[53]["tiles"] == 2
    assert summary[53]["tile_sum_cells"] == 2
    assert summary[53]["tile_sum_ha"] == pytest.approx(0.02)
    assert summary[53]["merged_ha"] == pytest.approx(summary[53]["tile_sum_true_ha"], abs=0.0005)
    with result.summary_csv_path.open(encoding="utf-8") as file:
        assert len(list(csv.DictReader(file))) == 3
    table = pyogrio.read_dataframe(result.output_path, layer=SUMMARY_LAYER)
    assert sorted(table["code"]) == [13, 34, 53]


def test_merge_joins_patches_across_tile_edges(tmp_path: Path) -> None:
    # Two adjacent tiles that are other land in 2017 and plantation in 2025
    # everywhere: one gained patch that crosses the tile edge.
    output = tmp_path / "out"
    other = np.full((2, 4), 6, dtype=np.uint8)
    planted = np.full((2, 4), 4, dtype=np.uint8)
    for column, tile in enumerate(("raster_59G_20_11_12", "raster_59G_20_11_13")):
        transform = from_origin(550880 + column * 40, 5175200, 10, 10)
        year1 = _write_year(tmp_path / "2017", other, transform, tile, UTM59S)
        year2 = _write_year(tmp_path / "2025", planted, transform, tile, UTM59S)
        identify_areas_of_change(year1, year2, 2017, 2025, output, layer_configs=LAYERS)

    result = merge_change_polygons(output, 2017, 2025)

    change = gpd.read_file(result.output_path, layer=CHANGE_LAYER)
    transition = gpd.read_file(result.output_path, layer=TRANSITION_LAYER)
    assert len(change) == 1 and len(transition) == 1
    assert change["area_ha"].iloc[0] == pytest.approx(0.16, rel=0.01)  # 16 cells
    assert transition["value"].iloc[0] == 53
    assert result.disagreement_ha == 0


def test_overlapping_tiles_are_counted_once(tmp_path: Path) -> None:
    output = tmp_path / "out"
    transform = from_origin(550880, 5175200, 10, 10)
    for tile in ("raster_59G_20_11_12", "raster_59G_20_11_13"):  # same footprint
        year1 = _write_year(tmp_path / "2017", YEAR1_WINNERS, transform, tile, UTM59S)
        year2 = _write_year(tmp_path / "2025", YEAR2_WINNERS, transform, tile, UTM59S)
        identify_areas_of_change(year1, year2, 2017, 2025, output, layer_configs=LAYERS)

    result = merge_change_polygons(output, 2017, 2025)

    summary = {row["code"]: row for row in result.summary}
    assert summary[53]["tile_sum_cells"] == 2
    assert summary[53]["merged_ha"] == pytest.approx(summary[53]["tile_sum_true_ha"] / 2, abs=0.0005)
    assert summary[53]["difference_ha"] < 0


def test_find_tile_rasters_needs_matching_outputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="No plantation_forest change rasters"):
        find_tile_rasters(tmp_path, "plantation_forest", 2017, 2025)
    folder = _change_outputs(tmp_path)
    assert [tile.tile for tile in find_tile_rasters(folder, "plantation_forest", 2017, 2025)] == [
        "raster_59G_20_11_12",
        "raster_59G_20_11_13",
    ]


def test_main_protects_existing_output(tmp_path: Path) -> None:
    folder = _change_outputs(tmp_path)
    args = ["--input-folder", str(folder), "--year1", "2017", "--year2", "2025"]

    assert main(args) == 0
    with pytest.raises(SystemExit):
        main(args)
    assert main([*args, "--overwrite"]) == 0
    log = (folder / "merge_change_polygons_plantation_forest_2017_2025.log").read_text(
        encoding="utf-8"
    )
    assert "Transitions, true area" in log


def test_missing_layer_error_names_the_runs_in_the_folder(tmp_path: Path) -> None:
    folder = _change_outputs(tmp_path)  # plantation_forest, 2017-2025

    with pytest.raises(ValueError, match="this folder has --layer plantation_forest --year1 2017 --year2 2025"):
        merge_change_polygons(folder, 2017, 2025, layer_name="primary_forest")
