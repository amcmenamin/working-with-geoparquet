# Cloud To TIFF

`cloud_to_tiff` downloads TIFF imagery tiles listed in a STAC GeoParquet
catalog. You choose the tiles by querying the catalog: with a `--where` filter
on its columns (for example one survey), a spatial `--extent`, or both. Tiles
are then copied from S3, HTTPS or local storage into a local folder, and each
file is verified before it is kept.

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)
- An Item-depth STAC GeoParquet catalog (one row per image tile)
- Network access to the imagery and to the DuckDB extension repository
  (`spatial` and `httpfs` are installed on first use)

## Install

Run every command from this folder (the one containing `pyproject.toml`):

```powershell
uv sync --dev
uv run python -m src.run_extract_stac_tiff --help
```

## Create The Catalog

The catalog must have one row per STAC Item. Create it with the STAC tool in
[`../cloud_to_geoparquet`](../cloud_to_geoparquet/USER_GUIDE_CREATE_PARQUET_STAC.md).
`--inherit-collection-fields` copies each survey's fields, such as
`linz:slug`, onto every tile row so you can filter and name folders by survey:

```powershell
cd ..\cloud_to_geoparquet
uv run python -m src.run_create_stac `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  stac_examples\nz_imagery_rgbnir.parquet `
  --href-match rgbnir `
  --catalog-depth item `
  --inherit-collection-fields `
  --workers 8
```

A Collection-depth catalog lists surveys, not tiles, so it cannot be used
here.

## Quick Start

Always start with `--dry-run`: tiles are often 50–150 MB each, and a single
survey can have thousands of them.

### Choose Tiles With `--where`

Select a whole survey by its slug:

```powershell
uv run python -m src.run_extract_stac_tiff `
  ..\cloud_to_geoparquet\stac_examples\nz_imagery_rgbnir.parquet `
  --export-folder C:\data\imagery `
  --folder-field linz:slug `
  --where "\"linz:slug\" = 'auckland_2024_0.075m'" `
  --dry-run
```

```text
Selected 17739 TIFF file(s) in 1 folder(s):
  auckland_2024_0.075m: 17739
Dry run: nothing was downloaded.
```

That is a whole regional survey. Add `--extent`, a narrower `--where` or
`--limit` to download part of it.

### Add A Spatial `--extent`

An extent selects the tiles whose geometry intersects a CRS84 bbox. An area can
be covered by several surveys from different years:

```powershell
uv run python -m src.run_extract_stac_tiff `
  ..\cloud_to_geoparquet\stac_examples\nz_imagery_rgbnir.parquet `
  --export-folder C:\data\imagery `
  --extent 174.70,-41.35,174.90,-41.15 `
  --folder-field linz:slug `
  --dry-run
```

The dry run lists every tile and its destination, then a count per folder:

```text
Selected 702 TIFF file(s) in 7 folder(s):
  hutt-city_2025_0.075m: 87
  porirua_2024_0.1m: 8
  porirua_2025_0.075m: 25
  wellington_2016-2017_0.3m: 15
  wellington_2021_0.3m: 15
  wellington_2025_0.075m: 499
  wellington_2025_0.2m: 53
Dry run: nothing was downloaded.
```

Combine the extent with `--where` to choose one survey, then download:

```powershell
uv run python -m src.run_extract_stac_tiff `
  ..\cloud_to_geoparquet\stac_examples\nz_imagery_rgbnir.parquet `
  --export-folder C:\data\imagery `
  --extent 174.70,-41.35,174.90,-41.15 `
  --folder-field linz:slug `
  --where "\"linz:slug\" = 'hutt-city_2025_0.075m'" `
  --workers 4
```

```text
C:\data\imagery\
├── extract_stac_tiff.log
└── hutt-city_2025_0.075m\
    ├── BQ31_1000_0850.tiff
    ├── BQ31_1000_0950.tiff
    └── ...
```

A run that selects more than 100 files stops and shows the per-folder counts
unless `--yes` is given. Give `--where`, `--extent` or both; a run with
neither is refused, because it would select the whole catalog.

## Options

| Option | Purpose |
| --- | --- |
| `catalog` | Local path or HTTPS URL of the STAC GeoParquet catalog. |
| `--export-folder PATH` | Required. Destination folder, also used for `extract_stac_tiff.log`. |
| `--where SQL` | DuckDB filter on catalog columns, such as `"linz:slug" = 'hutt-city_2025_0.075m'`. Default `TRUE` when `--extent` is given. |
| `--extent W,S,E,N` | CRS84 bbox; only tiles whose geometry intersects it are selected. Optional when `--where` is given. |
| `--href-field FIELD` | Dotted asset href field. Default `assets.visual.href`. |
| `--folder-field FIELD` | Column that names each output folder, such as `linz:slug`. Default: the Collection id. |
| `--limit N` | Download at most the first N matching tiles, in catalog order. |
| `--dry-run` | List the selected tiles and destinations without downloading. |
| `--yes` | Allow a run that selects more than 100 tiles. |
| `--workers N` | Download N files at once. Default 1; 4 to 8 is a good start. |
| `--overwrite` | Replace existing files. Each is replaced only once its new download is verified. |
| `--skip-existing` | Keep existing files that pass verification and download the rest. Use it to resume. |
| `--preserve-key-path` | Mirror the S3 or HTTPS object path below the export folder instead of one folder per survey. |
| `--s3-region REGION` | Region for public S3 assets. Default `ap-southeast-2`. |

`--overwrite` and `--skip-existing` cannot be combined. Use `--limit` rather
than putting `LIMIT` in `--where`.

Quote column names that contain a colon, such as `"linz:slug"`. In
PowerShell, escape the inner double quotes as `\"`, as in the example above.
Run `DESCRIBE SELECT * FROM 'catalog.parquet'` in DuckDB to list the columns.

## Verification, Retries And Resuming

Every file is downloaded to a hidden `.part` file beside its destination and
only moved into place once it passes these checks:

- **TIFF header**: the file must start with a TIFF or BigTIFF signature. This
  catches error pages saved as `.tiff`.
- **Checksum**: when the asset has a `file:checksum` (LINZ imagery does), the
  file's SHA-256 (or SHA-1 or SHA-512) must match it. This catches truncated
  or corrupted transfers.
- **Length**: an HTTPS download must match its `Content-Length`.

Network errors, HTTP 408, 429 and 5xx responses and failed checks are retried
twice, after 1 and 3 seconds. HTTP 403 or 404 is not retried.

If a file still fails, the run carries on with the others. At the end it lists
the failures in the log and exits with an error. To finish the run, repeat the
same command with `--skip-existing`: files already present are checked again
and kept, and only missing or invalid ones are downloaded.

An existing file is never replaced unless `--overwrite` or `--skip-existing`
is given, and without them the run stops before downloading anything.

## Security

The `--where` expression and the catalog itself are treated as untrusted:

- **`--where` is sandboxed.** The catalog (only the rows that overlap the
  extent, when one is given) is copied into a temporary DuckDB table. File and network access are then
  switched off and the settings locked before the expression runs, so it cannot
  read files or URLs. It can only choose row ids; a fixed second query reads
  the rows, so it cannot add made-up rows. Semicolons are rejected.
- **Remote catalogs can only point at remote data.** When the catalog is an
  HTTPS URL, asset hrefs must be `https://` or `s3://`. A local catalog may also
  reference local paths and `file://` URIs.
- **HTTPS stays HTTPS.** Redirects to non-HTTPS URLs are refused.
- **Output paths are checked.** Every folder and file name must be a plain
  name: no `..`, path separators or encoded separators. Two tiles resolving to
  the same destination (ignoring case) stop the run before anything is
  downloaded.

S3 access is unsigned, so only public buckets can be read. Credentialed access
should use the standard AWS credential chain, not command-line secrets; it is
not supported yet.

## How Selection Works

1. Validate the catalog location, extent and field names.
2. Copy the catalog into a temporary table. With `--extent`, only the rows whose
   `bbox` overlaps it are copied; the bbox values are bound parameters, so
   DuckDB can skip Parquet row groups and a remote catalog is not read in full.
   Without `--extent`, every row is copied.
3. Switch off external access and lock the configuration.
4. Run `--where` (plus, with `--extent`, an exact
   `ST_Intersects(geometry, extent)` test), selecting row ids in catalog order,
   with `--limit` applied as the query's `LIMIT`.
5. Read the selected rows with a fixed query.
6. Check every href, checksum and output path before anything is downloaded.

The catalog needs `id` and `collection` columns. `--extent` also needs a `bbox`
struct (`xmin`, `ymin`, `xmax`, `ymax`) and a CRS84 `geometry` column. Catalogs
written by `run_create_stac` have all of these.

## Code Structure

```text
cloud_to_tiff/
├── src/
│   ├── stac_tiff_catalog.py       Catalog checks, sandboxed selection, checksums, output paths
│   ├── tiff_downloader.py         S3, HTTPS and local transfer, verification and retries
│   └── run_extract_stac_tiff.py   Command line, dry run, parallel downloads and summary
└── tests/
    ├── test_stac_tiff_catalog.py
    ├── test_tiff_downloader.py
    └── test_run_extract_stac_tiff.py
```

## Tests

```powershell
uv run python -m pytest -q
```

The tests use local catalogs and fake transfers, so they download no imagery.
DuckDB installs its `spatial` extension the first time they run.

## Limitations

- The extent cannot cross the antimeridian (180°), and tiles whose bbox
  crosses it may be missed. This does not affect New Zealand imagery.
- Relative local hrefs resolve from the current folder, not the catalog's
  folder. Catalogs from `run_create_stac` use absolute hrefs.
- An AOI GeoPackage cannot be used as the extent yet.
