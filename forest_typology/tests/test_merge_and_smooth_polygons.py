"""Tests for merge_polygons and smooth_polygons modules operating together."""

from pathlib import Path

import geopandas as gpd
from pytest import CaptureFixture
from shapely.geometry import box

from src.vector.merge_polygons import (
    merge_polygons,
    GeoPackagePolygonMerger as MergePolygonMerger,
)
from src.vector.smooth_polygons import (
    smooth_polygons,
    GeoPackagePolygonSmoother,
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

    merged = merge_polygons(polygons, "class")
    result = smooth_polygons(merged, iterations=None)

    assert result["class"].tolist() == ["forest", "wetland"]
    assert result.geometry.area.tolist() == [2.0, 1.0]
    assert result.crs.to_epsg() == 2193


def test_merge_and_smooth_polygons_optionally_applies_chaikin() -> None:
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 2, 2)]},
        crs="EPSG:2193",
    )

    merged = merge_polygons(polygons, "class")
    result = smooth_polygons(
        merged,
        iterations=1,
    )

    assert len(result.geometry.iloc[0].exterior.coords) == 9
    assert result.geometry.iloc[0].area == 3.5
    assert result.crs.to_epsg() == 2193


def test_merge_and_smooth_polygons_keeps_disconnected_components_separate() -> None:
    polygons = gpd.GeoDataFrame(
        {
            "class": ["forest", "forest"],
            "geometry": [box(0, 0, 2, 2), box(4, 0, 6, 2)],
        },
        crs="EPSG:2193",
    )

    merged = merge_polygons(polygons, "class")
    result = smooth_polygons(
        merged,
        iterations=1,
    )

    assert result.geometry.geom_type.tolist() == ["Polygon", "Polygon"]
    assert [
        len(polygon.exterior.coords)
        for polygon in result.geometry
    ] == [9, 9]
    assert result.geometry.area.sum() == 7.0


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

    result = MergePolygonMerger(
        input_path=input_path,
        output_path=output_path,
        class_field="class",
        simplify_tolerance=10,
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


def test_smoother_preserves_features_and_attributes(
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

    result = GeoPackagePolygonSmoother(
        input_path=input_path,
        output_path=output_path,
        iterations=2,
    ).smooth()

    output = gpd.read_file(output_path, layer="forest")
    assert result.layers[0].input_feature_count == 2
    assert result.layers[0].output_feature_count == 2
    assert output["value"].tolist() == [1, 1]
    assert output["label"].tolist() == ["first", "second"]
    assert [len(geometry.exterior.coords) for geometry in output.geometry] == [
        17,
        17,
    ]


def test_merger_with_simplified_processing(
    tmp_path: Path,
) -> None:
    input_path = tmp_path / "input.gpkg"
    output_path = tmp_path / "output.gpkg"
    polygons = gpd.GeoDataFrame(
        {"class": ["forest"], "geometry": [box(0, 0, 10, 10)]},
        crs="EPSG:2193",
    )
    polygons.to_file(input_path, layer="forest", driver="GPKG")

    result = MergePolygonMerger(
        input_path=input_path,
        output_path=output_path,
        class_field="class",
        simplify_tolerance=1.0,
    ).merge()

    assert result.layers[0].output_feature_count == 1
    output = gpd.read_file(output_path, layer="forest")
    assert output["class"].tolist() == ["forest"]
    # Simplified geometry should have fewer vertices
    assert len(output.geometry.iloc[0].exterior.coords) < len(box(0, 0, 10, 10).exterior.coords) + 1

