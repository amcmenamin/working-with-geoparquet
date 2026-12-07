from pathlib import Path

import duckdb
import pytest

import src.stac_tiff_catalog as catalog

CHECKSUM = "1220" + "ab" * 32


def _write_catalog(path: Path, checksum: str | None = CHECKSUM) -> None:
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"""
			CREATE TABLE catalog AS
			SELECT
				'BQ31_1000_1234' AS id,
				'wellington-2021' AS collection,
				'wellington_2021_0.3m' AS "linz:slug",
				{
					xmin: 174.7, ymin: -41.4, xmax: 174.8, ymax: -41.3
				} AS bbox,
				ST_MakeEnvelope(174.7, -41.4, 174.8, -41.3) AS geometry,
				{
					'visual': {
						'href': 's3://nz-imagery/wellington/BQ31.tiff',
						'file:checksum': ?::VARCHAR
					}
				} AS assets
			UNION ALL
			SELECT
				'BK39_1000_5678',
				'auckland-2023',
				'auckland_2023_0.075m',
				{xmin: 174.0, ymin: -37.0, xmax: 175.0, ymax: -36.0},
				ST_MakeEnvelope(174.0, -37.0, 175.0, -36.0),
				{
					'visual': {
						'href': 'https://example.test/auckland/BK39.tif',
						'file:checksum': NULL
					}
				}
			""",
			[checksum],
		)
		connection.execute("COPY catalog TO ? (FORMAT PARQUET)", [str(path)])


def _write_catalog_without_checksums(path: Path) -> None:
	with duckdb.connect() as connection:
		connection.execute("INSTALL spatial")
		connection.execute("LOAD spatial")
		connection.execute(
			"""
			COPY (
				SELECT
					'BQ31_1000_1234' AS id,
					'wellington-2021' AS collection,
					{xmin: 174.7, ymin: -41.4, xmax: 174.8, ymax: -41.3} AS bbox,
					ST_MakeEnvelope(174.7, -41.4, 174.8, -41.3) AS geometry,
					{'visual': {'href': 's3://nz-imagery/wellington/BQ31.tiff'}}
						AS assets
			) TO ? (FORMAT PARQUET)
			""",
			[str(path)],
		)


def test_loads_spatially_intersecting_tiff_assets(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(174.72, -41.38, 174.75, -41.32),
	)

	assert assets == (
		catalog.StacTiffAsset(
			"BQ31_1000_1234",
			"wellington-2021",
			"s3://nz-imagery/wellington/BQ31.tiff",
			CHECKSUM,
		),
	)


def test_checksum_is_none_when_asset_has_none(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(170.0, -48.0, 178.0, -35.0),
		where="collection = 'auckland-2023'",
	)

	assert assets[0].checksum is None


def test_catalog_without_checksum_field_still_loads(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog_without_checksums(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(174.72, -41.38, 174.75, -41.32),
	)

	assert [(asset.item_id, asset.checksum) for asset in assets] == [
		("BQ31_1000_1234", None)
	]


def test_invalid_checksum_fails_before_download(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path, checksum="99" + "00" * 33)

	with pytest.raises(ValueError, match="'BQ31_1000_1234'.*unsupported hash"):
		catalog.load_stac_tiff_assets(
			str(catalog_path),
			(174.72, -41.38, 174.75, -41.32),
		)


@pytest.mark.parametrize(
	("value", "message"),
	[
		("zz", "not hexadecimal"),
		("12", "too short"),
		("1220abcd", "length does not match"),
		("9920" + "00" * 32, "unsupported hash"),
	],
)
def test_parse_multihash_rejects_bad_values(value: str, message: str) -> None:
	with pytest.raises(ValueError, match=message):
		catalog.parse_multihash(value)


def test_parse_multihash_reads_sha256() -> None:
	assert catalog.parse_multihash(CHECKSUM) == ("sha256", bytes.fromhex("ab" * 32))


def test_folder_field_names_output_folder(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(174.72, -41.38, 174.75, -41.32),
		folder_field="linz:slug",
	)
	manifest = catalog.build_download_manifest(assets, tmp_path / "out")

	assert assets[0].folder == "wellington_2021_0.3m"
	assert manifest[0].destination == (
		tmp_path / "out" / "wellington_2021_0.3m" / "BQ31.tiff"
	)


def test_missing_folder_field_is_reported(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	with pytest.raises(duckdb.BinderException, match="no_such_field"):
		catalog.load_stac_tiff_assets(
			str(catalog_path),
			(174.72, -41.38, 174.75, -41.32),
			folder_field="no_such_field",
		)


def test_only_rows_overlapping_extent_are_loaded(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	# The Auckland row is outside the extent, so it is never copied into the
	# table the WHERE expression can see.
	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(174.72, -41.38, 174.75, -41.32),
		where="(SELECT count(*) FROM stac_catalog) = 1",
	)

	assert [asset.item_id for asset in assets] == ["BQ31_1000_1234"]


def test_where_cannot_read_local_files(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)
	secret = tmp_path / "secret.txt"
	secret.write_text("top-secret", encoding="utf-8")

	with pytest.raises(duckdb.PermissionException):
		catalog.load_stac_tiff_assets(
			str(catalog_path),
			(170.0, -48.0, 178.0, -35.0),
			where=f"(SELECT content FROM read_text('{secret.as_posix()}')) = 'x'",
		)


def test_where_union_cannot_invent_rows(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	# Either the query no longer parses or the invented value is rejected as
	# a row id; no invented row reaches the download list.
	for where in (
		"false) UNION ALL SELECT 'file:///C:/secret.tiff' --",
		"false) UNION ALL (SELECT 'file:///C:/secret.tiff' FROM stac_catalog",
	):
		with pytest.raises((ValueError, duckdb.Error)):
			catalog.load_stac_tiff_assets(
				str(catalog_path),
				(170.0, -48.0, 178.0, -35.0),
				where=where,
			)


def test_applies_where_filter_before_returning_rows(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(170.0, -48.0, 178.0, -35.0),
		where="collection = 'auckland-2023'",
	)

	assert [asset.item_id for asset in assets] == ["BK39_1000_5678"]


def test_limits_matching_assets_in_catalog_order(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(170.0, -48.0, 178.0, -35.0),
		limit=1,
	)

	assert [asset.item_id for asset in assets] == ["BQ31_1000_1234"]


def test_limit_applies_after_where_filter(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(170.0, -48.0, 178.0, -35.0),
		where="collection = 'auckland-2023'",
		limit=1,
	)

	assert [asset.item_id for asset in assets] == ["BK39_1000_5678"]


def test_rejects_non_positive_limit(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	with pytest.raises(ValueError, match="greater than zero"):
		catalog.load_stac_tiff_assets(
			str(catalog_path),
			(170.0, -48.0, 178.0, -35.0),
			limit=0,
		)


def test_rejects_invalid_extent(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	with pytest.raises(ValueError, match="ordered"):
		catalog.load_stac_tiff_assets(
			str(catalog_path),
			(175.0, -41.0, 174.0, -42.0),
		)


def test_remote_catalog_rejects_local_asset_href() -> None:
	with pytest.raises(ValueError, match="may only point"):
		catalog._check_href("C:\\data\\image.tiff", "item-1", remote_catalog=True)


def test_manifest_uses_collection_and_tiff_name(tmp_path: Path) -> None:
	asset = catalog.StacTiffAsset(
		"item-1",
		"wellington-2021",
		"s3://nz-imagery/wellington/path/image.tiff",
	)

	manifest = catalog.build_download_manifest((asset,), tmp_path)

	assert manifest[0].destination == (
		tmp_path / "wellington-2021" / "image.tiff"
	)


def test_manifest_can_preserve_remote_key_path(tmp_path: Path) -> None:
	asset = catalog.StacTiffAsset(
		"item-1",
		"wellington-2021",
		"s3://nz-imagery/wellington/path/image.tiff",
	)

	manifest = catalog.build_download_manifest(
		(asset,),
		tmp_path,
		preserve_key_path=True,
	)

	assert manifest[0].destination == tmp_path / "wellington" / "path" / "image.tiff"


def test_manifest_supports_windows_asset_path(tmp_path: Path) -> None:
	asset = catalog.StacTiffAsset(
		"item-1",
		"collection",
		r"C:\imagery\source\image.tiff",
	)

	manifest = catalog.build_download_manifest((asset,), tmp_path)

	assert manifest[0].destination == tmp_path / "collection" / "image.tiff"


def test_manifest_rejects_duplicate_destinations(tmp_path: Path) -> None:
	assets = (
		catalog.StacTiffAsset("item-1", "collection", "s3://bucket/a/image.tiff"),
		catalog.StacTiffAsset("item-2", "collection", "s3://bucket/b/image.tiff"),
	)

	with pytest.raises(ValueError, match="duplicate output"):
		catalog.build_download_manifest(assets, tmp_path)


def test_existing_output_fails_preflight(tmp_path: Path) -> None:
	output = tmp_path / "collection" / "image.tiff"
	output.parent.mkdir()
	output.write_bytes(b"existing")
	manifest = (
		catalog.TiffDownload(
			catalog.StacTiffAsset("item-1", "collection", "s3://bucket/image.tiff"),
			output,
		),
	)

	with pytest.raises(FileExistsError, match="--overwrite"):
		catalog.ensure_outputs_available(manifest, overwrite=False)


def test_where_alone_selects_rows_anywhere(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		where="\"linz:slug\" = 'auckland_2023_0.075m'",
	)

	assert [asset.item_id for asset in assets] == ["BK39_1000_5678"]


def test_no_extent_sees_whole_catalog(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		None,
		where="(SELECT count(*) FROM stac_catalog) = 2",
		limit=1,
	)

	assert [asset.item_id for asset in assets] == ["BQ31_1000_1234"]


def test_where_and_extent_are_combined(tmp_path: Path) -> None:
	catalog_path = tmp_path / "catalog.parquet"
	_write_catalog(catalog_path)

	assets = catalog.load_stac_tiff_assets(
		str(catalog_path),
		(174.72, -41.38, 174.75, -41.32),
		where="\"linz:slug\" = 'auckland_2023_0.075m'",
	)

	assert assets == ()
