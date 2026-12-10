# Source Code Guide (**src/**)

This folder holds two command-line tools built on [DuckDB](https://duckdb.org/) and its **spatial** extension:

1. **GeoParquet extractor**: reads remote, cloud-hosted GeoParquet layers (NZ Topo, Overture, OpenStreetMap LayerCake and others) and keeps only the features that fall inside one or more bounding boxes. It writes them to local GeoParquet files or DuckDB tables, and can also record them in a **DuckDB catalog** (a **.duckdb** database of views).
2. **STAC GeoParquet creator**: reads a STAC Collection or Catalog (JSON, from a local path or an HTTP(S) URL) and writes it out as a **STAC GeoParquet catalog**: one metadata-only [stac-geoparquet](https://github.com/stac-utils/stac-geoparquet) **.parquet** file.

The two catalogs are unrelated formats; see [Two Kinds Of Catalog](../README.md#two-kinds-of-catalog). In the code, **GeoParquetCatalog** and the **--catalog-\*** options of **run\_extract\_geoparquet.py** are about the DuckDB catalog; **catalog\_depth**, **recursive\_catalogs** and the **\_collections\_from\_catalog()** family in **create\_parquet\_stac.py** are about the STAC Catalog JSON being read.

For command-line usage, see **../USER\_GUIDE.md**, **../USER\_GUIDE\_CATALOG\_OPTIONS.md** and **../USER\_GUIDE\_CREATE\_PARQUET\_STAC.md**. This document explains how the code is put together.

---

## Module map

| File | Role | Main elements |
|---|---|---|
| **configuration.py** | Loads YAML config | **Config** |
| **named\_bboxes.py** | Loads named bounding boxes | **NamedBBoxes**, **BBox** |
| **read\_aoi.py** | Reads area-of-interest extents from a GeoPackage | **ReadAoi** |
| **extract\_geoparquet\_layer.py** | Queries and exports one remote GeoParquet layer | **GeoParquetLayer** |
| **geoparquet\_catalog.py** | Keeps a DuckDB catalog of views over exports | **GeoParquetCatalog**, **CatalogEntry**, **CatalogExtent** |
| **run\_extract\_geoparquet.py** | **CLI entry point** for extraction | **parse\_arguments()**, **main()** |
| **run\_extract\_stac\_geoparquet.py** | **CLI entry point**: extracts the layers listed in a STAC GeoParquet file | **StacLayer**, **load\_stac\_layers()**, **main()** |
| **create\_parquet\_stac.py** | Converts STAC JSON to stac-geoparquet | **create\_stac\_geoparquet()**, **main()** |
| **run\_create\_stac.py** | **CLI entry point** for STAC conversion (adds timing) | **main()** |
| **config/** | YAML configuration files | see below |
| **exports/** | Default output folder (generated data, not code) | |

### Import pattern

Each module tries **from src.\<module\> import ...** first and falls back to **from \<module\> import ...** if that fails. This lets the same code run three ways: as a package from the project root (**python -m src.run\_extract\_geoparquet**), as a script from inside **src/**, and as a PyInstaller-frozen executable.

---

## Configuration (**config/**)

| File | Contents |
|---|---|
| **url\_data\_paths.yml** | Named data sources. Each has a **url** (base URL, e.g. a CloudFront or S3 address) and a **data\_path** template. |
| **nztopo\_layers.yml** | Maps each layer name to its theme (e.g. **airport: transport**). The theme can fill a **{theme}** placeholder and is used to select layers with **--theme**. |
| **nz\_names\_bboxes.yml** | Named WGS84 bounding boxes (**\[west, south, east, north\]**) for NZ regions, urban areas and offshore islands. |

**data\_path** templates support three placeholders: **{layer\_name}**, **{date}** and **{theme}**. For example, the Overture source uses **release/{date}/theme={theme}/type={layer\_name}/\***. If the resolved path ends in **/**, the code appends **\*.parquet**.

### **Config** (**configuration.py**)

- Loads a layer mapping (**{layer\_config}\_layers.yml** by default) and the URL source mapping. It then exposes the selected source's **url\_path** and **data\_path**.
- Works out where the config folder is: an explicit argument wins. Otherwise, a frozen (PyInstaller) build looks for a **config/** folder next to the executable, and normal runs use **src/config/**.
- Checks config values when loading and raises a **ValueError** with a clear message if a value has the wrong shape.
- **get\_layer\_theme(layer\_name)** returns the layer's theme, or **None** if it has none.

### **NamedBBoxes** (**named\_bboxes.py**)

- Loads **{name}\_names\_bboxes.yml**, using the same config-folder rules as **Config**.
- Checks that each entry has four numeric coordinates.
- **get\_bbox(name)** (or **bboxes\[name\]**) raises an error that lists the valid names when the name is unknown.

---

## Extraction pipeline

```
run_extract_geoparquet.py (CLI)
   │  parse args → choose layers, source and extents
   ├─► Config / NamedBBoxes / ReadAoi       (inputs)
   ├─► GeoParquetLayer                      (query + export, one per layer × extent)
   └─► GeoParquetCatalog                    (optional: register views + metadata)
```

### **GeoParquetLayer** (**extract\_geoparquet\_layer.py**)

The core class. Each instance stands for one remote layer.

**Assumptions about the source data:** a GeoParquet 1.1 file with a native **geometry** column and a per-row **bbox** struct (**xmin**, **ymin**, **xmax**, **ymax**).

Key elements:

- ****parquet\_url****: fills the **data\_path** template and joins it to **url\_path**. Raises an error if the template needs **date** or **theme** and that value was not given.
- ****bbox****: a property that accepts a named bbox (looked up through **NamedBBoxes**) or an explicit **(west, south, east, north)** tuple, and checks the coordinate order.
- ****NZ\_BBOXES****: the default coverage, which is mainland NZ plus the offshore island groups listed in **NZ\_BBOX\_NAMES**.
- **Spatial filter (the key performance idea).** For each bbox, the SQL first compares the bbox columns:
  ```sql
  bbox.xmax >= west AND bbox.xmin <= east AND bbox.ymax >= south AND bbox.ymin <= north
  AND ST_Intersects(geometry, ST_MakeEnvelope(west, south, east, north))
  ```
  The cheap **bbox** comparisons come first, so DuckDB can skip row groups using Parquet statistics. The exact **ST\_Intersects** test then runs only on the candidates. When there are several bboxes, their conditions are joined with **OR**.
- **Attribute filters (**query**)**: **field = value** pairs joined with **AND**. Field names are checked against a simple-identifier regex (**QUERY\_FIELD\_PATTERN**) to prevent SQL injection.
- ****query\_bboxes()****: runs the filter and returns the rows to Python. It is used for interactive work and tests. **query\_bbox()** with no bbox (and **bbox=None** on the layer) calls **query\_all()**, which applies only the attribute filters.
- ****build\_select\_query(bboxes)****: **None** builds a SELECT with no spatial filter; an empty collection is rejected. It builds the SELECT with every value written into the SQL text as a literal (**\_sql\_literal()**: strings quoted and escaped, booleans as **TRUE**/**FALSE**, finite numbers as-is, anything else rejected; a **None** query value becomes **IS NULL**). Exports and catalog views need SQL text because they store or wrap it, so they cannot use bound **?** parameters. **query\_bboxes()** reuses it.
- ****export\_bbox()** / **export\_new\_zealand()** / **export\_bboxes()** / **export\_all()****: export the filtered rows and return **(output\_path, executed\_sql)**. **export\_bbox()** with no bbox calls **export\_all()**.
  - **parquet** format: runs **COPY (...) TO '\<file\>' (FORMAT PARQUET, COMPRESSION ZSTD)** (plus **GEOPARQUET\_VERSION 'V2'** for 2.0) and writes **exports/\<url\_data\_path\>/\<layer\>\<suffix\>.parquet**. The COPY targets a hidden **.\<name\>.tmp** file that is moved into place with **Path.replace**, so a failed export keeps the previous file. A locked output raises a clear **PermissionError**.
  - **duckdb** format: runs **CREATE TABLE \<layer\>\<suffix\> AS ...** in the given database. It refuses to overwrite a table that already exists.
- ****split\_geometry\_types()****: splits an exported file into one file per **ST\_GeometryType**, named **\<stem\>\_\<type\>.parquet**. Rows with a null geometry go into a **\_null** file.
- ****geoparquet\_version**** (**"1.0"**, **"1.1"** default, **"2.0"**; CLI **--geoparquet-version**): **1.0** and **1.1** use DuckDB's default V1 writer and **2.0** adds **GEOPARQUET\_VERSION 'V2'** to the **COPY** (**\_geoparquet\_copy\_option()**). DuckDB cannot write 1.1, so after each export and split file **finalize\_geoparquet()** upgrades the **geo** metadata: version **1.1.0**, a **covering** for the **bbox** struct column when present, and **orientation**/**edges** copied from the source **geo** metadata (**\_read\_source\_geo\_column()**, cached per URL).
- ****antimeridian\_bbox=True**** (CLI **--antimeridian-bbox**): **finalize\_geoparquet()** also rewrites the file-level **geo** bbox as **west \> east** when the data wraps 180 degrees. **find\_antimeridian\_extent()** bins each feature's x range into 1-degree bins, finds the largest empty run inside (-180, 180), and returns the wrapped bbox when it is under half the plain width. Projected CRSs and non-wrapping data are skipped. The bbox written is kept in **written\_antimeridian\_bbox**.
- **finalize\_geoparquet()** rewrites a file only when there is something to change (always for 1.1; for 1.0 and 2.0 only for an antimeridian bbox). The rewrite is a local copy with **GEOPARQUET\_VERSION 'NONE'** and the edited **geo** JSON in **KV\_METADATA**. 1.x files are written with WKB geometries so the column stays a plain **BYTE\_ARRAY**; 2.0 files keep the native **GEOMETRY** type and its row group statistics.

### **ReadAoi** (**read\_aoi.py**)

Reads a GeoPackage layer through DuckDB's **ST\_Read** and returns **one WGS84 bbox per non-null feature**. It reads the layer's CRS from **ST\_Read\_Meta** and reprojects to **EPSG:4326** before computing each extent. The CLI exports each feature's extent separately, adding the suffixes **\_1**, **\_2**, … to the output names.

### **GeoParquetCatalog** (**geoparquet\_catalog.py**)

Maintains a DuckDB catalog file (**catalog.duckdb** by default; the CLI's **--catalog-name** changes the name). In it, each dataset is a **view** over a Parquet file (or over a filtered remote query), plus three metadata tables:

| Table | Purpose |
|---|---|
| **datasets** | One row per view: layer name, source URL, data location, **source\_kind** (**local**/**remote**), created/updated timestamps. Updated in place with **ON CONFLICT ... DO UPDATE**. |
| **downloads** | One row per local export: file path, size and row count. |
| **extents** | The named bbox(es) used to produce each view. |

Ways to register a dataset:

- **register()**: a freshly exported local file. Also writes a **downloads** row.
- **register\_remote()**: a filtered remote SELECT. Nothing is downloaded, so the view queries the cloud data each time it is read (the CLI's **--catalog-only** mode).
- **register\_existing()** / **register\_folder()**: existing **\*.parquet** files. The extent is read from the GeoParquet **geo** metadata **bbox**. If that is missing, or crosses the antimeridian (**west \> east**), it is calculated with **ST\_Extent\_Agg**.

All writes for one registration happen in a single transaction, and the metadata tables are created or migrated (**ADD COLUMN IF NOT EXISTS**) as needed.

### **run\_extract\_geoparquet.py** (CLI)

- **parse\_arguments()** defines the options and checks which combinations are allowed. For example, **--catalog-only** cannot be combined with **--split-geometry-types**, and the **duckdb** format requires **--database-path**.
- **main()**:
  1. In **--catalog-folder** mode, catalogs the existing files in the folder and stops.
  2. Selects layers from **--layer-names**, a **--theme** filter, **--layer-config**, or the default (**airport**, **building\_point**).
  3. Selects extents from **--bbox-name**, **--extent**, **--extent-geopackage**. All three are optional; with none of them every row is selected (no spatial filter).
  4. For each layer and extent: builds a **GeoParquetLayer**, then exports it (or only catalogs it), then optionally catalogs it and splits it by geometry type.
  5. Logs the executed SQL to **extract\_geoparquet.log** in the export folder.
  6. A **duckdb.Error** while exporting, cataloging or splitting a layer is reported (**report\_layer\_failure()**), that layer's remaining extents are skipped, and the run continues. The failures are listed at the end and **main()** returns exit status 1.
- Before any bbox filter (export, query or **--catalog-only** view), **GeoParquetLayer.check\_geographic\_source()** reads the first source file's GeoParquet **geo** bbox (cached per URL). If it falls outside longitude/latitude ranges it raises **ProjectedLayerError**, because degree bboxes would match no rows. **main()** catches it, skips that layer (all of its extents), and lists the skipped layers at the end. Unreadable or missing metadata skips the check.
- An existing GeoParquet output raises **FileExistsError** unless **--overwrite** is given. **--overwrite** is rejected for the **duckdb** format and **--catalog-only**.

### **run\_extract\_stac\_geoparquet.py** (CLI)

Extracts features from every GeoParquet asset listed in a STAC GeoParquet catalog (for example one written by **run\_create\_stac.py**). In this section, "catalog" means that STAC GeoParquet **.parquet** file, not a DuckDB catalog:

```
run_extract_stac_geoparquet.py (CLI)
   ├─► load_stac_layers()     SELECT id, title, <href field> FROM read_parquet(catalog) WHERE <where>
   └─► GeoParquetLayer        one per selected row, with parquet_url = the asset href
```

- **load\_stac\_layers()** reads a local file or an HTTPS URL (loading **httpfs** for HTTPS). **--href-field** (default **assets.parquet.href**) must be a dotted identifier path and is quoted part by part. **--where** (default **contains(id, 'latest')**) is inserted as the SQL expression after **WHERE**, and is sandboxed by **\_select\_catalog\_rows()**:
  - The catalog is copied into a temp table, then **enable\_external\_access = false** and **lock\_configuration = true** are set before the expression runs, so it cannot read files or URLs or turn access back on.
  - The expression only selects **rowid**s (**\_row\_id()** rejects anything else). A fixed second query reads the rows for those ids, so a bracket-breaking **UNION** can choose catalog rows but not invent them.
  - Semicolons are rejected, which blocks a second statement.
- For an HTTPS STAC GeoParquet catalog, **\_check\_href()** only accepts **https://** and **s3://** asset hrefs (**REMOTE\_HREF\_SCHEMES**), so a remote catalog cannot point the tool at local files. Local STAC GeoParquet catalogs may use any href.
- **main()** always exports with a bbox (all **NZ\_BBOXES** by default). Before each export it calls **GeoParquetLayer.check\_geographic\_source()**; a **ProjectedLayerError** skips that layer with a message on stderr and in the log, the run continues, and the skipped layers are listed at the end. Unlike **run\_extract\_geoparquet.py** there is no unfiltered mode, so the message points to that tool for these layers.
- Each selected row must have an **id**, an **href**, and a **title** that is a safe filename (**OUTPUT\_NAME\_PATTERN**). Titles must be unique (case-insensitive), because each becomes **\<title\>.parquet**. Rows come back as frozen **StacLayer** dataclasses.
- **main()** builds each **GeoParquetLayer** with an empty **url\_data\_path**, so outputs go straight into the export folder, plus a lowercase subfolder for **--bbox-name** as in **run\_extract\_geoparquet.py**. With no **--bbox-name** or **--extent** it calls **export\_new\_zealand()**.
- **--geoparquet-version** (default **1.1**) and **--antimeridian-bbox** are passed to each **GeoParquetLayer**, as in **run\_extract\_geoparquet.py**.
- Every export is bbox-filtered (all NZ regions by default), so a projected layer raises **ProjectedLayerError**. Unlike **run\_extract\_geoparquet.py**, this runner does not catch it: the run stops at that layer.
- Existing outputs raise **FileExistsError** unless **--overwrite** is given. The SQL for each export is logged to **extract\_stac\_geoparquet.log**.

---

## STAC GeoParquet pipeline

```
run_create_stac.py (CLI, timing wrapper)
   └─► create_parquet_stac.main() → create_stac_geoparquet()
          load root document ─► discover Collections ─► build rows ─► write Parquet
```

### **create\_stac\_geoparquet()** (**create\_parquet\_stac.py**)

The public function. Steps:

1. **Load the source** (**\_load\_document**): reads a local file, or an HTTP(S) URL through DuckDB **read\_text** with **httpfs**. The document must be a **Collection** or a **Catalog**.
2. **Discover Collections**:
   - A Collection source is used directly.
   - For a Catalog source, **\_collections\_from\_catalog()** follows **rel=child** links. By default it reads the direct children, plus Collections one level down inside child layer Catalogs. With **recursive\_catalogs=True**, **\_collect\_catalog\_recursively()** walks the whole tree: it processes each Catalog's own Collections before its child Catalogs, and keeps a **visited** set so it never reads the same Catalog twice.
   - **href\_match** and **href\_exclude** filter the starting Catalog's child hrefs (case-insensitive). A child must contain every match term and none of the exclude terms.
   - A document that cannot be read (**duckdb.IOException**, which includes **HTTPException**) is logged and skipped, so one bad link does not stop the run. Network errors and HTTP 408, 429 and 5xx responses are retried first, after **RETRY\_DELAYS** (1 s, then 3 s).
3. **Build rows** (**\_rows\_for\_depth**):
   - **catalog\_depth="collection"**: **\_collection\_row()** creates one Feature per Collection. Its geometry is built from the first spatial-extent bbox by **\_bbox\_geometry()**: a Polygon, or a MultiPolygon split at 180° when west > east (an antimeridian-crossing bbox). The datetime comes from **updated**, then **created**, then the start of the temporal interval. Namespaced attributes (keys containing **:**, e.g. **linz:geospatial\_category**) become top-level columns.
   - **catalog\_depth="item"**: follows each Collection's **rel=item** links, and **\_item\_row()** creates one row per Item with its properties as top-level columns. With **inherit\_collection\_fields=True**, each row also gets the Collection's namespaced fields plus **gsd**, **created** and **updated**; the Item's own properties take precedence.
   - Rows whose bbox is not CRS84 (outside ±180/±90) or has south > north are logged with the specific reason (**\_crs84\_bbox\_problem()**) and skipped; a total is printed at the end. For a bbox that is not CRS84, **\_collection\_row()** first transforms its four corners from **source\_proj\_code** (for example **EPSG:2193**) or, when that is not given, from a single **proj:code** declared by the Collection's assets (**\_collection\_proj\_code()**).
   - Relative asset and link **href** values are converted to absolute URLs (**\_make\_asset\_hrefs\_absolute**, **\_make\_link\_hrefs\_absolute**).
   - If a property has the same name as a reserved top-level field, the function raises an error rather than silently overwriting the value.
4. **Write Parquet**:
   - Rows go to a temporary newline-delimited JSON file. DuckDB loads it with **read\_json\_auto(union\_by\_name = true)**, so rows can have different property sets, and converts the geometry with **ST\_GeomFromGeoJSON**.
   - **COPY ... (FORMAT PARQUET, COMPRESSION ZSTD, KV\_METADATA {...})** writes two Parquet metadata keys:
     - **geo**: written by DuckDB itself when it writes the geometry column (the code does not add it).
     - **stac-geoparquet**: the version (**1.1.0**) and the source Collections JSON. **\_collection\_metadata()** drops each Collection's **rel=item** links, because Items are already rows.
   - If there are no rows, it still writes a valid empty file with the expected schema (**\_asset\_struct\_type** builds the asset struct type for it).
   - The output is first written to a hidden **.tmp** file and then renamed into place (**replace**), so a failed run never leaves a half-written output. Temporary files are removed in a **finally** block.

Other behaviour:

- **Overwrite safety**: if the output already exists, the function raises **FileExistsError** unless **overwrite=True**. With **overwrite=True** the existing file is only replaced once the new one is complete. If it is locked by another program (common on Windows), it raises a **PermissionError** with a clear message and the previous file is kept.
- **Duplicate Item ids**: **\_log\_duplicate\_item\_ids()** logs how many Item ids are shared across Collections (normal; rows are identified by **(collection, id)**) and warns about duplicate **(collection, id)** pairs.
- **Per-run log**: a **.log** file with the same name as the output is written for every run.
- **Concurrency**: all JSON loading goes through **\_DocumentLoader**. With **workers \> 1** it uses a **ThreadPoolExecutor**, and each worker thread keeps one DuckDB connection (with **httpfs** loaded) for the whole run. **loader.map()** loads sibling child Catalogs, layer Catalogs, Collections and Items in parallel and returns results in the original link order, so the output is the same for any worker count. Failed loads come back as **duckdb.IOException** values for the caller to skip; any other error cancels the pending work. **close()** shuts down the pool and its connections.

### **run\_create\_stac.py**

A thin wrapper around **create\_parquet\_stac.main()**. It sets up logging and prints the start, end and elapsed time, even when the run fails.

---

## Utilities (**../utils/**)

Standalone scripts that only need **duckdb** and **pyproj**; they do not import **src/**. Run them with **uv run python -m utils.\<name\>** from the project folder.

| File | Role |
|---|---|
| **check\_geoparquet\_files.py** | Checks **geo** metadata against the data: version and encoding, CRS against the coordinates and its area of use, the bbox (including antimeridian bboxes), **geometry\_types**, the **bbox** covering column, null/empty geometries, and row group size and clustering. **--deep** adds validity and ring orientation. Exit status 1 on any **MISMATCH** or **ERROR**. |
| **print\_geoparquet\_crs.py** | Prints each file's name and the primary column's CRS (an absent **crs** is reported as **OGC:CRS84 (default)**). |
| **get\_unique\_top\_catalog\_names.py** | Writes the unique first path component of a STAC Catalog's **child** hrefs to CSV. |

---

## Design conventions

- **DuckDB for all I/O**: remote reads (HTTP/S3), spatial SQL, Parquet writing and the catalog database all go through DuckDB. Most methods open their own short-lived connection, close it in a **finally** block, and run **INSTALL**/**LOAD spatial** (plus **httpfs** when needed). The STAC loader is the exception: it keeps one connection per worker thread for the run.
- **Atomic outputs**: Parquet outputs are written to a temporary file and moved into place with **Path.replace**, so a failed run never leaves a partial file or removes the previous one.
- **Bbox order** is always **(west, south, east, north)** in WGS84 / CRS84, and every entry point checks it. Only STAC input may have west > east (antimeridian crossing); extraction bboxes may not.
- **SQL safety**: values are bound as parameters where possible. Where SQL has to be built as text, string literals are escaped (**'** → **''**), identifiers are quoted (**"** → **""**), and user-supplied field names are checked with a regex. The one deliberate exception is **run\_extract\_stac\_geoparquet.py --where**, a user-supplied SQL expression, which runs in a sandboxed connection instead (see above).
- **Validation**: inputs are checked early and errors name the file or value at fault.
- **Tests** are in **../tests/** and mirror the module names.
