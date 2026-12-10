# smooth_polygons.py - Quick Command Reference

## Your Situation
You have complex forest area polygons with fine detail that you want to smooth FIRST (before merging).

## Recommended Approach

**Step 1: Run smooth_polygons** to reduce complexity  
**Step 2: Then optionally run merge_polygons** if you need to group adjacent areas

---

## Basic Command

```bash
python -m src.smooth_polygons \
  --input-path your_forest_data.gpkg \
  --output-path your_forest_data_smooth.gpkg
```

---

## Recommended Settings for Complex Forest Data

### Option A: Light Smoothing (Preserve Detail)
```bash
python -m src.smooth_polygons \
  --input-path forest.gpkg \
  --output-path forest_smooth.gpkg \
  --tolerance 2.0 \
  --smoothing-iterations 1 \
  --overwrite
```
**Use when**: You want to keep most of the boundary detail but just smooth the roughness

### Option B: Moderate Smoothing (Balance)
```bash
python -m src.smooth_polygons \
  --input-path forest.gpkg \
  --output-path forest_smooth.gpkg \
  --tolerance 5.0 \
  --smoothing-iterations 2 \
  --overwrite
```
**Use when**: You want a good balance between detail and simplification

### Option C: Heavy Smoothing (Simplify)
```bash
python -m src.smooth_polygons \
  --input-path forest.gpkg \
  --output-path forest_smooth.gpkg \
  --tolerance 10.0 \
  --smoothing-iterations 3 \
  --overwrite
```
**Use when**: You want to significantly simplify complex boundaries

---

## Parameters Explained

| Parameter | What it Does | For Your Case |
|-----------|---|---|
| **--input-path** | GeoPackage to read | Your forest data file |
| **--output-path** | GeoPackage to write | Where to save smoothed version |
| **--tolerance** | Remove vertices closer than this distance (in meters) | 2-10m suggested |
| **--smoothing-iterations** | Number of smoothing passes (Chaikin) | 1-3 suggested |
| **--overwrite** | Overwrite output file if exists | Use this for testing |
| **--input-layer** | Process only specific layer | Use if you have multiple layers |
| **--processing-crs** | Metric CRS for calculations | EPSG:2193 (default, good for NZ) |

---

## Step-by-Step Process

### 1. Test with Light Settings
```bash
python -m src.smooth_polygons \
  --input-path forest.gpkg \
  --output-path test_smooth_light.gpkg \
  --tolerance 2.0 \
  --smoothing-iterations 1
```

### 2. Inspect the Output
- Open **test\_smooth\_light.gpkg** in QGIS or your GIS tool
- Check if the polygon complexity is reduced to your liking
- If still too complex, try moderate settings

### 3. Try Moderate Settings (if needed)
```bash
python -m src.smooth_polygons \
  --input-path forest.gpkg \
  --output-path test_smooth_moderate.gpkg \
  --tolerance 5.0 \
  --smoothing-iterations 2
```

### 4. Compare Both Outputs
- Compare complexity vs. detail preservation
- Choose the one that works best for your analysis

### 5. Use Your Chosen Version for Next Steps
```bash
# Option 1: Use the smoothed version as-is
cp test_smooth_moderate.gpkg forest_final.gpkg

# Option 2: Merge adjacent polygons after smoothing
python -m src.merge_polygons \
  --input-path test_smooth_moderate.gpkg \
  --class-field class_name \
  --output-path forest_merged_smooth.gpkg
```

---

## Understanding the Parameters

### Tolerance (Simplification)
Removes vertices that are within N meters of their neighbors
- **2.0m**: Keeps almost all vertices, minimal simplification
- **5.0m**: Moderate simplification
- **10.0m**: Significant simplification
- **20.0m+**: Heavy simplification

For complex forest data:
- Start with 2-5m
- Increase if you need less complexity
- Decrease if you're losing important boundary detail

### Smoothing Iterations (Chaikin)
Applies curve smoothing algorithm N times
- **0**: No smoothing (just simplification from tolerance)
- **1**: Subtle smoothing (default)
- **2**: More rounded corners
- **3+**: Very smooth, rounded appearance

For complex forest data:
- Start with 1 iteration
- Use 2 if you want rounder boundaries
- Use 3+ only if you need very smooth results

---

## Troubleshooting

### "Output looks too simplified"
→ Reduce **--tolerance** (try 1.0 or 2.0)

### "Boundaries are still too jagged"
→ Increase **--smoothing-iterations** (try 2 or 3)

### "Boundaries lost important detail"
→ Reduce **--tolerance**
→ Reduce **--smoothing-iterations**

### "File already exists" error
→ Add **--overwrite** flag to replace it
→ Or use a different **--output-path**

### "Processing is slow"
→ Reduce **--tolerance** (fewer vertices = faster)
→ Reduce **--smoothing-iterations**
→ Or use **--input-layer** to process one layer at a time

---

## Example Workflow

```bash
# 1. Test light smoothing
python -m src.smooth_polygons \
  --input-path forest_data.gpkg \
  --output-path forest_smooth_test.gpkg \
  --tolerance 3.0 \
  --smoothing-iterations 1

# 2. Check the results visually
# (inspect forest_smooth_test.gpkg)

# 3. If good, use it
# If not complex enough, try merging
python -m src.merge_polygons \
  --input-path forest_smooth_test.gpkg \
  --class-field forest_type \
  --output-path forest_smooth_merged.gpkg
```

---

## Command Template (Copy & Modify)

```bash
python -m src.smooth_polygons \
  --input-path YOUR_INPUT_FILE.gpkg \
  --output-path YOUR_OUTPUT_FILE.gpkg \
  --tolerance 5.0 \
  --smoothing-iterations 2 \
  --overwrite
```

Just replace:
- **YOUR\_INPUT\_FILE.gpkg** with your actual file
- **YOUR\_OUTPUT\_FILE.gpkg** with desired output name
- **5.0** with your chosen tolerance (2-10 recommended)
- **2** with your chosen iterations (1-3 recommended)

---

**Next**: Run one of the example commands and inspect the output!
