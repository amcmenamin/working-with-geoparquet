"""Metric CRS checks and coverage simplification shared by vector tools."""

from __future__ import annotations

import geopandas as gpd
from pyproj import CRS

from src.vector.geopackage_processing import logger


def is_metric(crs: CRS) -> bool:
    """Return whether ``crs`` is a projected CRS with metre axes."""
    return crs.is_projected and all(
        axis.unit_name in ("metre", "meter") for axis in crs.axis_info
    )


def metric_crs(crs: str | int | CRS, *, label: str = "processing") -> CRS:
    """Return ``crs`` as a CRS, requiring a projected CRS in metres."""
    try:
        parsed = CRS.from_user_input(crs)
    except Exception as error:
        raise ValueError(f"Invalid {label} spatial reference: {crs}") from error
    if not is_metric(parsed):
        raise ValueError(
            f"The {label} spatial reference must be projected in metres: "
            f"{parsed.to_string()}"
        )
    return parsed


def simplify_polygons_metric(
    polygons: gpd.GeoDataFrame,
    tolerance: float,
    *,
    processing_crs: str | int = "EPSG:2193",
) -> gpd.GeoDataFrame:
    """Coverage-simplify polygons with ``tolerance`` in metres.

    Data already in a metric projected CRS is simplified in place; otherwise it
    is simplified in ``processing_crs`` and returned in its original CRS.
    Coverage simplification moves each shared boundary once, so neighbouring
    polygons stay free of gaps and overlaps.
    """
    if tolerance < 0:
        raise ValueError("simplify tolerance must be non-negative")
    if tolerance == 0 or polygons.empty:
        return polygons
    if polygons.crs is None:
        raise ValueError("Input polygons have no source spatial reference")

    source = CRS.from_user_input(polygons.crs)
    working_crs = source if is_metric(source) else metric_crs(processing_crs)
    working = polygons if working_crs == source else polygons.to_crs(working_crs)
    logger.info(
        "Simplifying %s polygons with tolerance %s m in %s",
        len(working),
        tolerance,
        working_crs.to_string(),
    )
    simplified = working.geometry.simplify_coverage(tolerance)
    invalid = ~simplified.is_valid
    if invalid.any():
        logger.info("Repairing %s invalid geometries after simplify", invalid.sum())
        simplified[invalid] = simplified[invalid].make_valid()
    output = working.set_geometry(simplified)
    keep = ~output.geometry.is_empty & output.geom_type.isin(
        ("Polygon", "MultiPolygon")
    )
    if not keep.all():
        logger.warning(
            "Dropped %s features that collapsed during simplification",
            (~keep).sum(),
        )
    output = output[keep].reset_index(drop=True)
    return output if working_crs == source else output.to_crs(source)
