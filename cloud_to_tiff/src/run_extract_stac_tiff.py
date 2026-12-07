"""Download TIFFs selected spatially from a GeoParquet STAC catalog."""

from __future__ import annotations

import argparse
import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from src.stac_tiff_catalog import (
	DEFAULT_HREF_FIELD,
	DEFAULT_WHERE,
	TiffDownload,
	build_download_manifest,
	ensure_outputs_available,
	load_stac_tiff_assets,
)
from src.tiff_downloader import (
	DEFAULT_S3_REGION,
	DownloadVerificationError,
	download_tiff,
	verify_tiff,
)


# Runs selecting more files than this stop unless --yes is given.
CONFIRM_THRESHOLD = 100
logger = logging.getLogger(__name__)


def parse_extent(value: str) -> tuple[float, float, float, float]:
	"""Parse ``west,south,east,north`` bbox coordinates."""
	coordinates = [coordinate.strip() for coordinate in value.split(",")]
	if len(coordinates) != 4:
		raise argparse.ArgumentTypeError(
			"extent must contain west,south,east,north"
		)
	try:
		return tuple(float(coordinate) for coordinate in coordinates)  # type: ignore[return-value]
	except ValueError as error:
		raise argparse.ArgumentTypeError(
			"extent coordinates must be numbers"
		) from error


def parse_positive_integer(value: str) -> int:
	"""Parse a positive integer command-line value."""
	try:
		parsed_value = int(value)
	except ValueError as error:
		raise argparse.ArgumentTypeError("value must be an integer") from error
	if parsed_value < 1:
		raise argparse.ArgumentTypeError("value must be greater than zero")
	return parsed_value


def parse_arguments() -> argparse.Namespace:
	"""Parse STAC TIFF extraction options."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"catalog",
		help="Local path or HTTPS URL of an Item-depth GeoParquet STAC catalog.",
	)
	parser.add_argument(
		"--export-folder",
		type=Path,
		required=True,
		help="Folder for downloaded TIFFs and the extraction log.",
	)
	parser.add_argument(
		"--extent",
		type=parse_extent,
		metavar="WEST,SOUTH,EAST,NORTH",
		help=(
			"CRS84 bbox; only STAC Items whose geometry intersects it are "
			"selected. Optional when --where is given."
		),
	)
	parser.add_argument(
		"--href-field",
		default=DEFAULT_HREF_FIELD,
		metavar="FIELD",
		help="Dotted TIFF asset href field (default: %(default)s).",
	)
	parser.add_argument(
		"--where",
		metavar="SQL",
		help=(
			"DuckDB WHERE expression used to filter catalog rows, such as "
			"\"linz:slug\" = 'auckland_2024_0.075m'. Optional when --extent is "
			f"given (default: {DEFAULT_WHERE})."
		),
	)
	parser.add_argument(
		"--folder-field",
		metavar="FIELD",
		help=(
			"Column whose value names each output folder, such as linz:slug "
			"(default: the Collection id)."
		),
	)
	parser.add_argument(
		"--limit",
		type=parse_positive_integer,
		metavar="N",
		help="Download at most the first N matching TIFFs in catalog order.",
	)
	parser.add_argument(
		"--preserve-key-path",
		action="store_true",
		help="Preserve the S3 or HTTPS object path below the export folder.",
	)
	parser.add_argument(
		"--s3-region",
		default=DEFAULT_S3_REGION,
		metavar="REGION",
		help="AWS region for public S3 assets (default: %(default)s).",
	)
	parser.add_argument(
		"--workers",
		type=parse_positive_integer,
		default=1,
		metavar="N",
		help="Number of files to download at once (default: %(default)s).",
	)
	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="List the selected TIFFs and their destinations without downloading.",
	)
	parser.add_argument(
		"--yes",
		action="store_true",
		help=f"Download even when more than {CONFIRM_THRESHOLD} TIFFs are selected.",
	)
	existing_group = parser.add_mutually_exclusive_group()
	existing_group.add_argument(
		"--overwrite",
		action="store_true",
		help="Replace existing TIFFs. Each is replaced only once its new download is verified.",
	)
	existing_group.add_argument(
		"--skip-existing",
		action="store_true",
		help=(
			"Keep existing TIFFs that pass verification and download the rest; "
			"use this to resume an interrupted run."
		),
	)
	arguments = parser.parse_args()
	if arguments.extent is None and arguments.where is None:
		parser.error(
			"give --where, --extent or both to choose which TIFFs to download"
		)
	if arguments.where is None:
		arguments.where = DEFAULT_WHERE
	return arguments


def _folder_counts(manifest: tuple[TiffDownload, ...], root: Path) -> Counter[str]:
	"""Count selected files per output folder."""
	return Counter(
		str(download.destination.parent.relative_to(root)) for download in manifest
	)


def _print_selection(
	manifest: tuple[TiffDownload, ...],
	root: Path,
	*,
	list_files: bool,
) -> None:
	"""Print the selected files, grouped by output folder."""
	if list_files:
		for download in manifest:
			print(f"{download.asset.href} -> {download.destination}")
	counts = _folder_counts(manifest, root)
	print(f"Selected {len(manifest)} TIFF file(s) in {len(counts)} folder(s):")
	for folder, count in sorted(counts.items()):
		print(f"  {folder}: {count}")


def _download_one(
	download: TiffDownload,
	arguments: argparse.Namespace,
) -> tuple[str, int]:
	"""Download one manifest entry. Return its status and bytes written."""
	if arguments.skip_existing and download.destination.exists():
		try:
			verify_tiff(download.destination, download.asset)
		except DownloadVerificationError as error:
			logger.warning("Replacing %s: %s", download.destination, error)
		else:
			return "skipped", 0
	bytes_written = download_tiff(
		download.asset,
		download.destination,
		overwrite=arguments.overwrite or arguments.skip_existing,
		s3_region=arguments.s3_region,
	)
	return "downloaded", bytes_written


def main() -> None:
	"""Select STAC Items by --where and --extent and download their TIFFs."""
	arguments = parse_arguments()
	assets = load_stac_tiff_assets(
		arguments.catalog,
		arguments.extent,
		href_field=arguments.href_field,
		where=arguments.where,
		limit=arguments.limit,
		folder_field=arguments.folder_field,
	)
	manifest = build_download_manifest(
		assets,
		arguments.export_folder,
		preserve_key_path=arguments.preserve_key_path,
	)

	if not manifest:
		print("No TIFF assets match the requested selection.")
		return
	if arguments.dry_run:
		_print_selection(manifest, arguments.export_folder, list_files=True)
		print("Dry run: nothing was downloaded.")
		return
	if len(manifest) > CONFIRM_THRESHOLD and not arguments.yes:
		_print_selection(manifest, arguments.export_folder, list_files=False)
		raise SystemExit(
			f"{len(manifest)} TIFF files were selected, more than "
			f"{CONFIRM_THRESHOLD}. Review them with --dry-run, narrow the "
			"selection with --where or --limit, or add --yes to download them."
		)
	ensure_outputs_available(
		manifest,
		overwrite=arguments.overwrite,
		skip_existing=arguments.skip_existing,
	)

	arguments.export_folder.mkdir(parents=True, exist_ok=True)
	logging.basicConfig(
		filename=arguments.export_folder / "extract_stac_tiff.log",
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(message)s",
	)
	logger.info("STAC catalog: %s", arguments.catalog)
	logger.info("Catalog WHERE: %s", arguments.where)
	logger.info("Extent: %s", arguments.extent or "none")
	logger.info("Download limit: %s", arguments.limit or "none")
	logger.info("Selected TIFF count: %d", len(manifest))
	_print_selection(manifest, arguments.export_folder, list_files=False)

	total_bytes = 0
	statuses: Counter[str] = Counter()
	failures: list[tuple[TiffDownload, BaseException]] = []
	print_lock = threading.Lock()
	with ThreadPoolExecutor(max_workers=arguments.workers) as executor:
		futures = {
			executor.submit(_download_one, download, arguments): download
			for download in manifest
		}
		try:
			for completed, future in enumerate(as_completed(futures), start=1):
				download = futures[future]
				progress = f"[{completed}/{len(manifest)}]"
				try:
					status, bytes_written = future.result()
				except Exception as error:
					failures.append((download, error))
					statuses["failed"] += 1
					logger.error(
						"Failed %s from %s: %s",
						download.asset.item_id,
						download.asset.href,
						error,
					)
					with print_lock:
						print(f"{progress} Failed {download.asset.item_id}: {error}")
					continue
				statuses[status] += 1
				total_bytes += bytes_written
				if status == "skipped":
					message = f"Kept existing {download.destination}"
				else:
					message = (
						f"Downloaded {download.asset.item_id} to "
						f"{download.destination} ({bytes_written} bytes)"
					)
				logger.info("%s (%s)", message, download.asset.href)
				with print_lock:
					print(f"{progress} {message}")
		except KeyboardInterrupt:
			executor.shutdown(wait=True, cancel_futures=True)
			raise

	summary = (
		f"Downloaded {statuses['downloaded']} TIFF file(s), "
		f"{total_bytes} bytes in total."
	)
	if statuses["skipped"]:
		summary += f" Kept {statuses['skipped']} existing file(s)."
	if failures:
		summary += f" {len(failures)} file(s) failed."
	print(summary)
	logger.info(summary)
	if failures:
		raise SystemExit(
			f"{len(failures)} of {len(manifest)} TIFF file(s) failed; see "
			f"{arguments.export_folder / 'extract_stac_tiff.log'}. Rerun with "
			"--skip-existing to download only the missing files."
		)


if __name__ == "__main__":
	main()
