from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import Point

from src.vector.reproject_geopackage import GeoPackageReprojector, main


def _write_layer(
    path: Path,
    layer: str,
    point: Point,
    *,
    mode: str = "w",
) -> None:
    gpd.GeoDataFrame(
        {"name": [layer], "geometry": [point]},
        crs="EPSG:32759",
    ).to_file(path, layer=layer, driver="GPKG", mode=mode)


def test_reprojector_transforms_every_layer_and_reports_source_crs(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.gpkg"
    output = tmp_path / "output.gpkg"
    _write_layer(source, "forest", Point(500_000, 5_800_000))
    _write_layer(source, "wetland", Point(510_000, 5_810_000), mode="a")

    result = GeoPackageReprojector(
        source_path=source,
        output_path=output,
        target_crs="EPSG:4167",
    ).reproject()

    assert [layer.layer_name for layer in result.layers] == ["forest", "wetland"]
    assert all(layer.source_crs == "EPSG:32759" for layer in result.layers)
    assert all(layer.target_crs == "EPSG:4167" for layer in result.layers)
    assert gpd.list_layers(output)["name"].tolist() == ["forest", "wetland"]
    assert gpd.read_file(output, layer="forest").crs.to_epsg() == 4167
    transformed = gpd.read_file(output, layer="forest").geometry.iloc[0]
    assert transformed.x == pytest.approx(171.0, abs=0.01)
    assert transformed.y == pytest.approx(-37.95, abs=0.01)


def test_reprojector_protects_existing_output(tmp_path: Path) -> None:
    source = tmp_path / "source.gpkg"
    output = tmp_path / "output.gpkg"
    _write_layer(source, "forest", Point(500_000, 5_800_000))
    output.write_text("existing", encoding="utf-8")

    with pytest.raises(FileExistsError, match="pass --overwrite"):
        GeoPackageReprojector(
            source_path=source,
            output_path=output,
            target_crs="EPSG:4167",
        ).reproject()

    assert output.read_text(encoding="utf-8") == "existing"


def test_main_logs_each_layer_crs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "source.gpkg"
    output = tmp_path / "output.gpkg"
    _write_layer(source, "forest", Point(500_000, 5_800_000))

    exit_code = main([
        "--input-path",
        str(source),
        "--output-path",
        str(output),
        "--target-crs",
        "EPSG:4167",
    ])

    assert exit_code == 0
    stdout = capsys.readouterr().out
    assert "Layer: forest" in stdout
    assert "source CRS: EPSG:32759" in stdout
    assert "target CRS: EPSG:4167" in stdout
    log = (tmp_path / "output_reproject_geopackage.log").read_text(
        encoding="utf-8"
    )
    assert "Layer: forest" in log


def test_reprojector_names_geometry_column_geometry(tmp_path: Path) -> None:
    import sqlite3

    source = tmp_path / "source.gpkg"
    output = tmp_path / "output.gpkg"
    _write_layer(source, "forest", Point(500_000, 5_800_000))

    GeoPackageReprojector(
        source_path=source,
        output_path=output,
        target_crs="EPSG:4167",
    ).reproject()

    with sqlite3.connect(output) as connection:
        columns = connection.execute(
            "SELECT column_name FROM gpkg_geometry_columns"
        ).fetchall()
    assert columns == [("geometry",)]
