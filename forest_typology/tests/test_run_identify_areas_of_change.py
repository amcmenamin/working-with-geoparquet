import csv
from pathlib import Path

import pytest

from src.forest_typology.run_identify_areas_of_change import main, pair_vrts
from test_identify_areas_of_change import (
    YEAR1_WINNERS,
    YEAR2_WINNERS,
    _write_year,
)


TILES = ("raster_59G_20_11_12", "raster_59G_20_11_13")


def _folders(tmp_path: Path) -> tuple[Path, Path]:
    year1, year2 = tmp_path / "2017", tmp_path / "2025"
    for tile in TILES:
        _write_year(year1, YEAR1_WINNERS, name=tile)
        _write_year(year2, YEAR2_WINNERS, name=tile)
    _write_year(year1, YEAR1_WINNERS, name="raster_59G_20_1_1")  # 2017 only
    return year1, year2


def _args(year1: Path, year2: Path, output: Path, *extra: str) -> list[str]:
    return [
        "--year1-folder", str(year1),
        "--year2-folder", str(year2),
        "--year1", "2017",
        "--year2", "2025",
        "--output-folder", str(output),
        *extra,
    ]


def test_pair_vrts_matches_by_name(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)

    pairs, only1, only2 = pair_vrts(year1, year2)

    assert [(a.name, b.parent) for a, b in pairs] == [
        (f"{tile}.vrt", year2) for tile in TILES
    ]
    assert [path.name for path in only1] == ["raster_59G_20_1_1.vrt"]
    assert only2 == []
    assert len(pair_vrts(year1, year2, "*_13.vrt")[0]) == 1


def test_main_processes_every_pair_and_combines_csvs(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    output = tmp_path / "out"

    assert main(_args(year1, year2, output)) == 0

    for tile in TILES:
        assert (output / f"{tile}_plantation_forest_change_2017_2025.tif").is_file()
        assert (output / f"{tile}_plantation_forest_transition_2017_2025.tif").is_file()
    assert not list(output.glob("raster_59G_20_1_1*"))
    combined = output / "all_tiles_plantation_forest_transitions_2017_2025.csv"
    with combined.open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert [(row["tile"], row["code"]) for row in rows] == [
        (tile, code) for tile in TILES for code in ("13", "53", "34")
    ]
    log = (output / "identify_areas_of_change_2017_2025.log").read_text(
        encoding="utf-8"
    )
    assert "No 2025 VRT for raster_59G_20_1_1.vrt" in log
    assert "53 other_land -> plantation_forest: 2 cells" in log
    assert "Tiles processed: 2, skipped: 0, failed: 0" in log


def test_main_skips_finished_tiles_unless_overwrite(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    output = tmp_path / "out"
    log = output / "identify_areas_of_change_2017_2025.log"

    main(_args(year1, year2, output))
    assert main(_args(year1, year2, output)) == 0
    assert "Tiles processed: 0, skipped: 2, failed: 0" in log.read_text(
        encoding="utf-8"
    )
    combined = output / "all_tiles_plantation_forest_transitions_2017_2025.csv"
    assert len(combined.read_text(encoding="utf-8").splitlines()) == 7

    assert main(_args(year1, year2, output, "--overwrite")) == 0
    assert "Tiles processed: 2, skipped: 0, failed: 0" in log.read_text(
        encoding="utf-8"
    )


def test_main_reports_failed_tiles_and_continues(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    (year2 / f"{TILES[0]}.vrt").write_text("not a vrt", encoding="utf-8")
    output = tmp_path / "out"

    assert main(_args(year1, year2, output)) == 1

    log = (output / "identify_areas_of_change_2017_2025.log").read_text(
        encoding="utf-8"
    )
    assert f"{TILES[0]}: failed" in log
    assert "Tiles processed: 1, skipped: 0, failed: 1" in log


def test_main_rejects_unknown_layer(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)

    with pytest.raises(SystemExit):
        main(_args(year1, year2, tmp_path / "out", "--layer", "missing"))
