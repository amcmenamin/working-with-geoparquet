# Command Reference

Every command, its options and defaults. Run any command from the
**forest\_typology** directory as **uv run \<command\>**; add
**--help** to print its options.

For a tour of the tools see **README.md**. For the Forest Typology workflow see
**USER\_GUIDE.md**.

- Raster commands: **rasterbands-to-geoparquet**, **raster-to-bands**,
  **raster-polygonize**, **create-single-tiff-vrt**, **classify-vrt-bands**
- Forest Typology commands: **classify-and-export**, **add-forest-class-name**,
  **identify-areas-of-change**, **merge-change-polygons**,
  **report-each-year-change**
- Vector commands: **merge-polygons**, **smooth-polygons**,
  **split-polygons**, **reproject-geopackage**

## Raster source options

**rasterbands-to-geoparquet**, **raster-to-bands** and **raster-polygonize**
share these options for choosing the input raster.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | | A local TIFF or HTTP(S) URL. When given, the options below are ignored |
| **--data-path** | **https://data.source.coop/epoch/forest-typology-2020/** | Base folder or URL |
| **--version** | **v2\_beta** | Dataset version |
| **--year** | **2025** | Year |
| **--location** | **60G** | Map sheet |
| **--tile-name** | **raster\_60G\_20\_16\_3.tif** | TIFF file name |

Without **--input-path**, the source is
**{data-path}/{version}/{year}/{location}/{tile-name}**. URLs on **source.coop**
are rewritten to **data.source.coop**.

---

## rasterbands-to-geoparquet

Writes every raster cell as one polygon row, with one **band\_N** column per
band. The raster's CRS is kept.

| Option | Default | Meaning |
| --- | --- | --- |
| **--export-path** | required | Output **.parquet** file |
| **--row-group-size** | **100000** | Rows per processing batch and Parquet row group |

All cells are written, including nodata. The export file is replaced if it
exists.

```powershell
uv run rasterbands-to-geoparquet --input-path C:\data\source.tif --export-path exports\source.parquet
```

## raster-to-bands

Writes one single-band GeoTIFF per source band, named
**\<source\>\_band\_\<N\>.tif**.

| Option | Default | Meaning |
| --- | --- | --- |
| **--output-folder** | required | Folder for the band TIFFs |
| **--overwrite** | off | Replace existing band TIFFs |

```powershell
uv run raster-to-bands --input-path C:\data\source.tif --output-folder exports\bands
```

## raster-polygonize

Merges connected cells with the same value into polygons, one band at a time.
Output rows have **band**, **value** and **geometry** columns.

| Option | Default | Meaning |
| --- | --- | --- |
| **--output-format** | **geoparquet** | **geoparquet** or **gpkg** |
| **--output-folder** | | GeoParquet: required output folder. GeoPackage: folder for the default file name |
| **--output-path** | **\<output-folder\>/\<source\>.gpkg** | GeoPackage file (GeoPackage output only) |
| **--output-layer-name** | **\<source\>** | GeoPackage layer name. Multi-band rasters add **\_band\_\<N\>** |
| **--values** | all values | Only polygonize cells with exactly these values |
| **--connectivity** | **4** | **4**: cells sharing an edge are merged. **8**: corners too |
| **--include-nodata** | off | Also polygonize nodata regions |
| **--row-group-size** | **100000** | Rows per batch |
| **--overwrite** | off | Replace existing files or layers |
| **--append** | off | Add features to existing GeoPackage layers. Cannot be combined with **--overwrite** |

GeoParquet output writes **\<source\>\_band\_\<N\>.parquet** per band. With
**--values**, each value stays distinct in the **value** column. A band with no
matching cells creates no file or layer, and is listed when the command ends.
Other layers already in the GeoPackage are kept.

```powershell
uv run raster-polygonize `
  --input-path C:\data\scores-class.tif `
  --output-format gpkg `
  --output-path C:\data\classes.gpkg `
  --output-layer-name forest_classes `
  --values 1 2 7
```

## create-single-tiff-vrt

Creates a local VRT that points at a local or HTTP(S) TIFF, keeping every band.
The VRT does not copy pixel data, so a VRT of a remote TIFF needs network
access whenever it is opened.

| Argument | Default | Meaning |
| --- | --- | --- |
| **tiff** (positional) | required | Source **.tif** or **.tiff** path or URL |
| **--output** | **\<source\>.vrt** beside a local source | Output VRT. Required for a URL source |
| **--overwrite** | off | Replace an existing VRT |

```powershell
uv run create-single-tiff-vrt C:\data\source.tif
```

## classify-vrt-bands

For every pixel, compares the selected bands and writes the number of the
highest-scoring band to a single-band **uint8** GeoTIFF.

| Argument | Default | Meaning |
| --- | --- | --- |
| **vrt** (positional) | required | Source VRT |
| **--bands** | required | One-based band numbers to compare |
| **--minimum-confidence** | none | Pixels whose best score is below this become **0** |
| **--group** | none | Bands scored together, such as **--group 1 7**. Repeat for more groups |
| **--output** | **\<source\>-class.tif** beside the VRT | Output TIFF |
| **--overwrite** | off | Replace an existing output |

Output values:

- **1** to **254**: the winning band number.
- **0**: uncertain; the winning score is below **--minimum-confidence**.
- **255**: nodata; at least one selected band is **255**.

Ties go to the band listed first in **--bands**.

A **--group** competes with the sum of its bands' scores, and the minimum
confidence applies to that sum. Where the group wins, the output is its
highest-scoring band. **classify-and-export** and **identify-areas-of-change**
group bands by layer automatically, so **primary\_forest** scores band 1 plus
band 7.

```powershell
uv run classify-vrt-bands C:\data\source.vrt --bands 1 2 4 5 6 7 --group 1 7 --minimum-confidence 130
```

---

## classify-and-export

Classifies every ForTy raster for one year and exports the configured classes
to one GeoPackage per map sheet. See **USER\_GUIDE.md** step 1.

| Option | Default | Meaning |
| --- | --- | --- |
| **--year** | required | Year to process |
| **--output-folder** | required | Folder for VRTs, class TIFFs, GeoPackages and the log |
| **--catalog-path** | | Catalog GeoParquet listing the rasters. This or **--hrefs-path** is required |
| **--hrefs-path** | | References YAML listing TIFF URLs by year, in place of a catalog |
| **--catalog-year-field** | **forty:year** | Catalog year column |
| **--catalog-href-field** | **assets** | Catalog column holding **data.href** or URL strings |
| **--allowed-host** | **data.source.coop** | Host raster URLs may use, HTTPS only. Repeat for more |
| **--bands** | **1 2 4 5 6 7** | Bands to compare |
| **--minimum-confidence** | **130** | Minimum winning score |
| **--layers-path** | **src/forest\_typology/config/forest\_typology\_layers.yml** | Layer names and class values to export |
| **--keep-class-tiffs** | off | Keep the intermediate **\<tile\>-class.tif** files |
| **--overwrite** | off | Rebuild class TIFFs and replace layers that already exist |

Bands are scored by layer: a layer with more than one value, such as
**primary\_forest** (**1 7**), competes with the sum of those bands' scores.

Outputs are **raster\_\<map-sheet\>\_\<year\>.gpkg**, **\<tile\>.vrt** and
**classify\_and\_export\_forest\_typology\_\<year\>.log**. Existing VRTs and class
TIFFs are reused, and layers that already exist when the run starts are
skipped. With **--overwrite**, class TIFFs are rebuilt and each existing layer
is replaced by the first tile with matching polygons. VRTs are always reused.

## add-forest-class-name

Adds a **class\_name** column to every GeoPackage layer listed in the class YAML,
changing the GeoPackage in place.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | required | GeoPackage to update |
| **--classes-path** | **src/forest\_typology/config/forest\_band\_class.yml** | Class names keyed by layer name |

Layers not in the YAML are left unchanged. If any matching layer already has
**class\_name**, nothing is changed and an error is reported.

## identify-areas-of-change

Pairs the tiles for two years, from a catalog or from two folders of VRTs,
classifies both years in memory and records where one layer changed. See
**CHANGE\_DETECTION\_GUIDE.md**.

| Option | Default | Meaning |
| --- | --- | --- |
| **--catalog-path** | | STAC catalog GeoParquet. This, or both year folders, is required |
| **--year1-folder** | | Folder of VRTs for the earlier year |
| **--year2-folder** | | Folder of VRTs for the later year |
| **--catalog-year-field** | **forty:year** | Catalog year column |
| **--catalog-href-field** | **assets** | Catalog column holding **data.href** or URL strings |
| **--catalog-tile-field** | **forty:tile\_id** | Catalog column used to pair years; without it, the TIFF file name is used |
| **--allowed-host** | **data.source.coop** | Host catalog URLs may use, HTTPS only. Repeat for more |
| **--year1** | required, except with **--each-year** | Earlier year. With **--each-year**: first year of the range (default: the catalog's first) |
| **--year2** | required, except with **--each-year** | Later year. With **--each-year**: last year of the range (default: the catalog's last) |
| **--each-year** | off | Catalog only: run every consecutive pair of catalog years from **--year1** to **--year2**, each into **\<output-folder\>/change-\<y1\>-\<y2\>** |
| **--output-folder** | required | Folder for the outputs and the log |
| **--merge** | off | After the tiles, run **merge-change-polygons** into **forest\_change\_\<layer\>\_\<y1\>\_\<y2\>.gpkg** in the output folder (each pair's subfolder with **--each-year**) |
| **--bbox** | | **MINX MINY MAXX MAXY** in WGS84 degrees: only tiles intersecting this box |
| **--aoi-path** | | Vector file: only tiles intersecting its features. Not with **--bbox** |
| **--aoi-layer** | | Layer to read from **--aoi-path** |
| **--pattern** | **\*** | Only tiles whose name matches, such as **raster\_59G\_\*** |
| **--layer** | **plantation\_forest** | Layer from the layers YAML to track |
| **--layers-path** | **src/forest\_typology/config/forest\_typology\_layers.yml** | Layer names and class values |
| **--classes-path** | **src/forest\_typology/config/forest\_band\_class.yml** | Class names written to the CSVs |
| **--bands** | **1 2 4 5 6 7** | Bands to compare |
| **--minimum-confidence** | **130** | Minimum winning score; cells below it are nodata |
| **--keep-intermediate** | off | Also write each year's class and layer-mask TIFFs |
| **--overwrite** | off | Rebuild tiles whose outputs already exist, and the GeoPackage with **--merge** |

Outputs per tile, where **\<tile\>\_\<layer\>** is, for example,
**raster\_59G\_20\_11\_12\_plantation\_forest**:

| File | Type | Values |
| --- | --- | --- |
| **\<tile\>\_\<layer\>\_change\_\<y1\>\_\<y2\>.tif** | **int8** | **1** gained, **0** no change, **-1** lost, **-128** nodata |
| **\<tile\>\_\<layer\>\_transition\_\<y1\>\_\<y2\>.tif** | **uint8** | **from\_code × 10 + to\_code** where the cell moved into or out of the layer; **0** otherwise; **255** nodata |
| **\<tile\>\_\<layer\>\_transitions\_\<y1\>\_\<y2\>.csv** | CSV | Cells and hectares per transition code |

A layer's code is its one-based position in the layers YAML. The run also
writes **all\_tiles\_\<layer\>\_transitions\_\<y1\>\_\<y2\>.csv** and
**identify\_areas\_of\_change\_\<y1\>\_\<y2\>.log**. Tiles are selected when their
footprint intersects **--bbox** or **--aoi-path**, and are processed whole.
Catalog pairs whose grids differ fail without being read. Tiles with all
three outputs are skipped unless **--overwrite** is given. A failed tile is logged and the
run continues; the exit code is then **1**. With **--each-year**, each pair
writes the usual outputs to its own **change-\<y1\>-\<y2\>** subfolder, and
**identify\_areas\_of\_change\_each\_year\_\<first\>\_\<last\>.log** in
**--output-folder** lists the gained, lost and net hectares for every pair.
With **--merge**, an existing GeoPackage is kept when no tile was processed
(unless **--overwrite**), and otherwise rebuilt. A failed merge sets the exit
code to **1**.

---

## merge-change-polygons

Merges the tile outputs of **identify-areas-of-change** into one GeoPackage in
NZTM2000 (EPSG:2193). See **CHANGE\_DETECTION\_GUIDE.md**.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-folder** | required | Folder of **identify-areas-of-change** outputs |
| **--year1** | required | Earlier year, as in the tile names |
| **--year2** | required | Later year, as in the tile names |
| **--layer** | **plantation\_forest** | Layer the tiles were run for |
| **--output-path** | **\<input-folder\>/forest\_change\_\<layer\>\_\<year1\>\_\<year2\>.gpkg** | Output GeoPackage |
| **--classes-path** | **src/forest\_typology/config/forest\_band\_class.yml** | Class names for the transition layer |
| **--simplify-tolerance** | **0** | Coverage-simplify the merged polygons by this many metres |
| **--overwrite** | off | Replace an existing output |

Layers, each ending in the forest typology layer: **forest\_change\_\<layer\>**
(**value** 1 gained, -1 lost), **forest\_transition\_\<layer\>** (**value** is
the transition code, with layer and class names) and the table
**forest\_transition\_summary\_\<layer\>**, also written as
**\<output-stem\>\_summary.csv**.
Every changed patch is kept. Tiles are polygonized in their own grid,
reprojected and merged where polygons of the same value touch or overlap.
**area\_ha** is true (ellipsoidal) area. The log,
**merge\_change\_polygons\_\<layer\>\_\<year1\>\_\<year2\>.log**, is written in the
input folder.

---

## report-each-year-change

Combines the CSVs of an **identify-areas-of-change --each-year** run into
tables, a workbook and bar charts, saved in the top folder. See
**CHANGE\_DETECTION\_GUIDE.md**.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-folder** | required | The **--output-folder** of the **--each-year** run, holding the **change-\<y1\>-\<y2\>** subfolders |
| **--layer** | **plantation\_forest** | Layer the run tracked |
| **--area-name** | none | Name at the start of chart titles, such as **Gisborne** |
| **--no-charts** | off | Write the tables only |

Outputs, with **\<stem\>** = **\<layer\>\_each\_year\_\<first\>\_\<last\>**:

| File | Contents |
| --- | --- |
| **\<stem\>\_summary.csv** | One row per year pair: gained, lost, net, cumulative net and turnover hectares, tile sums and **basis** |
| **\<stem\>\_transitions.csv** | Every transition code for every pair |
| **\<stem\>\_by\_tile.csv** | Gained, lost and net hectares per tile and pair |
| **\<stem\>\_by\_tile\_transitions.csv** | Every tile CSV row, stacked |
| **\<stem\>.xlsx** | The four tables as sheets |
| **\<stem\>\_gained\_lost.png**, **\_net.png**, **\_cumulative\_net.png**, **\_by\_tile.png** | Bar charts |

Hectares are the merged areas from **--merge** (**basis** **merged**). If any
pair has no merge summary, every pair uses the tile CSV sums instead
(**basis** **tile sums**), which count overlapping tiles twice. The by-tile
chart is drawn for up to four tiles. The log is
**report\_each\_year\_change\_\<layer\>.log** in the input folder.

---

## merge-polygons

Dissolves polygons that share an edge and have the same class value. Polygons
touching only at a corner stay separate. The output keeps only the class field
and geometry.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | required | A GeoPackage file, or a folder of GeoPackages |
| **--class-field** | required | Field to merge by |
| **--output-path** | file input: required. Folder input: **\<input-path\>\\merge\\merged\_\<input-layer\>.gpkg** | Output GeoPackage. For file input it must end in **.gpkg**. For folder input, a path not ending in **.gpkg** is an output folder that receives **merged\_\<input-layer\>.gpkg** |
| **--input-layer** | all layers | Process one layer. Required for folder input |
| **--skip-layers** | **other\_land** | Layers to leave out when processing all layers. Give **--skip-layers** with no names to process every layer. Ignored with **--input-layer** |
| **--output-layer** | **\<input-layer\>\_merged** (file input), **\<input-layer\>** (folder input) | Output layer name, with **--input-layer** only |
| **--simplify-tolerance** | **0** (off) | Coverage simplification in metres |
| **--processing-crs** | **EPSG:2193** | Metric CRS for merging and simplifying |
| **--target-crs** | folder input: **EPSG:4167**. File input: source CRS | Output CRS, applied after merging and simplifying |
| **--overwrite** | off | Replace output layers that already exist. Other layers in the output GeoPackage are always kept |

**File input** processes each layer and writes it to the output, keeping other
layers already in the output GeoPackage. Output stays in the source CRS unless
**--target-crs** is given. If the source CRS is not metric, simplification is
done in **--processing-crs** and the result is transformed back.

**Folder input** reads **--input-layer** from every **\*.gpkg** directly in the
folder, skipping files without it and never reading the output. Everything is
transformed to **--processing-crs**, merged and simplified, then transformed to
**--target-crs**. The result is added as a layer to the output GeoPackage,
which is created if needed. Point several runs at the same **.gpkg** to collect
one layer per run in a single database.

Simplification moves each shared boundary once, so neighbouring classes stay
free of gaps and overlaps. Start with the raster pixel size.

Log: **\<output-stem\>\_merge\_polygons.log**.

## smooth-polygons

Simplifies and smooths polygon boundaries with Chaikin corner-cutting. Other
attributes are kept.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | required | Input GeoPackage |
| **--output-path** | required | Output GeoPackage; must end in **.gpkg**. Created if needed, otherwise the layers are added to it |
| **--input-layer** | all layers | Process one layer |
| **--output-layer** | **\<input-layer\>\_smoothed** | Output layer name, with **--input-layer** only |
| **--tolerance** | **0** | Coverage simplification before smoothing, in metres. The same step as **merge-polygons --simplify-tolerance** |
| **--smoothing-iterations** | **1** | Chaikin passes. **0** simplifies only |
| **--processing-crs** | **EPSG:2193** | Metric CRS used when a layer's CRS is not in metres. Output returns to each layer's source CRS |
| **--max-vertices** | off | After smoothing, split any polygon with more vertices than this, as **split-polygons** does. Use **250000** for ArcGIS Pro |
| **--overwrite** | off | Replace matching output layers |

Simplify in one place only. If you used **merge-polygons --simplify-tolerance**,
leave **--tolerance** at **0**: simplifying twice compounds the effect. Both use
the same code, so results match whichever command does it. Layers already in a
metric CRS, such as UTM, are processed without reprojection. Polygons that
collapse during simplification are dropped and logged.

Each iteration roughly doubles the vertex count. Classes are smoothed
independently, so small gaps or overlaps can appear between them.

Log: **\<output-stem\>\_smooth\_polygons.log**.

## split-polygons

Splits any polygon with more than **--max-vertices** vertices into pieces under
that limit. ArcGIS Pro recommends at most 250,000 vertices per polygon, and a
merged national forest class can hold millions. Smaller features are copied
unchanged.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | required | Input GeoPackage |
| **--output-path** | required | Output GeoPackage; must end in **.gpkg**. Created if needed, otherwise the layers are added to it |
| **--input-layer** | all layers | Process one layer |
| **--output-layer** | **\<input-layer\>\_split** | Output layer name, with **--input-layer** only |
| **--max-vertices** | **250000** | Most vertices per output feature |
| **--overwrite** | off | Replace matching output layers |

How it splits:

- A polygon over the limit is cut in half across the longer side of its
  bounding box, and each half again, until every piece is under the limit
  (like PostGIS **ST\_Subdivide**).
- The fragments of one half are kept together as a MultiPolygon, so a cut
  adds few features. Layers that gain a split piece are written as
  MultiPolygon.
- Every piece keeps the source feature's attributes. Total area is
  unchanged, and pieces meet edge to edge along straight cut lines.
- Smoothing can leave a polygon slightly self-intersecting. A piece that comes
  out invalid is repaired with **make\_valid()**.

To split as part of smoothing instead, use **smooth-polygons --max-vertices**.

Log: **\<output-stem\>\_split\_polygons.log**.

## reproject-geopackage

Reprojects every layer of a GeoPackage. Each layer's source CRS is read from
the layer and reported.

| Option | Default | Meaning |
| --- | --- | --- |
| **--input-path** | required | Input GeoPackage |
| **--output-path** | required | Output GeoPackage |
| **--target-crs** | required | Target CRS, for example **EPSG:4167** |
| **--overwrite** | off | Replace an existing output, or the input when both paths are the same |

Log: **\<output-stem\>\_reproject\_geopackage.log**.
