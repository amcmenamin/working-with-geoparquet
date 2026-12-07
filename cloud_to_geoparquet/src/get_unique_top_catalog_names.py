"""Write unique top-level names from a STAC Catalog's child hrefs to CSV."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen


def load_catalog(location: str) -> dict[str, Any]:
	"""Load a STAC Catalog from an HTTPS URL or local JSON file."""
	scheme = urlsplit(location).scheme.lower()
	if scheme == "https":
		request = Request(
			location,
			headers={"User-Agent": "cloud-to-geoparquet/0.1"},
		)
		with urlopen(request, timeout=60) as response:
			catalog = json.load(response)
	elif scheme and not (
		len(location) >= 2
		and location[0].isalpha()
		and location[1] == ":"
	):
		raise ValueError("catalog location must be a local path or HTTPS URL")
	else:
		path = Path(location)
		if not path.is_file():
			raise FileNotFoundError(f"STAC Catalog not found: {path}")
		with path.open(encoding="utf-8") as catalog_file:
			catalog = json.load(catalog_file)

	if not isinstance(catalog, dict):
		raise ValueError("STAC Catalog JSON must be an object")
	return catalog


def top_catalog_name(href: str) -> str:
	"""Return the first path component from a child href."""
	path = unquote(urlsplit(href).path)
	parts = tuple(
		part
		for part in PurePosixPath(path.lstrip("/")).parts
		if part not in {"", "."}
	)
	if not parts or parts[0] == "..":
		raise ValueError(f"child href has no valid top-level name: {href!r}")
	return parts[0]


def get_unique_top_catalog_names(catalog: dict[str, Any]) -> tuple[str, ...]:
	"""Return unique first path components from child links in catalog order."""
	links = catalog.get("links")
	if not isinstance(links, list):
		raise ValueError("STAC Catalog links must be an array")

	names: list[str] = []
	seen: set[str] = set()
	for link_number, link in enumerate(links, start=1):
		if not isinstance(link, dict):
			raise ValueError(f"STAC Catalog link {link_number} must be an object")
		if link.get("rel") != "child":
			continue
		href = link.get("href")
		if not isinstance(href, str) or not href:
			raise ValueError(
				f"STAC Catalog child link {link_number} has no valid href"
			)
		name = top_catalog_name(href)
		if name not in seen:
			seen.add(name)
			names.append(name)
	return tuple(names)


def write_names_csv(names: tuple[str, ...], output_path: str | Path) -> Path:
	"""Write names to a UTF-8 CSV file and return its path."""
	path = Path(output_path)
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", newline="", encoding="utf-8") as output_file:
		writer = csv.writer(output_file)
		writer.writerow(("name",))
		writer.writerows((name,) for name in names)
	return path


def parse_arguments() -> argparse.Namespace:
	"""Parse catalog-name extraction options."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"catalog",
		help="Local path or HTTPS URL of a STAC Catalog JSON file.",
	)
	parser.add_argument(
		"output",
		type=Path,
		help="Output CSV path and filename.",
	)
	return parser.parse_args()


def main() -> None:
	"""Load a STAC Catalog and write its unique top-level child names."""
	arguments = parse_arguments()
	catalog = load_catalog(arguments.catalog)
	names = get_unique_top_catalog_names(catalog)
	output_path = write_names_csv(names, arguments.output)
	print(f"Wrote {len(names)} unique top-level catalog name(s) to {output_path}")


if __name__ == "__main__":
	main()