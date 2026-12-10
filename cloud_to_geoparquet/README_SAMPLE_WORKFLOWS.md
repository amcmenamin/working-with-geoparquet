# Sample Workflows

Worked examples that combine the tools, from building a STAC GeoParquet
catalog to querying cloud data without downloading it. Run every command from
the **cloud_to_geoparquet** folder. The commands use Windows PowerShell line
continuations (a backtick at the end of a line).

This guide uses two kinds of catalog; see
[Two Kinds Of Catalog](README.md#two-kinds-of-catalog):

- **STAC GeoParquet catalog**: one **.parquet** file made by
  **src.run_create_stac**, listing STAC Collections or Items.
- **DuckDB catalog**: a **.duckdb** database of views made by
  **src.run_extract_geoparquet**.

Contents:

- [Part 1: New Zealand Topographic Data – STAC GeoParquet And A Local DuckDB Catalog](#part-1-new-zealand-topographic-data--stac-geoparquet-and-a-local-duckdb-catalog)
- [Part 2: New Zealand Topographic Data – Cloud Views, Downloads And Areas](#part-2-new-zealand-topographic-data--cloud-views-downloads-and-areas)
- [Part 3: New Zealand Open Imagery](#part-3-new-zealand-open-imagery)
- [Part 4: Use An Existing STAC GeoParquet Catalog](#part-4-use-an-existing-stac-geoparquet-catalog)

---

## Part 1: New Zealand Topographic Data – STAC GeoParquet And A Local DuckDB Catalog

### Create A STAC GeoParquet Catalog Of The Latest Layers

LINZ publishes its topographic GeoParquet layers with a STAC Catalog at
**https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json**. Each layer has a
**latest** Collection, which always points at the current data, plus
historical versions.

Write one row per layer, each pointing at its **latest** GeoParquet file:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  C:\Data\toposource\nz_latest\nz_topographic_data.parquet `
  --catalog-depth collection `
  --workers 8 `
  --overwrite
```

This reads every layer, about 86 **latest** Collections, in a few seconds.
The rows point at the published files rather than copies, so the catalog stays
current as LINZ updates the data.

A few Collections are reported as skipped because their bbox is not
longitude/latitude. Three topo50 layers use NZTM2000 metres; add
**--source-proj-code EPSG:2193** to keep them. The others have invalid bboxes
in the source metadata.

### Include Every Historical Version

Add **--recursive-catalogs** to follow the whole STAC tree, including every
**year=...** and **commit=...** version of each layer as well as **latest**:

```powershell
uv run python -m src.run_create_stac `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  C:\Data\toposource\nz_all_versions\nz_topographic_data_all_versions.parquet `
  --catalog-depth collection `
  --recursive-catalogs `
  --workers 8 `
  --overwrite
```

This makes many more HTTP requests and takes longer. You do not need it to get
every layer: the command above already includes all of them.

### Add The STAC GeoParquet Catalog To A DuckDB Catalog

To query the STAC GeoParquet catalog by name, create a DuckDB catalog with a
view over each **.parquet** file in the folder:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\toposource\nz_latest `
  --catalog-name nz_topographic_data.duckdb `
  --overwrite
```

This creates **C:\Data\toposource\nz_latest\nz_topographic_data.duckdb** with a
view called **nz_topographic_data**. The views use relative paths, so keep the
**.duckdb** file and the **.parquet** files in the same folder, and open
DuckDB from that folder:

```powershell
cd C:\Data\toposource\nz_latest
duckdb nz_topographic_data.duckdb
```

```sql
SELECT title, assets.parquet.href
FROM nz_topographic_data
ORDER BY title;
```

For more queries, see [README_DUCKDB_SQL.md](README_DUCKDB_SQL.md).

---

## Part 2: New Zealand Topographic Data – Cloud Views, Downloads And Areas

These commands read the layers directly, using a list of layer names instead
of a STAC catalog. Two configuration files work together:

- **src/config/nztopo_layers.yml** lists the layers and their themes, for
  example **airport: transport**.
- **src/config/url_data_paths.yml** gives each source's base URL and a data
  path template. Each layer name from the list is put into the template.

For the development version of the NZ topographic data:

```yaml
nztopodev:
  url: https://d1jzh93b1t1cv.cloudfront.net/data
  # {layer_name} is replaced by each layer, for example
  # airport/latest/airport.parquet
  data_path: "{layer_name}/latest/{layer_name}.parquet"
```

**nztopodev** is the default **--url-data-path**, and the output is written in
a subfolder with the same name.

### DuckDB Catalog Of Cloud Data, Without Downloading

**--catalog-only** creates a DuckDB catalog whose views point straight at the
files in the cloud. You can query the data locally with DuckDB without
downloading it:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --catalog-only `
  --export-folder C:\Data\toposource\nz_latest
```

This creates **C:\Data\toposource\nz_latest\nztopodev\catalog.duckdb**, with
one view per layer. Queries read the remote files over HTTPS each time, so
they need network access and these settings in each new DuckDB session:

```sql
INSTALL httpfs; LOAD httpfs;
INSTALL spatial; LOAD spatial;
SET allow_asterisks_in_http_paths = true;

SELECT * FROM airport LIMIT 10;
```

Add **--bbox-name** or **--extent** to limit every view to an area.

### Download The Data As GeoParquet

Copy every layer to local GeoParquet files, here converted to GeoParquet 2.0,
and create a DuckDB catalog of the local files:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --geoparquet-version 2.0 `
  --create-catalog `
  --export-folder C:\Data\toposource\nz_latest
```

This writes **C:\Data\toposource\nz_latest\nztopodev\<layer>.parquet** for each
layer, plus **catalog.duckdb** in the same folder. Without a bbox option, every
row of every layer is downloaded, so expect a large download. Add
**--overwrite** to rerun it. See
[GeoParquet Version](USER_GUIDE.md#geoparquet-version) before choosing 2.0.

### Download The Data Into DuckDB Tables

To copy the layers into tables in a DuckDB database you can edit, use
**--export-format duckdb** with **--database-path**:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-config src/config/nztopo_layers.yml `
  --export-format duckdb `
  --database-path C:\Data\toposource\nz_latest\nz_topographic_tables.duckdb
```

Each layer becomes a table. This format does not write GeoParquet files, so
**--geoparquet-version** and **--create-catalog** cannot be used with it.

### Download An Area

Use a named bbox from **src/config/nz_names_bboxes.yml**, or **--extent
WEST,SOUTH,EAST,NORTH**, to download only the features in an area. This
downloads the **island** layer for the Chatham Islands:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names island `
  --bbox-name CHATHAM_ISLANDS `
  --create-catalog `
  --export-folder C:\temp\exports\chatham
```

The output is
**C:\temp\exports\chatham\chatham_islands\nztopodev\island.parquet**, with
**catalog.duckdb** beside it. The bbox name adds the **chatham_islands**
subfolder.

---

## Part 3: New Zealand Open Imagery

LINZ publishes its aerial and satellite imagery as Cloud-Optimized GeoTIFFs,
with a STAC Catalog at
**https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json**. These
commands build STAC GeoParquet catalogs of imagery tiles: they download only
the metadata, not the imagery. Each row is one tile, and
**assets.visual.href** is the URL of its GeoTIFF.

**--catalog-depth item** writes one row per tile and makes one HTTP request per
tile. **--workers** loads several tiles at once; 6 to 8 suits most computers.
Item rows include their Collection's fields, such as **linz:region**, by
default.

### 10 m Satellite Imagery For New Zealand

**--href-match** keeps the Collections whose link contains every given term,
and **--href-exclude** drops those that contain any excluded term:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  C:\Data\imagery\stac\imagery_new_zealand_10m.parquet `
  --href-match new-zealand `
  --href-match 10m `
  --href-exclude rgbnir `
  --catalog-depth item `
  --workers 6 `
  --overwrite
```

Without **--href-match 10m**, **new-zealand** also matches the 0.5 m nearshore
islands and North Island Collections.

### One Region

All the RGB imagery Collections for the Bay of Plenty:

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  C:\Data\imagery\stac\imagery_bay_of_plenty.parquet `
  --href-match bay-of-plenty `
  --href-exclude rgbnir `
  --catalog-depth item `
  --workers 8 `
  --overwrite
```

### All RGB And Near-Infrared Imagery

```powershell
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  C:\Data\imagery\stac\nz_imagery_rgbnir.parquet `
  --href-match rgbnir `
  --catalog-depth item `
  --workers 8 `
  --overwrite
```

This covers every RGB-NIR survey, so it can mean tens of thousands of
requests. Test a single region first.

### Find Tiles For An Area

Query a tile catalog with DuckDB to list the GeoTIFFs that cover an area:

```sql
INSTALL spatial; LOAD spatial;

SELECT id, "linz:slug", assets.visual.href AS cog_href
FROM 'C:/Data/imagery/stac/imagery_bay_of_plenty.parquet'
WHERE ST_Intersects(geometry, ST_MakeEnvelope(176.1, -37.75, 176.3, -37.6));
```

---

## Part 4: Use An Existing STAC GeoParquet Catalog

Some datasets already publish a STAC GeoParquet catalog. You can filter it to
find the files for your area of interest without reading the whole dataset.

### Forest Typology: Find The GeoTIFF Tiles For One Area

The Forest Typology dataset on Source Cooperative publishes its STAC Items as
**items.parquet**: about 1.2 million rows, one per GeoTIFF tile per year. Its
entry in **url_data_paths.yml** is:

```yaml
forest-typology-catalogs-source_coop:
  url: https://data.source.coop
  data_path: epoch/forest-typology-2020/v2_beta/{layer_name}.parquet
```

Use **src.run_extract_geoparquet** with **--query** to download only the rows
for one MGRS cell and year. Column names with a colon, such as
**forty:cell**, are accepted as they are:

```powershell
uv run python -m src.run_extract_geoparquet `
  --layer-names items `
  --url-data-path forest-typology-catalogs-source_coop `
  --query forty:cell=59G `
  --query year=2025 `
  --export-folder C:\Data\forest_typology
```

The tool runs this query against the remote file:

```sql
SELECT * FROM read_parquet('https://data.source.coop/epoch/forest-typology-2020/v2_beta/items.parquet')
WHERE "forty:cell" = '59G' AND year = 2025
```

It writes 159 rows, one per tile, to
**C:\Data\forest_typology\forest-typology-catalogs-source_coop\items.parquet**.
Each row's **assets.data.href** is the URL of a GeoTIFF:

```sql
SELECT title, assets.data.href
FROM 'C:/Data/forest_typology/forest-typology-catalogs-source_coop/items.parquet';
```

**src.run_extract_stac_geoparquet** cannot be used for this dataset: its assets
are GeoTIFFs, not GeoParquet, and its titles (such as **MGRS 59G, tile 13_19**)
are not valid file names.

### NZ Topographic Layers: Extract Features For An Area

When each row of a STAC GeoParquet catalog points at a GeoParquet layer, as in
the catalog from [Part 1](#part-1-new-zealand-topographic-data--stac-geoparquet-and-a-local-duckdb-catalog),
**src.run_extract_stac_geoparquet** exports the features inside a bbox from
each selected layer. This exports the main transport layers for the Wellington
region:

```powershell
uv run python -m src.run_extract_stac_geoparquet `
  C:\Data\toposource\nz_latest\nz_topographic_data.parquet `
  --export-folder C:\Data\toposource\exports `
  --where "title IN ('road_line', 'railway_line', 'bridge_line', 'airport')" `
  --bbox-name GREATER_WELLINGTON_REGION `
  --overwrite
```

- **Selection:** **--where** selects four rows by **title**. All four layers
  use longitude/latitude (EPSG:4167). A layer in projected coordinates would
  be skipped with a message, because a longitude/latitude bbox cannot filter
  it.
- **Output:**

  ```text
  C:\Data\toposource\exports\greater_wellington_region\
  ├── airport.parquet
  ├── bridge_line.parquet
  ├── railway_line.parquet
  ├── road_line.parquet
  └── extract_stac_geoparquet.log
  ```

- **Data read:** only the features inside the Wellington bbox are read from
  the remote layers. **road_line** is the largest, so it takes the longest.

Check the selection in DuckDB before exporting, using the same **WHERE**:

```sql
SELECT id, title, assets.parquet.href
FROM 'C:/Data/toposource/nz_latest/nz_topographic_data.parquet'
WHERE title IN ('road_line', 'railway_line', 'bridge_line', 'airport');
```

To query the exported layers by name, add a DuckDB catalog:

```powershell
uv run python -m src.run_extract_geoparquet `
  --catalog-folder C:\Data\toposource\exports\greater_wellington_region `
  --catalog-name wellington_transport.duckdb
```

---

## More Information

- [USER_GUIDE.md](USER_GUIDE.md): every **src.run_extract_geoparquet** and
  **src.run_extract_stac_geoparquet** option
- [USER_GUIDE_CREATE_PARQUET_STAC.md](USER_GUIDE_CREATE_PARQUET_STAC.md):
  creating STAC GeoParquet catalogs
- [USER_GUIDE_CATALOG_OPTIONS.md](USER_GUIDE_CATALOG_OPTIONS.md): choosing a
  DuckDB catalog option
- [README_DUCKDB_SQL.md](README_DUCKDB_SQL.md): DuckDB SQL examples
