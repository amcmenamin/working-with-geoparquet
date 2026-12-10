from pathlib import Path

import pytest
import geopandas as gpd
from shapely.geometry import Polygon, box

from src.vector.merge_polygons import (
    GeoPackagePolygonMerger,
    merge_folder_geopackages,
    merge_polygons,
)
from src.vector.smooth_polygons import GeoPackagePolygonSmoother, smooth_polygons


def test_merge_polygons_dissolves_classes_without_smoothing() -> None:
    polygons = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest"],
            "geometry": [box(0, 0, 1, 1), box(1, 0, 2, 1)],
        },
        crs="EPSG:2193",
    )

    result = merge_polygons(polygons, "class")

    assert len(result) == 1
    assert result.geometry.iloc[0].area == 2.0


def test_merge_polygons_keeps_disconnected_same_class_polygons_separate() -> None:
    polygons = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest", "forest", "wetland"],
            "geometry": [
                box(0, 0, 1, 1),
                box(1, 1, 2, 2),
                box(3, 0, 4, 1),
                box(4, 0, 5, 1),
            ],
        },
        crs="EPSG:2193",
    )

    result = merge_polygons(polygons, "class")

    assert result["class"].tolist() == ["forest", "forest", "forest", "wetland"]
    assert result.geometry.area.tolist() == [1.0, 1.0, 1.0, 1.0]


def test_smooth_polygons_simplifies_coverage_before_smoothing() -> None:
    projected = gpd.GeoDataFrame(
        {
            "geometry": [
                Polygon(
                    [
                        (1_600_000, 5_500_000),
                        (1_600_001, 5_500_000),
                        (1_600_002, 5_500_000),
                        (1_600_002, 5_500_002),
                        (1_600_000, 5_500_002),
                        (1_600_000, 5_500_000),
                    ]
                )
            ]
        },
        crs="EPSG:2193",
    )
    polygons = projected.to_crs("EPSG:4167")

    result = smooth_polygons(polygons, tolerance=0.1, iterations=None)

    assert result.crs.to_epsg() == 4167
    assert len(result.geometry.iloc[0].exterior.coords) == 5


def test_split_scripts_process_all_layers_separately(tmp_path: Path) -> None:
    input_path = tmp_path / "input.gpkg"
    merged_path = tmp_path / "merged.gpkg"
    smoothed_path = tmp_path / "smoothed.gpkg"
    polygons = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest"],
            "label": ["first", "second"],
            "geometry": [box(0, 0, 2, 2), box(3, 0, 5, 2)],
        },
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="forest", driver="GPKG")
    polygons.to_file(input_path, layer="wetland", driver="GPKG", mode="a")

    merge_result = GeoPackagePolygonMerger(
        input_path=input_path,
        output_path=merged_path,
        class_field="class",
    ).merge()
    smooth_result = GeoPackagePolygonSmoother(
        input_path=merged_path,
        output_path=smoothed_path,
        iterations=1,
    ).smooth()

    assert [layer.output_layer for layer in merge_result.layers] == [
        "forest",
        "wetland",
    ]
    assert [layer.output_layer for layer in smooth_result.layers] == [
        "forest",
        "wetland",
    ]
    assert gpd.list_layers(smoothed_path)["name"].tolist() == [
        "forest",
        "wetland",
    ]
    assert len(smooth_polygons(polygons, iterations=1)) == len(polygons)


def test_folder_merge_combines_matching_layers_and_skips_missing_layers(
    tmp_path: Path,
) -> None:
    first_path = tmp_path / "first.gpkg"
    second_path = tmp_path / "second.gpkg"
    skipped_path = tmp_path / "skipped.gpkg"
    output_path = tmp_path / "merged_forest.gpkg"
    first = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 1, 1)]},
        crs="EPSG:32758",
    )
    second = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(2, 0, 3, 1)]},
        crs="EPSG:32759",
    )
    first.to_file(first_path, layer="forest", driver="GPKG")
    second.to_file(second_path, layer="forest", driver="GPKG")
    first.to_file(skipped_path, layer="other", driver="GPKG")

    result = merge_folder_geopackages(
        tmp_path,
        output_path,
        "forest",
        "class",
        target_crs="EPSG:4167",
    )

    assert result.layers[0].input_feature_count == 2
    assert result.layers[0].output_feature_count == 2
    output = gpd.read_file(output_path, layer="forest")
    assert len(output) == 2
    assert output.crs.to_epsg() == 4167


def test_merge_folder_reprojects_utm_zones_and_names_geometry_column(
    tmp_path: Path,
) -> None:
    import sqlite3

    from pyproj import Transformer

    for epsg in (32759, 32760):
        x, y = Transformer.from_crs(4326, epsg, always_xy=True).transform(
            174.0, -41.3
        )
        gpd.GeoDataFrame(
            {"class": [1, 1]},
            geometry=[box(x, y, x + 30, y + 30), box(x + 30, y, x + 60, y + 30)],
            crs=epsg,
        ).to_file(tmp_path / f"zone_{epsg}.gpkg", layer="poly")
    output = tmp_path / "out" / "merged.gpkg"

    merge_folder_geopackages(tmp_path, output, "poly", "class")

    with sqlite3.connect(output) as connection:
        column = connection.execute(
            "select column_name, srs_id from gpkg_geometry_columns"
        ).fetchone()
    assert column == ("geometry", 4167)
    result = gpd.read_file(output, layer="poly")
    minx, miny, maxx, maxy = result.total_bounds
    assert 173.99 < minx < maxx < 174.01
    assert -41.31 < miny < maxy < -41.29
    assert (result.geom_type == "Polygon").all()


def test_merge_polygons_repairs_invalid_and_drops_empty_geometries() -> None:
    bowtie = Polygon([(0, 0), (2, 2), (2, 0), (0, 2), (0, 0)])
    polygons = gpd.GeoDataFrame(
        {"class": [1, 1], "geometry": [bowtie, Polygon()]},
        crs="EPSG:2193",
    )

    result = merge_polygons(polygons, "class")

    assert result.geometry.is_valid.all()
    assert (result.geom_type == "Polygon").all()
    assert result.geometry.area.sum() == 2.0


def _staircase_coverage(epsg: int) -> gpd.GeoDataFrame:
    """Two classes split by a 10 m pixel staircase in a metric CRS."""
    steps = [(i * 10.0, i * 10.0) for i in range(20)]
    boundary = [(0.0, 0.0)]
    for x, y in steps[1:]:
        boundary += [(x, boundary[-1][1]), (x, y)]
    upper = Polygon(boundary + [(190.0, 190.0), (0.0, 190.0)])
    lower = box(0.0, 0.0, 190.0, 190.0).difference(upper)
    return gpd.GeoDataFrame(
        {"class": [1, 2]}, geometry=[lower, upper], crs=epsg
    )


def test_simplify_polygons_metric_reduces_vertices_without_gaps() -> None:
    import shapely

    from src.vector.crs import simplify_polygons_metric

    polygons = _staircase_coverage(32760)

    result = simplify_polygons_metric(polygons, 10.0)

    before = shapely.get_num_coordinates(polygons.geometry.values).sum()
    after = shapely.get_num_coordinates(result.geometry.values).sum()
    assert after < before / 2
    assert result.crs == polygons.crs
    assert shapely.coverage_is_valid(result.geometry.values)
    assert abs(result.area.sum() - polygons.area.sum()) < 1e-6


def test_simplify_polygons_metric_round_trips_geographic_input() -> None:
    from src.vector.crs import simplify_polygons_metric

    polygons = _staircase_coverage(2193).translate(1_750_000, 5_430_000)
    geographic = gpd.GeoDataFrame(
        {"class": [1, 2]}, geometry=polygons, crs=2193
    ).to_crs(4167)

    result = simplify_polygons_metric(geographic, 10.0)

    assert result.crs == geographic.crs
    assert result.to_crs(2193).area.sum() == pytest.approx(
        geographic.to_crs(2193).area.sum()
    )


def test_merge_folder_rejects_geographic_processing_crs(tmp_path: Path) -> None:
    gpd.GeoDataFrame(
        {"class": [1]}, geometry=[box(0, 0, 1, 1)], crs=2193
    ).to_file(tmp_path / "a.gpkg", layer="poly")

    with pytest.raises(ValueError, match="projected in metres"):
        merge_folder_geopackages(
            tmp_path,
            tmp_path / "out.gpkg",
            "poly",
            "class",
            processing_crs="EPSG:4167",
        )


def test_smooth_polygons_rejects_geographic_processing_crs() -> None:
    polygons = gpd.GeoDataFrame(
        {"class": [1]}, geometry=[box(0, 0, 10, 10)], crs="EPSG:2193"
    )

    with pytest.raises(ValueError, match="projected in metres"):
        smooth_polygons(polygons, processing_crs="EPSG:4167")


def test_smooth_polygons_zero_iterations_simplifies_without_smoothing() -> None:
    import shapely

    polygons = gpd.GeoDataFrame(
        {"class": [1]}, geometry=[box(0, 0, 10, 10)], crs="EPSG:2193"
    )

    unsmoothed = smooth_polygons(polygons, iterations=0)
    smoothed = smooth_polygons(polygons, iterations=1)

    assert shapely.get_num_coordinates(unsmoothed.geometry.values).sum() == 5
    assert shapely.get_num_coordinates(smoothed.geometry.values).sum() > 5
    with pytest.raises(ValueError, match="0 or more"):
        smooth_polygons(polygons, iterations=-1)


def test_smooth_cli_accepts_zero_iterations(tmp_path: Path) -> None:
    from src.vector.smooth_polygons import main as smooth_main

    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    gpd.GeoDataFrame(
        {"class": [1]}, geometry=[box(0, 0, 10, 10)], crs="EPSG:2193"
    ).to_file(input_path, layer="forest", driver="GPKG")

    exit_code = smooth_main([
        "--input-path", str(input_path),
        "--output-path", str(output_path),
        "--smoothing-iterations", "0",
    ])

    assert exit_code == 0
    assert gpd.list_layers(output_path)["name"].tolist() == ["forest"]


def test_merger_applies_target_crs_to_file_input(tmp_path: Path) -> None:
    input_path = tmp_path / "input.gpkg"
    polygons = gpd.GeoDataFrame(
        {"class": [1, 1]},
        geometry=[
            box(1_750_000, 5_430_000, 1_750_010, 5_430_010),
            box(1_750_010, 5_430_000, 1_750_020, 5_430_010),
        ],
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="forest", driver="GPKG")

    kept = tmp_path / "kept.gpkg"
    GeoPackagePolygonMerger(
        input_path=input_path, output_path=kept, class_field="class"
    ).merge()
    reprojected = tmp_path / "reprojected.gpkg"
    GeoPackagePolygonMerger(
        input_path=input_path,
        output_path=reprojected,
        class_field="class",
        target_crs="EPSG:4167",
    ).merge()

    assert gpd.read_file(kept, layer="forest").crs.to_epsg() == 2193
    output = gpd.read_file(reprojected, layer="forest")
    assert output.crs.to_epsg() == 4167
    assert len(output) == 1


def test_merger_rejects_invalid_target_crs(tmp_path: Path) -> None:
    input_path = tmp_path / "input.gpkg"
    gpd.GeoDataFrame(
        {"class": [1]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:2193"
    ).to_file(input_path, layer="forest", driver="GPKG")

    with pytest.raises(ValueError, match="Invalid target spatial reference"):
        GeoPackagePolygonMerger(
            input_path=input_path,
            output_path=tmp_path / "out.gpkg",
            class_field="class",
            target_crs="not-a-crs",
        ).merge()


def _write_forest_layers(path: Path) -> None:
    polygons = gpd.GeoDataFrame(
        {"value": [1, 1]},
        geometry=[box(0, 0, 1, 1), box(1, 0, 2, 1)],
        crs="EPSG:2193",
    )
    for index, layer in enumerate(("primary_forest", "other_land")):
        polygons.to_file(
            path, layer=layer, driver="GPKG", mode="w" if index == 0 else "a"
        )


def test_merge_cli_skips_other_land_by_default(tmp_path: Path) -> None:
    from src.vector.merge_polygons import main as merge_main

    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "merged.gpkg"
    _write_forest_layers(input_path)

    exit_code = merge_main([
        "--input-path", str(input_path),
        "--class-field", "value",
        "--output-path", str(output_path),
    ])

    assert exit_code == 0
    assert gpd.list_layers(output_path)["name"].tolist() == ["primary_forest"]


def test_merge_cli_empty_skip_layers_processes_every_layer(tmp_path: Path) -> None:
    from src.vector.merge_polygons import main as merge_main

    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "merged.gpkg"
    _write_forest_layers(input_path)

    exit_code = merge_main([
        "--input-path", str(input_path),
        "--class-field", "value",
        "--output-path", str(output_path),
        "--skip-layers",
    ])

    assert exit_code == 0
    assert gpd.list_layers(output_path)["name"].tolist() == [
        "primary_forest",
        "other_land",
    ]


def test_merger_processes_explicit_input_layer_even_if_skipped(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    _write_forest_layers(input_path)

    result = GeoPackagePolygonMerger(
        input_path=input_path,
        output_path=tmp_path / "merged.gpkg",
        class_field="value",
        input_layer="other_land",
        skip_layers=("other_land",),
    ).merge()

    assert [layer.input_layer for layer in result.layers] == ["other_land"]


def test_process_geopackage_removes_temporary_file_on_interrupt(
    tmp_path: Path,
) -> None:
    from src.vector.geopackage_processing import process_geopackage

    input_path = tmp_path / "input.gpkg"
    _write_forest_layers(input_path)

    def interrupt(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        process_geopackage(
            input_path,
            tmp_path / "out.gpkg",
            interrupt,
            selected_output_suffix="_x",
        )

    assert sorted(path.name for path in tmp_path.iterdir()) == ["input.gpkg"]


def _union_touching_with_tree_predicate(geometries):
    """The previous implementation, kept to check the faster one against."""
    import numpy as np
    import shapely

    if len(geometries) < 2:
        return list(geometries)
    left, right = shapely.STRtree(geometries).query(
        geometries, predicate="intersects"
    )
    pairs = left < right
    parent = np.arange(len(geometries))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for a, b in zip(left[pairs], right[pairs]):
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a
    roots = np.array([find(index) for index in range(len(geometries))])
    return [
        geometries[roots == root][0]
        if (roots == root).sum() == 1
        else shapely.union_all(geometries[roots == root])
        for root in np.unique(roots)
    ]


def test_union_touching_matches_tree_predicate_grouping() -> None:
    import numpy as np
    import shapely

    from src.vector.merge_polygons import _union_touching

    geometries = np.array([
        box(0, 0, 10, 10),        # shares an edge with the next box
        box(10, 0, 20, 10),
        box(20, 10, 30, 20),      # touches the previous box only at a corner
        Polygon([(40, 0), (60, 0), (60, 5), (45, 5), (45, 20), (40, 20)]),
        box(50, 10, 55, 15),      # inside the L's bounding box, not touching
        box(55, 15, 70, 25),      # touches the box above at a corner
        box(100, 100, 110, 110),  # isolated
        box(0, 10, 10, 20),       # shares an edge with the first box
    ], dtype=object)

    def normalised(parts):
        polygons = shapely.get_parts(np.array(parts, dtype=object))
        return sorted(shapely.normalize(polygons).tolist(), key=lambda g: g.wkb)

    expected = _union_touching_with_tree_predicate(geometries)
    actual = _union_touching(geometries)

    assert len(actual) == len(expected)
    assert all(
        a.equals(b) for a, b in zip(normalised(actual), normalised(expected))
    )
    # Corner-only touches end up as separate polygons after the explode step.
    merged = merge_polygons(
        gpd.GeoDataFrame({"value": [1] * len(geometries)}, geometry=geometries),
        "value",
    )
    assert len(merged) == 6


def test_smooth_tolerance_matches_merge_simplification() -> None:
    from src.vector.crs import simplify_polygons_metric

    polygons = _staircase_coverage(32760)

    smoothed = smooth_polygons(polygons, tolerance=10.0, iterations=0)
    simplified = simplify_polygons_metric(polygons, 10.0)

    assert smoothed.crs == polygons.crs
    assert len(smoothed) == len(simplified)
    assert all(
        a.equals_exact(b, 0)
        for a, b in zip(smoothed.geometry, simplified.geometry)
    )


def test_smooth_keeps_metric_source_coordinates_without_reprojection() -> None:
    polygons = gpd.GeoDataFrame(
        {"value": [1]},
        geometry=[box(500_000.5, 5_800_000.5, 500_100.5, 5_800_100.5)],
        crs="EPSG:32759",
    )

    result = smooth_polygons(polygons, iterations=0)

    assert result.crs == polygons.crs
    assert result.geometry.iloc[0].equals_exact(polygons.geometry.iloc[0], 0)


def test_folder_output_path_resolves_folder_file_and_default(tmp_path: Path) -> None:
    from src.vector.merge_polygons import folder_output_path

    assert folder_output_path(tmp_path, "forest") == (
        tmp_path / "merge" / "merged_forest.gpkg"
    )
    assert folder_output_path(tmp_path, "forest", tmp_path / "out") == (
        tmp_path / "out" / "merged_forest.gpkg"
    )
    assert folder_output_path(tmp_path, "forest", tmp_path / "x.GPKG") == (
        tmp_path / "x.GPKG"
    )


def _write_sheet(path: Path, x: float) -> None:
    gpd.GeoDataFrame(
        {"value": [1]},
        geometry=[box(1_750_000 + x, 5_430_000, 1_750_010 + x, 5_430_010)],
        crs="EPSG:2193",
    ).to_file(path, layer="crops_agroforestry", driver="GPKG")


def test_merge_cli_folder_input_writes_to_output_folder(tmp_path: Path) -> None:
    from src.vector.merge_polygons import main as merge_main

    _write_sheet(tmp_path / "a.gpkg", 0)
    _write_sheet(tmp_path / "b.gpkg", 10)
    output_folder = tmp_path / "results"

    exit_code = merge_main([
        "--input-path", str(tmp_path),
        "--output-path", str(output_folder),
        "--input-layer", "crops_agroforestry",
        "--class-field", "value",
    ])

    assert exit_code == 0
    output = output_folder / "merged_crops_agroforestry.gpkg"
    assert len(gpd.read_file(output, layer="crops_agroforestry")) == 1
    assert (output_folder / "merged_crops_agroforestry_merge_polygons.log").is_file()


def test_merge_cli_folder_input_defaults_to_merge_subfolder(tmp_path: Path) -> None:
    from src.vector.merge_polygons import main as merge_main

    _write_sheet(tmp_path / "a.gpkg", 0)
    _write_sheet(tmp_path / "b.gpkg", 10)

    for _ in range(2):  # the second run must not read the first run's output
        exit_code = merge_main([
            "--input-path", str(tmp_path),
            "--input-layer", "crops_agroforestry",
            "--class-field", "value",
            "--overwrite",
        ])
        assert exit_code == 0

    output = tmp_path / "merge" / "merged_crops_agroforestry.gpkg"
    assert len(gpd.read_file(output, layer="crops_agroforestry")) == 1


def _write_two_layer_sheet(path: Path, x: float) -> None:
    for index, layer in enumerate(("primary_forest", "plantation_forest")):
        gpd.GeoDataFrame(
            {"value": [1]},
            geometry=[box(1_750_000 + x, 5_430_000, 1_750_010 + x, 5_430_010)],
            crs="EPSG:2193",
        ).to_file(path, layer=layer, driver="GPKG", mode="w" if index == 0 else "a")


def test_merge_cli_folder_runs_collect_layers_in_one_database(
    tmp_path: Path,
) -> None:
    from src.vector.merge_polygons import main as merge_main

    _write_two_layer_sheet(tmp_path / "a.gpkg", 0)
    _write_two_layer_sheet(tmp_path / "b.gpkg", 10)
    database = tmp_path / "data.gpkg"  # inside the input folder on purpose

    def run(layer: str, *extra: str) -> int:
        return merge_main([
            "--input-path", str(tmp_path),
            "--output-path", str(database),
            "--input-layer", layer,
            "--class-field", "value",
            *extra,
        ])

    assert run("primary_forest") == 0
    assert run("plantation_forest") == 0
    assert gpd.list_layers(database)["name"].tolist() == [
        "primary_forest",
        "plantation_forest",
    ]
    # The database is never read as an input, so each layer merges once.
    assert len(gpd.read_file(database, layer="primary_forest")) == 1

    # An existing layer needs --overwrite, and other layers are kept.
    assert run("primary_forest") == 1
    assert run("primary_forest", "--overwrite") == 0
    assert sorted(gpd.list_layers(database)["name"]) == [
        "plantation_forest",
        "primary_forest",
    ]
    assert len(gpd.read_file(database, layer="primary_forest")) == 1


def test_smooth_cli_adds_layers_to_existing_database(tmp_path: Path) -> None:
    from src.vector.smooth_polygons import main as smooth_main

    source = tmp_path / "merged.gpkg"
    _write_two_layer_sheet(source, 0)
    database = tmp_path / "data.gpkg"
    gpd.GeoDataFrame(
        {"note": ["keep"]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:2193"
    ).to_file(database, layer="unrelated", driver="GPKG")

    def run(*extra: str) -> int:
        return smooth_main([
            "--input-path", str(source),
            "--output-path", str(database),
            *extra,
        ])

    assert run() == 0
    assert sorted(gpd.list_layers(database)["name"]) == [
        "plantation_forest",
        "primary_forest",
        "unrelated",
    ]

    # Existing smoothed layers need --overwrite; other layers are kept.
    assert run() == 1
    assert run("--overwrite") == 0
    assert sorted(gpd.list_layers(database)["name"]) == [
        "plantation_forest",
        "primary_forest",
        "unrelated",
    ]
    assert gpd.read_file(database, layer="unrelated")["note"].tolist() == ["keep"]


@pytest.mark.parametrize("command", ["merge", "smooth"])
def test_cli_rejects_output_path_without_gpkg_extension(
    tmp_path: Path,
    command: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.vector.merge_polygons import main as merge_main
    from src.vector.smooth_polygons import main as smooth_main

    source = tmp_path / "input.gpkg"
    _write_two_layer_sheet(source, 0)
    output = tmp_path / "merge"
    arguments = ["--input-path", str(source), "--output-path", str(output)]

    if command == "merge":
        exit_code = merge_main([*arguments, "--class-field", "value"])
    else:
        exit_code = smooth_main(arguments)

    assert exit_code == 1
    assert "Output must be a .gpkg file" in capsys.readouterr().err
    assert not output.exists()
