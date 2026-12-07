import hashlib
import http.client
from pathlib import Path
from urllib.error import HTTPError

import pytest

import src.tiff_downloader as downloader
from src.stac_tiff_catalog import StacTiffAsset

TIFF = b"II*\x00 tiff data"


def _sha256_multihash(data: bytes) -> str:
	return "1220" + hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(downloader, "RETRY_DELAYS", (0.0, 0.0))


def test_copies_local_tiff_atomically(tmp_path: Path) -> None:
	source = tmp_path / "source.tiff"
	source.write_bytes(TIFF)
	output = tmp_path / "output" / "copy.tiff"
	asset = StacTiffAsset("item-1", "collection", str(source))

	bytes_written = downloader.download_tiff(asset, output)

	assert bytes_written == len(TIFF)
	assert output.read_bytes() == TIFF
	assert not list(output.parent.glob("*.part"))


def test_refuses_to_replace_output_without_overwrite(tmp_path: Path) -> None:
	source = tmp_path / "source.tiff"
	source.write_bytes(b"new")
	output = tmp_path / "copy.tiff"
	output.write_bytes(b"existing")
	asset = StacTiffAsset("item-1", "collection", str(source))

	with pytest.raises(FileExistsError, match="--overwrite"):
		downloader.download_tiff(asset, output)

	assert output.read_bytes() == b"existing"


def test_replaces_output_with_overwrite(tmp_path: Path) -> None:
	source = tmp_path / "source.tiff"
	source.write_bytes(TIFF)
	output = tmp_path / "copy.tiff"
	output.write_bytes(b"existing")
	asset = StacTiffAsset("item-1", "collection", source.as_uri())

	downloader.download_tiff(asset, output, overwrite=True)

	assert output.read_bytes() == TIFF


def test_failed_download_removes_temporary_file(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "output" / "copy.tiff"
	asset = StacTiffAsset(
		"item-1",
		"collection",
		"https://example.test/image.tiff",
	)

	def fail_download(href: str, target: Path) -> int:
		target.write_bytes(b"partial")
		raise OSError("network failed")

	monkeypatch.setattr(downloader, "_download_https", fail_download)

	with pytest.raises(OSError, match="network failed"):
		downloader.download_tiff(asset, output)

	assert not output.exists()
	assert not list(output.parent.glob("*.part"))


def test_routes_s3_download_with_region(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "copy.tiff"
	asset = StacTiffAsset(
		"item-1",
		"collection",
		"s3://nz-imagery/path/image.tiff",
	)
	calls: list[tuple[str, str]] = []

	def fake_download(href: str, target: Path, region: str) -> int:
		calls.append((href, region))
		target.write_bytes(TIFF)
		return len(TIFF)

	monkeypatch.setattr(downloader, "_download_s3", fake_download)

	assert downloader.download_tiff(
		asset,
		output,
		s3_region="ap-southeast-2",
	) == len(TIFF)
	assert calls == [(asset.href, "ap-southeast-2")]
	assert output.read_bytes() == TIFF


def _https_asset(checksum: str | None = None) -> StacTiffAsset:
	return StacTiffAsset(
		"item-1", "collection", "https://example.test/image.tiff", checksum
	)


def _serve(monkeypatch: pytest.MonkeyPatch, responses: list[object]) -> list[str]:
	"""Replace the HTTPS transfer: each item is bytes to write or an error."""
	calls: list[str] = []

	def fake_download(href: str, target: Path) -> int:
		calls.append(href)
		response = responses.pop(0)
		if isinstance(response, BaseException):
			raise response
		target.write_bytes(response)
		return len(response)

	monkeypatch.setattr(downloader, "_download_https", fake_download)
	return calls


@pytest.mark.parametrize(
	"header", [b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"]
)
def test_accepts_classic_and_bigtiff_headers(tmp_path: Path, header: bytes) -> None:
	path = tmp_path / "image.tiff"
	path.write_bytes(header + b"data")

	downloader.verify_tiff(path, _https_asset())


def test_non_tiff_download_is_rejected_and_not_kept(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "image.tiff"
	calls = _serve(monkeypatch, [b"<html>error</html>"] * 3)

	with pytest.raises(downloader.DownloadVerificationError, match="is not a TIFF"):
		downloader.download_tiff(_https_asset(), output)

	assert len(calls) == 3
	assert not output.exists()
	assert not list(tmp_path.glob("*.part"))


def test_matching_checksum_is_accepted(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "image.tiff"
	_serve(monkeypatch, [TIFF])

	downloader.download_tiff(_https_asset(_sha256_multihash(TIFF)), output)

	assert output.read_bytes() == TIFF


def test_checksum_mismatch_is_retried_then_succeeds(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "image.tiff"
	calls = _serve(monkeypatch, [TIFF[:-3], TIFF])

	downloader.download_tiff(_https_asset(_sha256_multihash(TIFF)), output)

	assert len(calls) == 2
	assert output.read_bytes() == TIFF


def test_checksum_mismatch_keeps_previous_output(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "image.tiff"
	output.write_bytes(b"previous")
	_serve(monkeypatch, [TIFF + b"x"] * 3)

	with pytest.raises(downloader.DownloadVerificationError, match="checksum"):
		downloader.download_tiff(
			_https_asset(_sha256_multihash(TIFF)), output, overwrite=True
		)

	assert output.read_bytes() == b"previous"


def test_transient_http_error_is_retried(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	output = tmp_path / "image.tiff"
	busy = HTTPError("https://example.test/image.tiff", 503, "busy", {}, None)  # type: ignore[arg-type]
	calls = _serve(monkeypatch, [busy, ConnectionResetError("reset"), TIFF])

	downloader.download_tiff(_https_asset(), output)

	assert len(calls) == 3
	assert output.read_bytes() == TIFF


def test_not_found_is_not_retried(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	missing = HTTPError("https://example.test/image.tiff", 404, "missing", {}, None)  # type: ignore[arg-type]
	calls = _serve(monkeypatch, [missing, TIFF])

	with pytest.raises(HTTPError):
		downloader.download_tiff(_https_asset(), tmp_path / "image.tiff")

	assert len(calls) == 1


def test_https_download_detects_truncated_response(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	class Response:
		headers = {"Content-Length": "100"}

		def __init__(self) -> None:
			self.chunks = [TIFF]

		def read(self, size: int) -> bytes:
			return self.chunks.pop() if self.chunks else b""

		def __enter__(self) -> "Response":
			return self

		def __exit__(self, *args: object) -> None:
			return None

	class Opener:
		def open(self, request: object, timeout: float) -> Response:
			return Response()

	monkeypatch.setattr(downloader, "_HTTPS_OPENER", Opener())

	with pytest.raises(http.client.IncompleteRead):
		downloader._download_https("https://example.test/image.tiff", tmp_path / "x")


def test_https_redirect_to_http_is_refused() -> None:
	handler = downloader._HttpsOnlyRedirectHandler()

	with pytest.raises(HTTPError, match="non-HTTPS"):
		handler.redirect_request(
			None, None, 302, "Found", {}, "http://example.test/image.tiff"
		)
