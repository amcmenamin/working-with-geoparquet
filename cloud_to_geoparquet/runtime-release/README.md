# Release

To get the executables created by PyInstaller, download the zip from the
latest release and extract it.

Note: these are standalone executables with all their support libraries. No
Python installation is needed.

# GeoParquet Tools Runtime

This folder contains the packaged Windows executables copied from
`dist/geoparquet-extract`. See [PYINSTALLER.md](../PYINSTALLER.md) for how they
are built.

## Files

Keep the executables, the `config` folder and the other files together. The
executables share the libraries in this folder:

```text
geoparquet-extract/
  geoparquet-extract.exe
  stac-geoparquet-extract.exe
  create-parquet-stac.exe
  config/
    nztopo_layers.yml
    nz_names_bboxes.yml
    url_data_paths.yml
  ... shared libraries
```

| Executable | Use it to |
| --- | --- |
| `geoparquet-extract.exe` | Extract remote GeoParquet layers for an area, or catalog them in DuckDB |
| `stac-geoparquet-extract.exe` | Extract the layers listed in a STAC GeoParquet catalog |
| `create-parquet-stac.exe` | Create a STAC GeoParquet catalog from a STAC Catalog or Collection |

The YAML files in `config` can be edited without rebuilding. They hold the
layer list, the named bboxes such as `CHATHAM_ISLANDS`, and the source URLs
such as `nztopo` and `overture`.

Open PowerShell in this folder and view each tool's options:

```powershell
.\geoparquet-extract.exe --help
.\stac-geoparquet-extract.exe --help
.\create-parquet-stac.exe --help
```

Each tool takes the same options as its Python version, described in the
project guides.

## Executables and uv commands

Each executable has a uv command of the same name, so a command written for
one works in the other. Only the start of the line changes:

| Executable | uv command (from a checkout) | Python module |
| --- | --- | --- |
| `.\geoparquet-extract.exe` | `uv run geoparquet-extract` | `src.run_extract_geoparquet` |
| `.\stac-geoparquet-extract.exe` | `uv run stac-geoparquet-extract` | `src.run_extract_stac_geoparquet` |
| `.\create-parquet-stac.exe` | `uv run create-parquet-stac` | `src.run_create_stac` |

For example, these two run the same export:

```powershell
.\geoparquet-extract.exe --layer-names airport --bbox-name CHATHAM_ISLANDS
uv run geoparquet-extract --layer-names airport --bbox-name CHATHAM_ISLANDS
```

- The options, defaults and output folders are the same.
- The executables read `config` beside them, so you can edit it without
  rebuilding. The uv commands read `src/config` in the checkout.
- The older form, `uv run python -m src.run_extract_geoparquet`, still works
  and is what most of the project guides show. Replace it with the uv command
  in the table.

## geoparquet-extract.exe

Export the airport layer for the Chatham Islands from the NZ topographic
source:

```powershell
.\geoparquet-extract.exe `
  --layer-names airport `
  --url-data-path nztopo `
  --bbox-name CHATHAM_ISLANDS
```

Export all layers configured with the `landcover` theme:

```powershell
.\geoparquet-extract.exe `
  --layer-config config\nztopo_layers.yml `
  --theme landcover `
  --url-data-path nztopo `
  --bbox-name HAMILTON_URBAN_AREA
```

Run an Overture buildings export for the Hamilton urban area:

```powershell
.\geoparquet-extract.exe `
  --layer-names building `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --bbox-name HAMILTON_URBAN_AREA
```

Use `--export-folder` to choose another output location:

```powershell
.\geoparquet-extract.exe `
  --layer-names airport `
  --bbox-name CHATHAM_ISLANDS `
  --export-folder C:\temp\geoparquet-exports
```

Run one export per geometry in a GeoPackage layer:

```powershell
.\geoparquet-extract.exe `
  --layer-names airport `
  --extent-geopackage C:\Temp\exports\study_areas\study_areas.gpkg `
  --extent-layer study_area `
  --export-folder C:\temp\geoparquet-exports
```

These outputs are numbered by feature, such as `airport_1.parquet` and
`airport_2.parquet`.

Filter rows with `--query field=value`. Repeat it for more conditions:

```powershell
.\geoparquet-extract.exe `
  --layer-names marine `
  --query "service='slipway'"
```

### DuckDB catalogs

Export GeoParquet and create a `catalog.duckdb` of views beside the files:

```powershell
.\geoparquet-extract.exe `
  --layer-names airport,building_point `
  --bbox-name CHATHAM_ISLANDS `
  --create-catalog
```

Create a catalog of views that read the remote source directly, with no
downloads:

```powershell
.\geoparquet-extract.exe `
  --catalog-only `
  --export-folder C:\data\geoparquet-catalog
```

Create a catalog over GeoParquet files already in a folder:

```powershell
.\geoparquet-extract.exe `
  --catalog-folder C:\Data\toposource\nz_latest `
  --catalog-name nz_topographic_data.duckdb `
  --overwrite
```

Write the rows into tables in a DuckDB database instead of GeoParquet files:

```powershell
.\geoparquet-extract.exe `
  --layer-names airport `
  --bbox-name CHATHAM_ISLANDS `
  --export-format duckdb `
  --database-path C:\Temp\exports\nztopo.duckdb
```

### Output location

By default, output is written below an `exports` folder in the current
working directory. The bbox name and the URL configuration name are included
in the output path, for example:

```text
exports/chatham_islands/nztopo/airport.parquet
```

## create-parquet-stac.exe

Create a STAC GeoParquet catalog with one row per NZ topographic layer:

```powershell
.\create-parquet-stac.exe `
  https://d1jzh93b1t1cv.cloudfront.net/data/catalog.json `
  C:\Data\toposource\nz_latest\nz_topographic_data.parquet `
  --catalog-depth collection `
  --workers 8 `
  --overwrite
```

Create one with a row per Item for NZ 10 m imagery:

```powershell
.\create-parquet-stac.exe `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  C:\Data\imagery\stac\imagery_new_zealand_10m.parquet `
  --href-match new-zealand `
  --href-match 10m `
  --href-exclude rgbnir `
  --catalog-depth item `
  --workers 6 `
  --overwrite
```

The first argument is the STAC Catalog or Collection URL and the second is
the output `.parquet` file. The tool prints the start time, end time and
elapsed time.

## stac-geoparquet-extract.exe

Export features inside a bbox from layers selected in a STAC GeoParquet
catalog, such as the NZ topographic catalog created above:

```powershell
.\stac-geoparquet-extract.exe `
  C:\Data\toposource\nz_latest\nz_topographic_data.parquet `
  --export-folder C:\Data\toposource\exports `
  --where "title IN ('road_line', 'railway_line', 'bridge_line', 'airport')" `
  --bbox-name GREATER_WELLINGTON_REGION `
  --overwrite
```

- `--where` selects catalog rows. The default is `contains(id, 'latest')`.
- Each row's asset must be a GeoParquet file. A catalog of GeoTIFFs, such as
  the imagery catalog above, cannot be used.
- Layers in projected coordinates are skipped with a message, because a
  longitude/latitude bbox cannot filter them. Export those with
  `geoparquet-extract.exe` without a bbox.
- Without `--bbox-name` or `--extent`, the NZ mainland bbox is used.

## Requirements

The executables need network access to the selected sources and to DuckDB's
spatial extension repository on their first spatial query or export.

Distribute the complete runtime folder, including all three executables,
`config`, and every other file copied from `dist/geoparquet-extract`.
