"""Download STAC TIFF assets with verification and atomic local replacement."""

from __future__ import annotations

import hashlib
import http.client
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import obstore as obs
from obstore.exceptions import GenericError
from obstore.store import S3Store

from src.stac_tiff_catalog import StacTiffAsset, parse_multihash


CHUNK_SIZE = 8 * 1024 * 1024
DEFAULT_S3_REGION = "ap-southeast-2"
# Delays before the second and third attempts at a download.
RETRY_DELAYS = (1.0, 3.0)
RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
# Little- and big-endian classic TIFF, then little- and big-endian BigTIFF.
TIFF_SIGNATURES = frozenset({b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"})
logger = logging.getLogger(__name__)


class DownloadVerificationError(ValueError):
	"""A downloaded or existing file is not the expected TIFF."""


class _HttpsOnlyRedirectHandler(HTTPRedirectHandler):
	"""Follow redirects only to other HTTPS URLs."""

	def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
		if urlsplit(newurl).scheme.lower() != "https":
			raise HTTPError(
				newurl,
				code,
				f"Refusing redirect from HTTPS to a non-HTTPS URL: {newurl}",
				headers,
				fp,
			)
		return super().redirect_request(req, fp, code, msg, headers, newurl)


_HTTPS_OPENER = build_opener(_HttpsOnlyRedirectHandler)


def _local_source(href: str) -> Path:
	"""Convert a local path or file URI to a Path."""
	parsed = urlsplit(href)
	if parsed.scheme.lower() == "file":
		if parsed.netloc not in {"", "localhost"}:
			raise ValueError(f"Remote file URI is not supported: {href!r}")
		path = unquote(parsed.path)
		if len(path) >= 3 and path[0] == "/" and path[2] == ":":
			path = path[1:]
		return Path(path)
	return Path(href)


def _copy_local(href: str, target: Path) -> int:
	"""Copy a local asset into an open temporary destination."""
	source = _local_source(href)
	if not source.is_file():
		raise FileNotFoundError(f"TIFF asset not found: {source}")
	with source.open("rb") as source_file, target.open("wb") as target_file:
		shutil.copyfileobj(source_file, target_file, length=CHUNK_SIZE)
	return target.stat().st_size


def _download_https(href: str, target: Path) -> int:
	"""Stream an HTTPS asset into an open temporary destination."""
	request = Request(href, headers={"User-Agent": "cloud-to-tiff/0.1"})
	bytes_written = 0
	with _HTTPS_OPENER.open(request, timeout=60) as response, target.open(
		"wb"
	) as target_file:
		expected_length = response.headers.get("Content-Length")
		while chunk := response.read(CHUNK_SIZE):
			target_file.write(chunk)
			bytes_written += len(chunk)
	if expected_length is not None and bytes_written != int(expected_length):
		raise http.client.IncompleteRead(b"", int(expected_length) - bytes_written)
	return bytes_written


def _download_s3(href: str, target: Path, region: str) -> int:
	"""Stream a public S3 object into an open temporary destination."""
	parsed = urlsplit(href)
	bucket = parsed.netloc
	key = unquote(parsed.path.lstrip("/"))
	if not bucket or not key:
		raise ValueError(f"Invalid S3 asset href: {href!r}")
	store = S3Store(bucket=bucket, region=region, skip_signature=True)
	result = obs.get(store, key)
	bytes_written = 0
	with target.open("wb") as target_file:
		for chunk in result.stream(min_chunk_size=CHUNK_SIZE):
			target_file.write(chunk)
			bytes_written += len(chunk)
	return bytes_written


def verify_tiff(path: str | Path, asset: StacTiffAsset) -> None:
	"""Check the TIFF header and, when the catalog has one, the checksum."""
	file_path = Path(path)
	with file_path.open("rb") as tiff_file:
		header = tiff_file.read(4)
		if header not in TIFF_SIGNATURES:
			raise DownloadVerificationError(
				f"{asset.href} is not a TIFF (file starts with {header!r})"
			)
		if asset.checksum is None:
			return
		algorithm, expected = parse_multihash(asset.checksum)
		digest = hashlib.new(algorithm, header)
		while chunk := tiff_file.read(CHUNK_SIZE):
			digest.update(chunk)
	if digest.digest() != expected:
		raise DownloadVerificationError(
			f"{asset.href} does not match its catalog {algorithm} checksum"
		)


def _is_retryable(error: BaseException) -> bool:
	"""Return whether a failed attempt may succeed if tried again."""
	if isinstance(error, HTTPError):
		return error.code in RETRYABLE_HTTP_STATUSES
	return isinstance(
		error,
		(
			URLError,
			http.client.HTTPException,
			ConnectionError,
			TimeoutError,
			GenericError,
			# A truncated or corrupted transfer fails verification.
			DownloadVerificationError,
		),
	)


def _fetch(asset: StacTiffAsset, target: Path, s3_region: str) -> int:
	"""Fetch one asset into ``target`` using the transport for its scheme."""
	scheme = urlsplit(asset.href).scheme.lower()
	if scheme == "s3":
		return _download_s3(asset.href, target, s3_region)
	if scheme == "https":
		return _download_https(asset.href, target)
	return _copy_local(asset.href, target)


def download_tiff(
	asset: StacTiffAsset,
	destination: str | Path,
	*,
	overwrite: bool = False,
	s3_region: str = DEFAULT_S3_REGION,
) -> int:
	"""Download, verify and atomically move one TIFF to its destination.

	Network errors, HTTP 408, 429 and 5xx responses and failed verification
	are retried after each delay in ``RETRY_DELAYS``. The destination is only
	replaced by a complete, verified file.
	"""
	output_path = Path(destination)
	if output_path.exists() and not overwrite:
		raise FileExistsError(
			f"Output already exists: {output_path}. Use --overwrite to replace it."
		)
	output_path.parent.mkdir(parents=True, exist_ok=True)
	file_descriptor, temporary_name = tempfile.mkstemp(
		prefix=f".{output_path.name}.",
		suffix=".part",
		dir=output_path.parent,
	)
	os.close(file_descriptor)
	temporary_path = Path(temporary_name)
	try:
		for attempt, delay in enumerate((*RETRY_DELAYS, None), start=1):
			try:
				bytes_written = _fetch(asset, temporary_path, s3_region)
				verify_tiff(temporary_path, asset)
				break
			except Exception as error:
				if delay is None or not _is_retryable(error):
					raise
				logger.warning(
					"Attempt %d for %s failed (%s); retrying in %.0f s",
					attempt,
					asset.href,
					error,
					delay,
				)
				time.sleep(delay)
		temporary_path.replace(output_path)
		return bytes_written
	except PermissionError as error:
		if output_path.exists():
			raise PermissionError(
				f"Cannot replace {output_path} because it is in use. Close the "
				"application using the file and rerun."
			) from error
		raise
	finally:
		temporary_path.unlink(missing_ok=True)
