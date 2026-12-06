# Source Code Guide (`src/`)

This folder holds two command-line tools built on [DuckDB](https://duckdb.org/) and its `spatial` extension:

1. **GeoParquet extractor**: reads remote, cloud-hosted GeoParquet layers (NZ Topo, Overture, OpenStreetMap LayerCake and others) and keeps only the features that fall inside one or more bounding boxes. It writes them to local GeoParquet files or DuckDB tables, and can also record them in a local DuckDB catalog.
2. **STAC GeoParquet creator**: reads a STAC Collection or Catalog (JSON, from a local path or an HTTP(S) URL) and writes it out as one metadata-only [stac-geoparquet](https://github.com/stac-utils/stac-geoparquet) file.

For command-line usage, see `../USER_GUIDE.md` and `../USER_GUIDE_CREATE_PARQUET_STAC.md`. This document explains how the code is put together.

---

## Module map

| File | Role | Main elements |
|---|---|---|
| `configuration.py` | Loads YAML config | `Config` |
| `named_bboxes.py` | Loads named bounding boxes | `NamedBBoxes`, `BBox` |
| `read_aoi.py` | Reads area-of-interest extents from a GeoPackage | `ReadAoi` |
| `extract_geoparquet_layer.py` | Queries and exports one remote GeoParquet layer | `GeoParquetLayer` |
| `geoparquet_catalog.py` | Keeps a DuckDB catalog of views over exports | `GeoParquetCatalog`, `CatalogEntry`, `CatalogExtent` |
| `run_extract_geoparquet.py` | **CLI entry point** for extraction | `parse_arguments()`, `main()` |
| `create_parquet_stac.py` | Converts STAC JSON to stac-geoparquet | `create_stac_geoparquet()`, `main()` |
| `run_create_stac.py` | **CLI entry point** for STAC conversion (adds timing) | `main()` |
| `config/` | YAML configuration files | see below |
| `exports/` | Default output folder (generated data, not code) | |

### Import pattern

Each module tries `from src.<module> import ...` first and falls back to `from <module> import ...` if that fails. This lets the same code run three ways: as a package from the project root (`python -m src.run_extract_geoparquet`), as a script from inside `src/`, and as a PyInstaller-frozen executable.

---

## Configuration (`config/`)

| File | Contents |
|---|---|
| `url_data_paths.yml` | Named data sources. Each has a `url` (base URL, e.g. a CloudFront or S3 address) and a `data_path` template. |
| `nztopo_layers.yml` | Maps each layer name to its theme (e.g. `airport: transport`). The theme can fill a `{theme}` placeholder and is used to select layers with `--theme`. |
| `nz_names_bboxes.yml` | Named WGS84 bounding boxes (`[west, south, east, north]`) for NZ regions, urban areas and offshore islands. |

`data_path` templates support three placeholders: `{layer_name}`, `{date}` and `{theme}`. For example, the Overture source uses `release/{date}/theme={theme}/type={layer_name}/*`. If the resolved path ends in `/`, the code appends `*.parquet`.

### `Config` (`configuration.py`)

- Loads a layer mapping (`{layer_config}_layers.yml` by default) and the URL source mapping. It then exposes the selected source's `url_path` and `data_path`.
- Works out where the config folder is: an explicit argument wins. Otherwise, a frozen (PyInstaller) build looks for a `config/` folder next to the executable, and normal runs use `src/config/`.
- Checks config values when loading and raises a `ValueError` with a clear message if a value has the wrong shape.
- `get_layer_theme(layer_name)` returns the layer's theme, or `None` if it has none.

### `NamedBBoxes` (`named_bboxes.py`)

- Loads `{name}_names_bboxes.yml`, using the same config-folder rules as `Config`.
- Checks that each entry has four numeric coordinates.
- `get_bbox(name)` (or `bboxes[name]`) raises an error that lists the valid names when the name is unknown.

---

## Extraction pipeline

```
run_extract_geoparquet.py (CLI)
   │  parse args → choose layers, source and extents
   ├─► Config / NamedBBoxes / ReadAoi       (inputs)
   ├─► GeoParquetLayer                      (query + export, one per layer × extent)
   └─► GeoParquetCatalog                    (optional: register views + metadata)
```

### `GeoParquetLayer` (`extract_geoparquet_layer.py`)

The core class. Each instance stands for one remote layer.

**Assumptions about the source data:** a GeoParquet 1.1 file with a native `geometry` column and a per-row `bbox` struct (`xmin`, `ymin`, `xmax`, `ymax`).

Key elements:

- **`parquet_url`**: fills the `data_path` template and joins it to `url_path`. Raises an error if the template needs `date` or `theme` and that value was not given.
- **`bbox`**: a property that accepts a named bbox (looked up through `NamedBBoxes`) or an explicit `(west, south, east, north)` tuple, and checks the coordinate order.
- **`NZ_BBOXES`**: the default coverage, which is mainland NZ plus the offshore island groups listed in `NZ_BBOX_NAMES`.
- **Spatial filter (the key performance idea).** For each bbox, the SQL first compares the bbox columns:
  ```sql
  bbox.xmax >= west AND bbox.xmin <= east AND bbox.ymax >= south AND bbox.ymin <= north
  AND ST_Intersects(geometry, ST_MakeEnvelope(west, south, east, north))
  ```
  The cheap `bbox` comparisons come first, so DuckDB can skip row groups using Parquet statistics. The exact `ST_Intersects` test then runs only on the candidates. When there are several bboxes, their conditions are joined with `OR`.
- **Attribute filters (`query`)**: `field = value` pairs joined with `AND`. Field names are checked against a simple-identifier regex (`QUERY_FIELD_PATTERN`) to prevent SQL injection.
- **`query_bboxes()`**: runs the filter and returns the rows to Python. It is used for interactive work and tests.
- **`build_select_query()`**: builds the same SELECT but writes every parameter into the SQL text as an escaped literal. Exports and catalog views need this because they store or wrap the SQL text, so they cannot use bound `?` parameters.
- **`export_bbox()` / `export_new_zealand()` / `export_bboxes()`**: export the filtered rows and return `(output_path, executed_sql)`.
  - `parquet` format: runs `COPY (...) TO '<file>' (FORMAT PARQUET, COMPRESSION ZSTD)` and writes `exports/<url_data_path>/<layer><suffix>.parquet`.
  - `duckdb` format: runs `CREATE TABLE <layer><suffix> AS ...` in the given database. It refuses to overwrite a table that already exists.
- **`split_geometry_types()`**: splits an exported file into one file per `ST_GeometryType`, named `<stem>_<type>.parquet`. Rows with a null geometry go into a `_null` file.

### `ReadAoi` (`read_aoi.py`)

Reads a GeoPackage layer through DuckDB's `ST_Read` and returns **one WGS84 bbox per non-null feature**. It reads the layer's CRS from `ST_Read_Meta` and reprojects to `EPSG:4326` before computing each extent. The CLI exports each feature's extent separately, adding the suffixes `_1`, `_2`, … to the output names.

### `GeoParquetCatalog` (`geoparquet_catalog.py`)

Maintains a `catalog.duckdb` file. In it, each dataset is a **view** over a Parquet file (or over a filtered remote query), plus three metadata tables:

| Table | Purpose |
|---|---|
| `datasets` | One row per view: layer name, source URL, data location, `source_kind` (`local`/`remote`), created/updated timestamps. Updated in place with `ON CONFLICT ... DO UPDATE`. |
| `downloads` | One row per local export: file path, size and row count. |
| `extents` | The named bbox(es) used to produce each view. |

Ways to register a dataset:

- `register()`: a freshly exported local file. Also writes a `downloads` row.
- `register_remote()`: a filtered remote SELECT. Nothing is downloaded, so the view queries the cloud data each time it is read (the CLI's `--catalog-only` mode).
- `register_existing()` / `register_folder()`: existing `*.parquet` files. The extent is read from the GeoParquet `geo` metadata `bbox`. If that is missing, it is calculated with `ST_Extent_Agg`.

All writes for one registration happen in a single transaction, and the metadata tables are created or migrated (`ADD COLUMN IF NOT EXISTS`) as needed.

### `run_extract_geoparquet.py` (CLI)

- `parse_arguments()` defines the options and checks which combinations are allowed. For example, `--catalog-only` cannot be combined with `--split-geometry-types`, and the `duckdb` format requires `--database-path`.
- `main()`:
  1. In `--catalog-folder` mode, catalogs the existing files in the folder and stops.
  2. Selects layers from `--layer-names`, a `--theme` filter, `--layer-config`, or the default (`airport`, `building_point`).
  3. Selects extents from `--bbox-name`, `--extent`, `--extent-geopackage`, or the default NZ coverage.
  4. For each layer and extent: builds a `GeoParquetLayer`, then exports it (or only catalogs it), then optionally catalogs it and splits it by geometry type.
  5. Logs the executed SQL to `extract_geoparquet.log` in the export folder.

---

## STAC GeoParquet pipeline

```
run_create_stac.py (CLI, timing wrapper)
   └─► create_parquet_stac.main() → create_stac_geoparquet()
          load root document ─► discover Collections ─► build rows ─► write Parquet
```

### `create_stac_geoparquet()` (`create_parquet_stac.py`)

The public function. Steps:

1. **Load the source** (`_load_document`): reads a local file, or an HTTP(S) URL through DuckDB `read_text` with `httpfs`. The document must be a `Collection` or a `Catalog`.
2. **Discover Collections**:
   - A Collection source is used directly.
   - For a Catalog source, `_collections_from_catalog()` follows `rel=child` links. By default it reads the direct children, plus Collections one level down inside child layer Catalogs. With `recursive_catalogs=True`, `_collect_catalog_recursively()` walks the whole tree: it processes each Catalog's own Collections before its child Catalogs, and keeps a `visited` set so it never reads the same Catalog twice.
   - `href_match` and `href_exclude` filter the starting Catalog's child hrefs (case-insensitive). A child must contain every match term and none of the exclude terms.
   - A Collection that cannot be reached (`duckdb.HTTPException`) is logged and skipped, so one bad link does not stop the run.
3. **Build rows** (`_rows_for_depth`):
   - `catalog_depth="collection"`: `_collection_row()` creates one Feature per Collection. Its geometry is a polygon built from the first spatial-extent bbox. The datetime comes from `updated`, then `created`, then the start of the temporal interval. Namespaced attributes (keys containing `:`, e.g. `linz:geospatial_category`) become top-level columns.
   - `catalog_depth="item"`: follows each Collection's `rel=item` links, and `_item_row()` creates one row per Item with its properties as top-level columns. With `inherit_collection_fields=True`, each row also gets the Collection's namespaced fields plus `gsd`, `created` and `updated`; the Item's own properties take precedence.
   - Rows whose bbox is not CRS84 (i.e. outside ±180/±90) are logged and skipped.
   - Relative asset and link `href` values are converted to absolute URLs (`_make_asset_hrefs_absolute`, `_make_link_hrefs_absolute`).
   - If a property has the same name as a reserved top-level field, the function raises an error rather than silently overwriting the value.
4. **Write Parquet**:
   - Rows go to a temporary newline-delimited JSON file. DuckDB loads it with `read_json_auto(union_by_name = true)`, so rows can have different property sets, and converts the geometry with `ST_GeomFromGeoJSON`.
   - `COPY ... (FORMAT PARQUET, COMPRESSION ZSTD, KV_METADATA {...})` writes two Parquet metadata keys:
     - `geo`: GeoParquet 1.1 metadata (WKB `geometry` primary column).
     - `stac-geoparquet`: the version (`1.1.0`) and the full source Collections JSON.
   - If there are no rows, it still writes a valid empty file with the expected schema (`_asset_struct_type` builds the asset struct type for it).
   - The output is first written to a hidden `.tmp` file and then renamed into place (`replace`), so a failed run never leaves a half-written output. Temporary files are removed in a `finally` block.

Other behaviour:

- **Overwrite safety**: if the output already exists, the function raises `FileExistsError` unless `overwrite=True`. If the file is locked by another program (common on Windows), it raises a `PermissionError` with a clear message.
- **Per-run log**: a `.log` file with the same name as the output is written for every run.
- **Concurrency**: `workers > 1` loads Collection and Item JSON with a `ThreadPoolExecutor`. Each worker opens its own DuckDB connection (the `*_independently` helpers), and results are merged back in the original link order, so the output is the same for any worker count.

### `run_create_stac.py`

A thin wrapper around `create_parquet_stac.main()`. It sets up logging and prints the start, end and elapsed time, even when the run fails.

---

## Design conventions

- **DuckDB for all I/O**: remote reads (HTTP/S3), spatial SQL, Parquet writing and the catalog database all go through DuckDB. Each method opens its own short-lived connection and runs `INSTALL`/`LOAD spatial` (plus `httpfs` when needed).
- **Bbox order** is always `(west, south, east, north)` in WGS84 / CRS84, and every entry point checks it.
- **SQL safety**: values are bound as parameters where possible. Where SQL has to be built as text, string literals are escaped (`'` → `''`), identifiers are quoted (`"` → `""`), and user-supplied field names are checked with a regex.
- **Validation**: inputs are checked early and errors name the file or value at fault.
- **Tests** are in `../tests/` and mirror the module names.
