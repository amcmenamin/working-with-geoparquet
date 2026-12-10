# Quick Reference: Merge & Smooth Polygons

## Status
- ✅ **merge\_polygons.py** - **Active, fully supported**
- ✅ **smooth\_polygons.py** - **Active, fully supported**  
- ⚠️ **merge\_and\_smooth\_polygons.py** - **Deprecated, use separate modules**
- 📦 Backup: **deprecated/merge\_and\_smooth\_polygons.py.bak**

## Import Statements

```python
# Merging only
from src.merge_polygons import merge_polygons, GeoPackagePolygonMerger

# Smoothing only
from src.smooth_polygons import smooth_polygons, GeoPackagePolygonSmoother

# NOT RECOMMENDED - Deprecated
# from src.merge_and_smooth_polygons import merge_and_smooth_polygons
```

## Function APIs

### merge_polygons()
```python
result = merge_polygons(
    polygons: GeoDataFrame,
    class_field: str,
) -> GeoDataFrame
```

### smooth_polygons()
```python
result = smooth_polygons(
    polygons: GeoDataFrame,
    *,
    tolerance: float = 0.0,           # Simplification tolerance
    iterations: int | None = 1,        # Chaikin smoothing iterations (None = no smoothing)
    processing_crs: str | int = "EPSG:2193",
) -> GeoDataFrame
```

## Common Patterns

### Pattern 1: Merge Only
```python
from src.merge_polygons import merge_polygons

result = merge_polygons(gdf, "class_field")
```

### Pattern 2: Smooth Only
```python
from src.smooth_polygons import smooth_polygons

result = smooth_polygons(gdf, tolerance=5.0, iterations=2)
```

### Pattern 3: Merge Then Smooth
```python
from src.merge_polygons import merge_polygons
from src.smooth_polygons import smooth_polygons

merged = merge_polygons(gdf, "class_field")
result = smooth_polygons(merged, tolerance=5.0, iterations=1)
```

### Pattern 4: GeoPackage - Merge Only
```python
from src.merge_polygons import GeoPackagePolygonMerger
from pathlib import Path

result = GeoPackagePolygonMerger(
    input_path=Path("input.gpkg"),
    output_path=Path("output.gpkg"),
    class_field="class",
    simplify_tolerance=10.0,
).merge()
```

### Pattern 5: GeoPackage - Smooth Only
```python
from src.smooth_polygons import GeoPackagePolygonSmoother
from pathlib import Path

result = GeoPackagePolygonSmoother(
    input_path=Path("input.gpkg"),
    output_path=Path("output.gpkg"),
    tolerance=0.0,
    iterations=2,
).smooth()
```

## CLI Commands

### Merge Polygons
```bash
python -m src.merge_polygons \
  --input-path input.gpkg \
  --class-field class_name \
  --output-path output.gpkg \
  [--input-layer layer_name] \
  [--output-layer output_layer_name] \
  [--simplify-tolerance 10.0] \
  [--processing-crs EPSG:2193] \
  [--overwrite]
```

### Smooth Polygons
```bash
python -m src.smooth_polygons \
  --input-path input.gpkg \
  --output-path output.gpkg \
  [--input-layer layer_name] \
  [--output-layer output_layer_name] \
  [--tolerance 0.0] \
  [--smoothing-iterations 1] \
  [--processing-crs EPSG:2193] \
  [--overwrite]
```

## Parameter Mapping (Old → New)

| Old | New | Module |
|-----|-----|--------|
| **chaikin\_iterations** | **iterations** | **smooth\_polygons()** |
| **tolerance** (smoothing) | **tolerance** | **smooth\_polygons()** |
| **tolerance** (simplification) | **simplify\_tolerance** | **GeoPackagePolygonMerger** |
| **processing\_crs** | **processing\_crs** | Both |
| **overwrite** | **overwrite** | Both |

## Testing

```bash
# Test merge & smooth together
pytest tests/test_merge_and_smooth_polygons.py -v

# Test merge only
pytest tests/test_split_polygon_scripts.py::test_merge_polygons* -v

# Test all polygon scripts
pytest tests/test_split_polygon_scripts.py -v
```

## Need Help?

- **Migration from old API**: See **MIGRATION\_NOTES.md**
- **Full transition details**: See **TRANSITION\_SUMMARY.md**
- **Function source code**: **src/merge\_polygons.py**, **src/smooth\_polygons.py**
- **Tests**: **tests/test\_merge\_and\_smooth\_polygons.py**, **tests/test\_split\_polygon\_scripts.py**

---

**Last Updated**: 2026-12-01  
**Status**: ✅ Production Ready
