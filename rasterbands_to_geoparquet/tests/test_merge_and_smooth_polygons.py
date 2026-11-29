from pathlib import Path

import geopandas as gpd
from pytest import CaptureFixture
from shapely.geometry import box

from src.merge_and_smooth_polygons import (
    GeoPackagePolygonMerger,
    main,
    merge_and_smooth_polygons,
)


def test_merge_and_smooth_polygons_dissolves_each_class() -> None:
    polygons = gpd.GeoDataFrame(
        {"class": ["forest", "forest", "wetland"], "geometry": [
            box(0, 0, 1, 1),
            box(1, 0, 2, 1),
            box(0, 1, 1, 2),
        ]},
        crs="EPSG:2193",
    )

    result = merge_and_smooth_polygons(polygons, "class")

    assert result["class"].tolist() == ["forest", "wetland"]
    assert result.geometry.area.tolist() == [2.0, 1.0]
    assert result.crs.to_epsg() == 2193


def test_merge_and_smooth_polygons_optionally_applies_chaikin() -> None:
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 2, 2)]},
        crs="EPSG:2193",
    )

    result = merge_and_smooth_polygons(
        polygons,
        "class",
        chaikin_iterations=1,
    )

    assert len(result.geometry.iloc[0].exterior.coords) == 9
    assert result.geometry.iloc[0].area == 3.5
    assert result.crs.to_epsg() == 2193


def test_merge_and_smooth_polygons_smooths_multipolygon_components() -> None:
    polygons = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest"],
            "geometry": [box(0, 0, 2, 2), box(4, 0, 6, 2)],
        },
        crs="EPSG:2193",
    )

    result = merge_and_smooth_polygons(
        polygons,
        "class",
        chaikin_iterations=1,
    )

    smoothed = result.geometry.iloc[0]
    assert smoothed.geom_type == "MultiPolygon"
    assert [len(polygon.exterior.coords) for polygon in smoothed.geoms] == [9, 9]
    assert smoothed.area == 7.0


def test_main_reports_missing_input_layer(
    tmp_path: Path,
    capsys: CaptureFixture[str],
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 1, 1)]},
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="forest", driver="GPKG")

    exit_code = main([
        "--input-path",
        str(input_path),
        "--input-layer",
        "primary_forest",
        "--class-field",
        "class",
        "--output-path",
        str(output_path),
    ])

    assert exit_code == 1
    assert capsys.readouterr().err == (
        f"Error: Layer 'primary_forest' does not exist in GeoPackage "
        f"{input_path}. Available layers: forest\n"
        f"Log: {tmp_path / 'output_merge_and_smooth_polygons.log'}\n"
    )
    log = (tmp_path / "output_merge_and_smooth_polygons.log").read_text(
        encoding="utf-8"
    )
    assert "ERROR Layer 'primary_forest' does not exist" in log


def test_merger_processes_all_layers_and_preserves_names(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    first = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest"],
            "geometry": [box(0, 0, 1, 1), box(1, 0, 2, 1)],
        },
        crs="EPSG:2193",
    )
    second = gpd.GeoDataFrame(
        {
            "class": ["wetland", "wetland"],
            "geometry": [box(0, 2, 1, 3), box(1, 2, 2, 3)],
        },
        crs="EPSG:2193",
    )
    first.to_file(input_path, layer="primary_forest", driver="GPKG")
    second.to_file(
        input_path,
        layer="natural_regen_forest",
        driver="GPKG",
        mode="a",
    )

    result = GeoPackagePolygonMerger(
        input_path=input_path,
        output_path=output_path,
        class_field="class",
        tolerance=10,
    ).merge()

    assert [layer.output_layer for layer in result.layers] == [
        "primary_forest",
        "natural_regen_forest",
    ]
    assert [layer.output_feature_count for layer in result.layers] == [1, 1]
    assert gpd.list_layers(output_path)["name"].tolist() == [
        "primary_forest",
        "natural_regen_forest",
    ]


def test_merger_smooth_only_preserves_features_and_attributes(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    polygons = gpd.GeoDataFrame(
        {
            "value": [1, 1],
            "label": ["first", "second"],
            "geometry": [box(0, 0, 2, 2), box(3, 0, 5, 2)],
        },
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="forest", driver="GPKG")

    result = GeoPackagePolygonMerger(
        input_path=input_path,
        output_path=output_path,
        smooth_only=True,
        chaikin_iterations=2,
    ).merge()

    output = gpd.read_file(output_path, layer="forest")
    assert result.layers[0].input_feature_count == 2
    assert result.layers[0].output_feature_count == 2
    assert output["value"].tolist() == [1, 1]
    assert output["label"].tolist() == ["first", "second"]
    assert [len(geometry.exterior.coords) for geometry in output.geometry] == [
        17,
        17,
    ]


def test_main_adds_layer_to_existing_geopackage(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 1, 1)]},
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="source", driver="GPKG")
    polygons.to_file(output_path, layer="existing", driver="GPKG")

    exit_code = main([
        "--input-path",
        str(input_path),
        "--input-layer",
        "source",
        "--class-field",
        "class",
        "--output-path",
        str(output_path),
        "--output-layer",
        "merged",
    ])

    assert exit_code == 0
    assert gpd.list_layers(output_path)["name"].tolist() == ["existing", "merged"]
    log = (tmp_path / "output_merge_and_smooth_polygons.log").read_text(
        encoding="utf-8"
    )
    assert f"GeoPackage: {output_path} (layer: merged)" in log


def test_main_overwrites_only_target_layer(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 2, 1)]},
        crs="EPSG:2193",
    )
    old_polygons = gpd.GeoDataFrame(
        {"class": ["old"], "geometry": [box(0, 0, 1, 1)]},
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="source", driver="GPKG")
    old_polygons.to_file(output_path, layer="existing", driver="GPKG")
    old_polygons.to_file(output_path, layer="merged", driver="GPKG", mode="a")

    exit_code = main([
        "--input-path",
        str(input_path),
        "--input-layer",
        "source",
        "--class-field",
        "class",
        "--output-path",
        str(output_path),
        "--output-layer",
        "merged",
        "--overwrite",
    ])

    assert exit_code == 0
    assert gpd.list_layers(output_path)["name"].tolist() == ["existing", "merged"]
    assert gpd.read_file(output_path, layer="existing")["class"].tolist() == ["old"]
    assert gpd.read_file(output_path, layer="merged")["class"].tolist() == ["forest"]
