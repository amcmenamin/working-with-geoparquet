import csv
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

import src.forest_typology.run_identify_areas_of_change as run
from src.forest_typology.run_identify_areas_of_change import (
    TilePair,
    load_area_of_interest,
    main,
    pairs_from_catalog,
    pairs_from_folders,
    select_intersecting,
)
from test_identify_areas_of_change import (
    YEAR1_WINNERS,
    YEAR2_WINNERS,
    _write_year,
)


TILES = ("raster_59G_20_11_12", "raster_59G_20_11_13")
UTM59S = "+proj=utm +zone=59 +south +datum=WGS84 +units=m +no_defs"


def _folders(tmp_path: Path, crs: str | None = None) -> tuple[Path, Path]:
    year1, year2 = tmp_path / "2017", tmp_path / "2025"
    for tile in TILES:
        _write_year(year1, YEAR1_WINNERS, name=tile, crs=crs)
        _write_year(year2, YEAR2_WINNERS, name=tile, crs=crs)
    _write_year(year1, YEAR1_WINNERS, name="raster_59G_20_1_1", crs=crs)  # 2017 only
    return year1, year2


def _args(output: Path, *extra: str, year1: Path | None = None, year2: Path | None = None) -> list[str]:
    folders = ["--year1-folder", str(year1), "--year2-folder", str(year2)] if year1 else []
    return [
        *folders,
        "--year1", "2017",
        "--year2", "2025",
        "--output-folder", str(output),
        *extra,
    ]


def _asset(href: str, x: float = 550880.0) -> dict:
    return {
        "data": {
            "href": href,
            "proj:code": "EPSG:32759",
            "proj:shape": [2, 4],
            "proj:transform": [10.0, 0.0, x, 0.0, 10.0, 5175200.0],
        }
    }


def _catalog(tmp_path: Path, items: list[tuple[int, str, str, object]], name="items.parquet") -> Path:
    """Write a STAC-like catalog; items are (year, tile, href, footprint)."""
    frame = gpd.GeoDataFrame(
        {
            "forty:year": [year for year, *_ in items],
            "forty:tile_id": [tile for _, tile, *_ in items],
            "assets": [
                href if isinstance(href, dict) else _asset(href)
                for _, _, href, _ in items
            ],
        },
        geometry=[footprint for *_, footprint in items],
        crs="OGC:CRS84",
    )
    path = tmp_path / name
    frame.to_parquet(path)
    return path


def _local_catalog(tmp_path: Path) -> Path:
    """Catalog whose hrefs are the local test VRTs, with footprints near NZ."""
    year1, year2 = _folders(tmp_path)
    items = []
    for offset, tile in enumerate(TILES):
        footprint = box(171 + offset, -44, 171.9 + offset, -43)
        items.append((2017, tile, str(year1 / f"{tile}.vrt"), footprint))
        items.append((2025, tile, str(year2 / f"{tile}.vrt"), footprint))
    items.append((2021, TILES[0], str(year1 / f"{TILES[0]}.vrt"), box(171, -44, 172, -43)))
    return _catalog(tmp_path, items)


# ---------- folders ----------

def test_pairs_from_folders_matches_by_name(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)

    tiles = pairs_from_folders(year1, year2)

    assert [(p.tile, Path(p.year2_source).parent) for p in tiles.pairs] == [
        (tile, year2) for tile in TILES
    ]
    assert tiles.only_year1 == ["raster_59G_20_1_1"]
    assert tiles.only_year2 == []
    assert len(pairs_from_folders(year1, year2, "*_13").pairs) == 1
    assert len(pairs_from_folders(year1, year2, "*_13.vrt").pairs) == 1


def test_main_processes_every_folder_pair_and_combines_csvs(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    output = tmp_path / "out"

    assert main(_args(output, year1=year1, year2=year2)) == 0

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
    log = (output / "identify_areas_of_change_2017_2025.log").read_text(encoding="utf-8")
    assert "No 2025 source for raster_59G_20_1_1" in log
    assert "53 other_land -> plantation_forest: 2 cells" in log
    assert "Tiles processed: 2, skipped: 0, failed: 0" in log


def test_main_skips_finished_tiles_unless_overwrite(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    output = tmp_path / "out"
    log = output / "identify_areas_of_change_2017_2025.log"

    main(_args(output, year1=year1, year2=year2))
    assert main(_args(output, year1=year1, year2=year2)) == 0
    assert "Tiles processed: 0, skipped: 2, failed: 0" in log.read_text(encoding="utf-8")
    combined = output / "all_tiles_plantation_forest_transitions_2017_2025.csv"
    assert len(combined.read_text(encoding="utf-8").splitlines()) == 7

    assert main(_args(output, "--overwrite", year1=year1, year2=year2)) == 0
    assert "Tiles processed: 2, skipped: 0, failed: 0" in log.read_text(encoding="utf-8")


def test_main_reports_failed_tiles_and_continues(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    (year2 / f"{TILES[0]}.vrt").write_text("not a vrt", encoding="utf-8")
    output = tmp_path / "out"

    assert main(_args(output, year1=year1, year2=year2)) == 1

    log = (output / "identify_areas_of_change_2017_2025.log").read_text(encoding="utf-8")
    assert f"{TILES[0]}: failed" in log
    assert "Tiles processed: 1, skipped: 0, failed: 1" in log


def test_main_rejects_bad_arguments(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path)
    output = tmp_path / "out"

    with pytest.raises(SystemExit):
        main(_args(output, "--layer", "missing", year1=year1, year2=year2))
    with pytest.raises(SystemExit):
        main(_args(output, "--year1-folder", str(year1)))  # no year 2 folder
    with pytest.raises(SystemExit):
        main(_args(output, "--catalog-path", "x.parquet", year1=year1, year2=year2))


# ---------- catalog ----------

def test_pairs_from_catalog_pairs_tiles_with_footprints(tmp_path: Path) -> None:
    footprint = box(171, -44, 172, -43)
    url = "https://data.source.coop/v2_beta/{}/59G/{}.tif"
    path = _catalog(
        tmp_path,
        [
            (2017, "raster_59G_20_11_12", url.format(2017, "raster_59G_20_11_12"), footprint),
            (2025, "raster_59G_20_11_12", url.format(2025, "raster_59G_20_11_12"), footprint),
            (2017, "raster_59G_20_11_13", url.format(2017, "raster_59G_20_11_13"), footprint),
            (2021, "raster_59G_20_11_12", url.format(2021, "raster_59G_20_11_12"), footprint),
        ],
    )

    tiles = pairs_from_catalog(path, 2017, 2025)

    assert [(p.tile, p.year1_source, p.year2_source) for p in tiles.pairs] == [
        (
            "raster_59G_20_11_12",
            url.format(2017, "raster_59G_20_11_12"),
            url.format(2025, "raster_59G_20_11_12"),
        )
    ]
    assert tiles.pairs[0].footprint.equals(footprint)
    assert tiles.pairs[0].grid_mismatch is None
    assert tiles.only_year1 == ["raster_59G_20_11_13"]
    assert pairs_from_catalog(path, 2017, 2025, pattern="*_13").pairs == []
    with pytest.raises(ValueError, match="Available years: 2017, 2021, 2025"):
        pairs_from_catalog(path, 2017, 2019)


def test_pairs_from_catalog_flags_grid_mismatch(tmp_path: Path) -> None:
    footprint = box(171, -44, 172, -43)
    path = _catalog(
        tmp_path,
        [
            (2017, "t", _asset("https://data.source.coop/a.tif"), footprint),
            (2025, "t", _asset("https://data.source.coop/b.tif", x=550890.0), footprint),
        ],
    )

    (pair,) = pairs_from_catalog(path, 2017, 2025).pairs

    assert "catalog grids differ" in pair.grid_mismatch


def test_main_reads_catalog_and_filters_by_bbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = _local_catalog(tmp_path)
    monkeypatch.setattr(run, "validate_references", lambda *args, **kwargs: None)
    output = tmp_path / "out"

    assert main(_args(output, "--catalog-path", str(catalog), "--bbox", "171.2", "-43.8", "171.5", "-43.2")) == 0

    assert (output / f"{TILES[0]}_plantation_forest_change_2017_2025.tif").is_file()
    assert not list(output.glob(f"{TILES[1]}*"))
    log = (output / "identify_areas_of_change_2017_2025.log").read_text(encoding="utf-8")
    assert "Tile pairs intersecting it: 1 of 2" in log


def test_main_catalog_checks_hosts(tmp_path: Path) -> None:
    catalog = _local_catalog(tmp_path)  # local paths are not allowed hosts

    with pytest.raises(SystemExit):
        main(_args(tmp_path / "out", "--catalog-path", str(catalog)))


# ---------- area of interest ----------

def test_load_area_of_interest_from_bbox_and_file(tmp_path: Path) -> None:
    assert load_area_of_interest([171, -44, 172, -43]).bounds == (171, -44, 172, -43)
    with pytest.raises(ValueError, match="MINX MINY MAXX MAXY"):
        load_area_of_interest([172, -44, 171, -43])

    aoi = tmp_path / "aoi.gpkg"
    gpd.GeoDataFrame(geometry=[box(171, -44, 172, -43)], crs="OGC:CRS84").to_file(aoi)
    assert load_area_of_interest(aoi_path=aoi).bounds == pytest.approx((171, -44, 172, -43))


def test_select_intersecting_uses_footprints_or_reads_them(tmp_path: Path) -> None:
    year1, year2 = _folders(tmp_path, crs=UTM59S)
    folder_pairs = pairs_from_folders(year1, year2).pairs
    area = box(171.6, -43.6, 171.7, -43.5)  # contains the 40 x 20 m test tiles

    assert [p.tile for p in select_intersecting(folder_pairs, area)] == list(TILES)
    assert select_intersecting(folder_pairs, box(170, -44, 170.5, -43.5)) == []

    known = [TilePair("a", "x", "y", box(0, 0, 1, 1)), TilePair("b", "x", "y", box(5, 5, 6, 6))]
    assert [p.tile for p in select_intersecting(known, box(0.5, 0.5, 2, 2))] == ["a"]
