from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import shapely
from shapely.geometry import Point, Polygon, box

from src.vector.smooth_polygons import main as smooth_main
from src.vector.split_polygons import main, split_geometry, split_polygons


def _holey_polygon() -> Polygon:
    """A detailed 1000 m square with a grid of round holes.

    The holes at x = 500 and y = 500 straddle the first two cut lines.
    """
    shell = Polygon(
        [(x, 0) for x in np.linspace(0, 1000, 400, endpoint=False)]
        + [(1000, y) for y in np.linspace(0, 1000, 400, endpoint=False)]
        + [(x, 1000) for x in np.linspace(1000, 0, 400, endpoint=False)]
        + [(0, y) for y in np.linspace(1000, 0, 400, endpoint=False)]
    )
    centres = [(x, y) for x in range(100, 1000, 200) for y in range(100, 1000, 200)]
    holes = [Point(x, y).buffer(30, quad_segs=32).exterior for x, y in centres]
    return Polygon(shell.exterior, holes)


def test_split_geometry_keeps_area_and_respects_the_limit() -> None:
    polygon = _holey_polygon()
    assert polygon.is_valid
    assert shapely.get_num_coordinates(polygon) > 4000

    pieces = split_geometry(polygon, 1000)

    assert len(pieces) > 1
    assert max(shapely.get_num_coordinates(pieces)) <= 1000
    assert all(piece.is_valid for piece in pieces)
    assert sum(piece.area for piece in pieces) == pytest.approx(polygon.area, rel=1e-9)
    assert shapely.union_all(pieces).symmetric_difference(polygon).area < 1e-6
    # Pieces meet edge to edge; they do not overlap.
    total = sum(piece.area for piece in pieces)
    assert shapely.union_all(pieces).area == pytest.approx(total, rel=1e-9)


def test_split_geometry_leaves_small_polygons_alone() -> None:
    polygon = box(0, 0, 1, 1)

    assert split_geometry(polygon, 1000) == [polygon]


def test_split_geometry_repairs_an_invalid_piece() -> None:
    detailed = Point(0, 0).buffer(100, quad_segs=256)
    # A bow-tie notch makes the ring self-intersect, as smoothing can.
    coords = list(detailed.exterior.coords)
    coords[10:12] = [coords[11], coords[10]]
    invalid = Polygon(coords)
    assert not invalid.is_valid

    pieces = split_geometry(invalid, 300)

    assert max(shapely.get_num_coordinates(pieces)) <= 300
    assert all(piece.is_valid for piece in pieces)
    assert sum(piece.area for piece in pieces) == pytest.approx(detailed.area, rel=1e-3)


def test_split_geometry_keeps_a_hole_made_by_repairing_the_outer_ring() -> None:
    # The outer ring crosses itself; make_valid repairs it into a polygon
    # with a hole. Dropping that hole would add its area.
    # Only the square's edges are densified, so the crossing stays as it is.
    edges = [((0, 0), (1000, 0)), ((1000, 0), (1000, 1000)), ((1000, 1000), (0, 1000))]
    square = [
        (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
        for (x0, y0), (x1, y1) in edges
        for t in np.linspace(0, 1, 200, endpoint=False)
    ]
    ring = square + [(0, 1000), (0, 500), (700, 500), (700, 800), (400, 800), (400, 300)]
    invalid = Polygon(ring)
    assert not invalid.is_valid
    repaired = shapely.make_valid(invalid)
    assert len(repaired.interiors) == 1

    pieces = split_geometry(invalid, 300)

    assert max(shapely.get_num_coordinates(pieces)) <= 300
    assert all(piece.is_valid for piece in pieces)
    assert sum(piece.area for piece in pieces) == pytest.approx(repaired.area, rel=1e-9)


def test_split_polygons_copies_attributes_and_keeps_order() -> None:
    frame = gpd.GeoDataFrame(
        {"value": [1, 2, 3]},
        geometry=[box(-10, -10, -5, -5), _holey_polygon(), box(2000, 0, 2001, 1)],
        crs="EPSG:2193",
    )

    output = split_polygons(frame, 1000)

    assert len(output) > 3
    assert output["value"].iloc[0] == 1
    assert output["value"].iloc[-1] == 3
    assert set(output["value"].iloc[1:-1]) == {2}
    assert output.crs == frame.crs
    assert output.geometry.iloc[0].equals(frame.geometry.iloc[0])


def test_split_polygons_returns_the_frame_when_nothing_is_too_big() -> None:
    frame = gpd.GeoDataFrame({"value": [1]}, geometry=[box(0, 0, 1, 1)], crs="EPSG:2193")

    assert split_polygons(frame, 1000) is frame


def _geopackage(tmp_path: Path) -> Path:
    path = tmp_path / "forests.gpkg"
    gpd.GeoDataFrame(
        {"value": [1, 4]},
        geometry=[_holey_polygon(), box(2000, 0, 2100, 100)],
        crs="EPSG:2193",
    ).to_file(path, layer="primary_forest", driver="GPKG")
    return path


def test_main_splits_every_layer(tmp_path: Path) -> None:
    output = tmp_path / "forests_split.gpkg"

    assert main([
        "--input-path", str(_geopackage(tmp_path)),
        "--output-path", str(output),
        "--max-vertices", "1000",
    ]) == 0

    result = gpd.read_file(output, layer="primary_forest")
    assert len(result) > 2
    assert max(shapely.get_num_coordinates(result.geometry.values)) <= 1000
    assert result.area.sum() == pytest.approx(_holey_polygon().area + 100 * 100, rel=1e-9)


def test_smooth_max_vertices_splits_after_smoothing(tmp_path: Path) -> None:
    output = tmp_path / "forests_smooth.gpkg"

    assert smooth_main([
        "--input-path", str(_geopackage(tmp_path)),
        "--output-path", str(output),
        "--max-vertices", "1000",
    ]) == 0

    result = gpd.read_file(output, layer="primary_forest")
    assert max(shapely.get_num_coordinates(result.geometry.values)) <= 1000
    assert set(result["value"]) == {1, 4}
