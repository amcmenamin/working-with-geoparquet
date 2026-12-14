import csv
from pathlib import Path

import pandas as pd
import pytest

from src.forest_typology.report_each_year_change import (
    MERGED,
    TILE_SUMS,
    combine_each_year,
    find_year_pair_folders,
    main,
)

TILE_FIELDS = ["tile", "code", "direction", "from_layer", "from_class_name",
               "to_layer", "to_class_name", "cells", "hectares"]
SUMMARY_FIELDS = ["code", "direction", "from_layer", "from_class_name", "to_layer",
                  "to_class_name", "tiles", "tile_sum_cells", "tile_sum_ha",
                  "tile_sum_true_ha", "merged_ha", "difference_ha"]
GAIN = (53, "gained", "other_land", "OtherLand", "plantation_forest", "Plantation forest")
LOSS = (35, "lost", "plantation_forest", "Plantation forest", "other_land", "OtherLand")

# (year1, year2): {tile: (gained ha, lost ha)}
PAIRS = {
    (2017, 2018): {"raster_a": (10.0, 30.0), "raster_b": (5.0, 0.0)},
    (2018, 2019): {"raster_a": (20.0, 5.0)},
}


def _write(path: Path, fields: list[str], rows: list[tuple]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(fields)
        writer.writerows(rows)


def _each_year(tmp_path: Path, merged: bool = True) -> Path:
    for (y1, y2), tiles in PAIRS.items():
        folder = tmp_path / f"change-{y1}-{y2}"
        folder.mkdir()
        rows = []
        for tile, (gained, lost) in tiles.items():
            if gained:
                rows.append((tile, *GAIN, int(gained * 100), gained))
            if lost:
                rows.append((tile, *LOSS, int(lost * 100), lost))
        _write(folder / f"all_tiles_plantation_forest_transitions_{y1}_{y2}.csv", TILE_FIELDS, rows)
        if merged:
            gained = sum(g for g, _ in tiles.values())
            lost = sum(l for _, l in tiles.values())
            # Merged areas a little smaller: some overlap counted once.
            _write(
                folder / f"forest_change_plantation_forest_{y1}_{y2}_summary.csv",
                SUMMARY_FIELDS,
                [(*GAIN, len(tiles), 0, gained, gained, gained - 1, -1),
                 (*LOSS, len(tiles), 0, lost, lost, lost - 1, -1)],
            )
    (tmp_path / "change-notes").mkdir()  # ignored: not change-<y1>-<y2>
    return tmp_path


def test_find_year_pair_folders_sorts_and_ignores_others(tmp_path: Path) -> None:
    _each_year(tmp_path)

    assert [f.pair for f in find_year_pair_folders(tmp_path)] == ["2017-2018", "2018-2019"]
    with pytest.raises(ValueError, match="No change-<year1>-<year2> folders"):
        find_year_pair_folders(tmp_path / "change-notes")


def test_combine_uses_merged_hectares(tmp_path: Path) -> None:
    tables = combine_each_year(_each_year(tmp_path))

    assert tables.basis == MERGED
    summary = tables.summary.set_index("pair")
    assert summary.loc["2017-2018", ["gained_ha", "lost_ha", "net_ha"]].tolist() == [14.0, 29.0, -15.0]
    assert summary.loc["2018-2019", ["gained_ha", "lost_ha", "net_ha"]].tolist() == [19.0, 4.0, 15.0]
    assert summary["cumulative_net_ha"].tolist() == [-15.0, 0.0]
    assert summary.loc["2017-2018", ["tile_sum_gained_ha", "tile_sum_lost_ha", "tiles"]].tolist() == [15.0, 30.0, 2]
    by_tile = tables.by_tile.set_index(["pair", "tile"])
    assert by_tile.loc[("2017-2018", "raster_b"), "lost_ha"] == 0
    assert len(tables.by_tile_transitions) == 5  # 3 rows in 2017-18, 2 in 2018-19


def test_combine_falls_back_to_tile_sums(tmp_path: Path) -> None:
    tables = combine_each_year(_each_year(tmp_path, merged=False))

    assert tables.basis == TILE_SUMS
    assert tables.summary["gained_ha"].tolist() == [15.0, 20.0]
    assert tables.summary["lost_ha"].tolist() == [30.0, 5.0]


def test_main_writes_tables_workbook_and_charts(tmp_path: Path) -> None:
    folder = _each_year(tmp_path)

    assert main(["--input-folder", str(folder), "--area-name", "Test"]) == 0

    stem = "plantation_forest_each_year_2017_2019"
    for name in ("summary", "transitions", "by_tile", "by_tile_transitions"):
        assert (folder / f"{stem}_{name}.csv").is_file()
    assert set(pd.ExcelFile(folder / f"{stem}.xlsx").sheet_names) == {
        "summary", "transitions", "by_tile", "by_tile_transitions"
    }
    for chart in ("gained_lost", "net", "cumulative_net", "by_tile"):
        assert (folder / f"{stem}_{chart}.png").stat().st_size > 10_000
    log = (folder / "report_each_year_change_plantation_forest.log").read_text(encoding="utf-8")
    assert "hectares: merged" in log
    assert "2017-2018: gained 14.00 ha, lost 29.00 ha, net -15.00 ha" in log


def test_main_no_charts_and_wrong_layer(tmp_path: Path) -> None:
    folder = _each_year(tmp_path)

    assert main(["--input-folder", str(folder), "--no-charts"]) == 0
    assert not list(folder.glob("*.png"))
    with pytest.raises(SystemExit):
        main(["--input-folder", str(folder), "--layer", "primary_forest"])
