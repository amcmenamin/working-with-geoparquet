from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

from src.vector.compare_polygons import GeoPackageComparer, main


def _write(path: Path, layer: str, geometries: list, *, crs: str = "EPSG:2193") -> None:
    gpd.GeoDataFrame(
        {"value": [1] * len(geometries), "geometry": geometries}, crs=crs
    ).to_file(path, layer=layer, driver="GPKG", mode="a" if path.exists() else "w")


def test_keeps_only_non_overlapping_parts_with_year_and_fid(tmp_path: Path) -> None:
    year1 = tmp_path / "2017.gpkg"
    year2 = tmp_path / "2025.gpkg"
    output = tmp_path / "change.gpkg"
    # Year 1: one square 0-100 and one standalone square far away.
    _write(year1, "primary_forest", [box(0, 0, 100, 100), box(500, 500, 510, 510)])
    # Year 2: shifted square 50-150 overlaps half of year 1's first square.
    _write(year2, "primary_forest", [box(50, 0, 150, 100)])

    result = GeoPackageComparer(
        year1_path=year1,
        year2_path=year2,
        output_path=output,
        year1_label="2017",
        year2_label="2025",
    ).compare()

    frame = gpd.read_file(output, layer="primary_forest")
    by_year = frame.groupby("year")["area_m2"].sum().to_dict()
    assert by_year == {"2017": pytest.approx(5000 + 100), "2025": pytest.approx(5000)}
    assert sorted(frame.loc[frame["year"] == "2017", "source_fid"]) == [1, 2]
    assert frame.loc[frame["year"] == "2025", "source_fid"].tolist() == [1]
    assert "value" in frame.columns
    # Nothing in the output overlaps.
    union_area = frame.geometry.union_all().area
    assert union_area == pytest.approx(frame.geometry.area.sum())
    layer = result.layers[0]
    assert (layer.year1_only_count, layer.year2_only_count) == (2, 1)


def test_min_area_drops_slivers(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    _write(year1, "forest", [box(0, 0, 100, 100)])
    _write(year2, "forest", [box(0, 0, 100, 99.5)])

    result = GeoPackageComparer(
        year1_path=year1, year2_path=year2, output_path=output,
        year1_label="2017", year2_label="2025", min_area=100,
    ).compare()

    assert len(gpd.read_file(output, layer="forest")) == 0
    assert result.layers[0].dropped_small_count == 1


def test_all_layers_mode_compares_shared_layers_only(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    _write(year1, "forest", [box(0, 0, 10, 10)])
    _write(year1, "only_2017", [box(0, 0, 10, 10)])
    _write(year2, "forest", [box(0, 0, 10, 10)])

    result = GeoPackageComparer(
        year1_path=year1, year2_path=year2, output_path=output,
        year1_label="2017", year2_label="2025",
    ).compare()

    assert [layer.layer for layer in result.layers] == ["forest"]
    assert gpd.list_layers(output)["name"].tolist() == ["forest"]
    assert len(gpd.read_file(output, layer="forest")) == 0


def test_geographic_inputs_are_compared_in_metres(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    square = gpd.GeoSeries([box(1_570_000, 5_180_000, 1_570_100, 5_180_100)], crs=2193)
    _write(year1, "forest", list(square.to_crs(4167)), crs="EPSG:4167")
    _write(year2, "forest", [], crs="EPSG:2193")

    GeoPackageComparer(
        year1_path=year1, year2_path=year2, output_path=output,
        year1_label="2017", year2_label="2025",
    ).compare()

    frame = gpd.read_file(output, layer="forest")
    assert frame.crs.to_epsg() == 4167
    assert frame["area_m2"].iloc[0] == pytest.approx(10_000, rel=1e-3)


def test_existing_layer_needs_overwrite(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    _write(year1, "forest", [box(0, 0, 10, 10)])
    _write(year2, "forest", [box(5, 0, 15, 10)])
    args = [
        "--year1-path", str(year1), "--year2-path", str(year2),
        "--year1", "2017", "--year2", "2025", "--output-path", str(output),
    ]

    assert main(args) == 0
    assert main(args) == 1
    assert main([*args, "--overwrite"]) == 0
    assert (tmp_path / "out_compare_polygons.log").is_file()


def test_main_accepts_working_crs_for_geographic_input(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    squares = gpd.GeoSeries(
        [box(1_570_000, 5_180_000, 1_570_100, 5_180_100),
         box(1_570_050, 5_180_000, 1_570_150, 5_180_100)],
        crs=2193,
    ).to_crs(4167)
    _write(year1, "forest", [squares.iloc[0]], crs="EPSG:4167")
    _write(year2, "forest", [squares.iloc[1]], crs="EPSG:4167")

    assert main([
        "--year1-path", str(year1), "--year2-path", str(year2),
        "--year1", "2017", "--year2", "2025", "--output-path", str(output),
        "--working-crs", "EPSG:2193",
    ]) == 0

    frame = gpd.read_file(output, layer="forest")
    assert frame.crs.to_epsg() == 4167
    assert sorted(frame["area_m2"]) == pytest.approx([5000, 5000], rel=1e-3)


def test_working_crs_must_be_metric(tmp_path: Path) -> None:
    year1 = tmp_path / "a.gpkg"
    year2 = tmp_path / "b.gpkg"
    output = tmp_path / "out.gpkg"
    _write(year1, "forest", [box(172, -41, 172.001, -40.999)], crs="EPSG:4167")
    _write(year2, "forest", [box(172, -41, 172.001, -40.999)], crs="EPSG:4167")

    assert main([
        "--year1-path", str(year1), "--year2-path", str(year2),
        "--year1", "2017", "--year2", "2025", "--output-path", str(output),
        "--working-crs", "EPSG:4167",
    ]) == 1
    assert not output.exists()
