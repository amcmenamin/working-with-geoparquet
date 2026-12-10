from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import Point

from src.forest_typology.add_forest_class_name import GeoPackageClassNameAdder, main


def _write_layer(
    path: Path,
    layer_name: str,
    *,
    class_name: str | None = None,
    mode: str = "w",
) -> None:
    values: dict[str, list[object]] = {
        "value": [1],
        "geometry": [Point(1, 2)],
    }
    if class_name is not None:
        values["class_name"] = [class_name]
    gpd.GeoDataFrame(values, crs="EPSG:2193").to_file(
        path,
        layer=layer_name,
        driver="GPKG",
        mode=mode,
        index=False,
    )


def test_adds_class_name_to_matching_layers_and_preserves_other_layers(
    tmp_path: Path,
) -> None:
    source = tmp_path / "forest.gpkg"
    _write_layer(source, "primary_forest")
    _write_layer(source, "unconfigured", mode="a")

    result = GeoPackageClassNameAdder(source_path=source).add()

    assert len(result.updated_layers) == 1
    assert result.updated_layers[0].layer_name == "primary_forest"
    assert result.updated_layers[0].class_name == (
        "Primary forest (mature / regrowing)"
    )
    primary = gpd.read_file(source, layer="primary_forest")
    unconfigured = gpd.read_file(source, layer="unconfigured")
    assert primary["class_name"].tolist() == [
        "Primary forest (mature / regrowing)"
    ]
    assert "class_name" not in unconfigured.columns
    assert gpd.list_layers(source)["name"].tolist() == [
        "primary_forest",
        "unconfigured",
    ]


def test_existing_class_name_fails_without_replacing_source(
    tmp_path: Path,
) -> None:
    source = tmp_path / "forest.gpkg"
    _write_layer(source, "primary_forest", class_name="Existing")

    with pytest.raises(ValueError, match="already contains a 'class_name'"):
        GeoPackageClassNameAdder(source_path=source).add()

    unchanged = gpd.read_file(source, layer="primary_forest")
    assert unchanged["class_name"].tolist() == ["Existing"]


def test_main_reports_updated_layers(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "forest.gpkg"
    _write_layer(source, "other_land")

    assert main(["--input-path", str(source)]) == 0

    output = capsys.readouterr().out
    assert "Layer: other_land; class_name: OtherLand; features: 1" in output
    assert f"Updated GeoPackage: {source}" in output
