# PyInstaller Builds

This project supports both a normal Python run and a PyInstaller onedir
build. Run the commands below from the project root, the directory containing
`pyproject.toml`.

## Tools In The Build

The spec file `geoparquet-extract.spec` builds one executable per command-line
tool. All three go into the same folder and share its libraries and `config`
folder, so adding a tool adds only a few MB.

| Executable | uv command | Python entry point | Purpose |
| --- | --- | --- | --- |
| `geoparquet-extract.exe` | `uv run geoparquet-extract` | `src.run_extract_geoparquet` | Extract remote GeoParquet layers by bbox, extent or GeoPackage areas; create DuckDB catalogs |
| `stac-geoparquet-extract.exe` | `uv run stac-geoparquet-extract` | `src.run_extract_stac_geoparquet` | Extract the layers listed in a STAC GeoParquet catalog |
| `create-parquet-stac.exe` | `uv run create-parquet-stac` | `src.run_create_stac` | Create a STAC GeoParquet catalog from a STAC Catalog or Collection |

Each executable takes exactly the same options as its Python entry point. The
uv commands, set in `[project.scripts]` in `pyproject.toml`, have the same
names as the executables, so a command line works in both once
`.\geoparquet-extract.exe` is swapped for `uv run geoparquet-extract`.

To add another tool:

1. Add a `(name, script)` pair to `TOOLS` at the top of the spec file.
2. Add the same name to `[project.scripts]` in `pyproject.toml`, pointing at
   the script's `main`, and run `uv sync`.
3. Rebuild, and add the tool to the table above and to
   `runtime-release/README.md`.

## Manual Run

Install the normal project dependencies and run a tool with uv:

```powershell
uv sync
uv run geoparquet-extract `
  --layer-names building `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --bbox-name HAMILTON_URBAN_AREA
```

`uv run python -m src.run_extract_geoparquet` runs the same tool. The source
files can also be run from the `src` directory:

```powershell
Set-Location src
uv run python -m run_extract_geoparquet --help
```

## Build The Executables

Install the PyInstaller dependency group:

```powershell
uv sync --group binary
```

Build from the checked-in spec file:

```powershell
uv run pyinstaller --clean --noconfirm geoparquet-extract.spec
```

The build takes about a minute and creates:

```text
dist/geoparquet-extract/
  geoparquet-extract.exe
  stac-geoparquet-extract.exe
  create-parquet-stac.exe
  config/
    nztopo_layers.yml
    nz_names_bboxes.yml
    url_data_paths.yml
  ... shared libraries (duckdb, pyproj, Python runtime)
```

The executables read this external `config` folder first, so users can edit
the YAML configuration without rebuilding. Keep the folder beside the
executables when distributing the application.

The build log shows `WARNING: Datas for pyproj not found`. It is harmless:
the PROJ database is still copied to `pyproj/proj_dir/share/proj/proj.db`.

If uv warns that `VIRTUAL_ENV` does not match the project environment, another
project's environment is active in the shell. uv ignores it and uses this
project's `.venv`, so the build is not affected.

## Check The Build

Run these from the project root after every build. Each tool should print its
options and exit without an error:

```powershell
$tools = "geoparquet-extract", "stac-geoparquet-extract", "create-parquet-stac"
foreach ($tool in $tools) {
  & ".\dist\geoparquet-extract\$tool.exe" --help | Select-Object -First 1
  "$tool exit code: $LASTEXITCODE"
}
```

Then run one small export with each tool, writing to a scratch folder. These
need network access:

```powershell
$test = "C:\Temp\geoparquet-exe-test"

# geoparquet-extract: Forest Typology STAC items for the NZ mainland
.\dist\geoparquet-extract\geoparquet-extract.exe `
  --layer-names items `
  --url-data-path forest-typology-catalogs-source_coop `
  --bbox-name NZ_MAINLAND `
  --export-folder $test

# create-parquet-stac: NZ 10 m imagery Collections, a few seconds
.\dist\geoparquet-extract\create-parquet-stac.exe `
  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json `
  $test\imagery_new_zealand_10m.parquet `
  --href-match new-zealand `
  --href-match 10m `
  --href-exclude rgbnir `
  --catalog-depth collection `
  --overwrite
```

For **stac-geoparquet-extract.exe**, use a STAC GeoParquet catalog whose
assets are GeoParquet files, such as the NZ topographic catalog from
[README_SAMPLE_WORKFLOWS.md](README_SAMPLE_WORKFLOWS.md) Part 1:

```powershell
.\dist\geoparquet-extract\stac-geoparquet-extract.exe `
  C:\Data\toposource\nz_latest\nz_topographic_data.parquet `
  --where "title IN ('airport')" `
  --bbox-name CHATHAM_ISLANDS `
  --export-folder $test
```

Check that each command printed an output path and that the files exist.

## Run The Executables

Run an executable from the folder where exports should go: by default output
is written below an `exports` folder in the current directory. Use
`--export-folder` to write elsewhere.

```powershell
.\dist\geoparquet-extract\geoparquet-extract.exe `
  --layer-names building `
  --url-data-path overture `
  --release-date 2026-09-23.1 `
  --bbox-name HAMILTON_URBAN_AREA
```

See [runtime-release/README.md](runtime-release/README.md) for examples of
each tool.

The executables need network access. DuckDB downloads and loads its `spatial`
extension the first time it is used, and the remote sources must be reachable.

## Release

1. Build and check the executables as above.
2. Copy the whole `dist/geoparquet-extract` folder, not just the `.exe` files.
3. Add `runtime-release/README.md` to it as `README.md`.
4. Zip the folder and attach it to a GitHub release.

## Clean Build

Remove previous PyInstaller output before a clean rebuild:

```powershell
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
uv run pyinstaller --clean --noconfirm geoparquet-extract.spec
```
