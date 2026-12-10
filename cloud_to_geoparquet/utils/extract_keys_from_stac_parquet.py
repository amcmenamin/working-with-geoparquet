"""Extract specified fields from a STAC GeoParquet file."""

import argparse
import logging
import sys
from pathlib import Path

try:
	import duckdb
except ImportError:
	print("Error: duckdb is required. Install it with: uv pip install duckdb")
	sys.exit(1)

logger = logging.getLogger(__name__)

# Default fields to extract from STAC GeoParquet files
DEFAULT_FIELDS = [
	"collection",
	"id",
	"assets.visual.href",
	"linz:region",
	"linz:slug",
	"gsd",
	"start_datetime",
	"end_datetime",
	"geometry",
]


def parse_fields(fields_str: str) -> list[str]:
	"""Parse comma-separated field names, handling quoted fields with colons."""
	fields = []
	current_field = ""
	in_quotes = False

	for char in fields_str:
		if char == '"':
			in_quotes = not in_quotes
			current_field += char
		elif char == "," and not in_quotes:
			field = current_field.strip()
			if field:
				# Remove surrounding quotes if present
				if field.startswith('"') and field.endswith('"'):
					field = field[1:-1]
				fields.append(field)
			current_field = ""
		else:
			current_field += char

	# Add the last field
	field = current_field.strip()
	if field:
		if field.startswith('"') and field.endswith('"'):
			field = field[1:-1]
		fields.append(field)

	return fields


def quote_identifier(name: str) -> str:
	"""Quote a single SQL identifier, escaping embedded double quotes."""
	return '"' + name.replace('"', '""') + '"'


def quote_field_name(field: str) -> str:
	"""Quote every part of a (possibly dotted) field path for safe use in SQL."""
	return ".".join(quote_identifier(part) for part in field.split("."))


def extract_fields(
	input_parquet: Path,
	output_parquet: Path,
	fields: list[str],
	overwrite: bool = False,
) -> None:
	"""Extract specified fields from a STAC GeoParquet file and write to a new file.

	Args:
		input_parquet: Path to the input STAC GeoParquet file.
		output_parquet: Path to the output GeoParquet file.
		fields: List of field names to extract.
		overwrite: Replace output file if it already exists.

	Raises:
		FileNotFoundError: If input file doesn't exist.
		FileExistsError: If output exists and overwrite is False.
		ValueError: If no fields can be found or selected.
	"""
	input_path = Path(input_parquet).resolve()
	if not input_path.is_file():
		raise FileNotFoundError(f"Input GeoParquet file not found: {input_path}")

	output_path = Path(output_parquet).resolve()
	if output_path.exists() and not overwrite:
		raise FileExistsError(
			f"Output file already exists: {output_path}. "
			"Use --overwrite to replace it."
		)

	# Connect to DuckDB
	connection = duckdb.connect()
	try:
		# Read the input file to get available columns
		result = connection.execute(
			"SELECT * FROM read_parquet(?) LIMIT 0", [str(input_path)]
		)
		available_columns = set(col[0] for col in result.description)

		# Filter fields to only those that exist
		selected_fields = []
		for field in fields:
			if '"' in field or any(not part for part in field.split(".")):
				logger.warning(f"Invalid field name, skipping: {field}")
				continue
			# Handle dotted field paths
			if "." in field:
				# For nested fields like "assets.visual.href", DuckDB uses struct access.
				# Check the full path exists by running a zero-row probe query.
				base_field = field.split(".")[0]
				if base_field not in available_columns:
					logger.warning(f"Field not found: {field}")
					continue
				try:
					connection.execute(
						f"SELECT {quote_field_name(field)} "
						"FROM read_parquet(?) LIMIT 0",
						[str(input_path)],
					)
				except duckdb.Error:
					logger.warning(f"Field not found: {field}")
					continue
				selected_fields.append(field)
			else:
				if field in available_columns:
					selected_fields.append(field)
				else:
					logger.warning(f"Field not found: {field}")

		if not selected_fields:
			raise ValueError(
				f"No selected fields found in input file. "
				f"Available columns: {sorted(available_columns)}"
			)

		# Build the SELECT clause with proper quoting
		quoted_fields = [quote_field_name(field) for field in selected_fields]
		select_clause = ", ".join(quoted_fields)

		# Execute the query and write to output
		logger.info(
			f"Extracting {len(selected_fields)} field(s) from {input_path.name}"
		)
		logger.info(f"Selected fields: {', '.join(selected_fields)}")

		connection.execute(
			f"COPY (SELECT {select_clause} FROM read_parquet(?)) "
			f"TO ? (FORMAT PARQUET, COMPRESSION SNAPPY)",
			[str(input_path), str(output_path)],
		)

		logger.info(f"Wrote {len(selected_fields)} field(s) to {output_path.name}")
		print(f"Extracted {len(selected_fields)} field(s) to {output_path}")

	finally:
		connection.close()


def parse_arguments() -> argparse.Namespace:
	"""Parse command-line arguments."""
	parser = argparse.ArgumentParser(
		description="Extract specified fields from a STAC GeoParquet file."
	)
	parser.add_argument(
		"input",
		type=Path,
		help="Input STAC GeoParquet file.",
	)
	parser.add_argument(
		"output",
		type=Path,
		help="Output GeoParquet file.",
	)
	parser.add_argument(
		"--fields",
		default=",".join(DEFAULT_FIELDS),
		help=(
			"Comma-separated list of fields to extract. "
			"Quote fields with colons or dots, e.g., '\"linz:region\",\"assets.visual.href\". "
			f"Default: {','.join(DEFAULT_FIELDS)}"
		),
	)
	parser.add_argument(
		"--overwrite",
		action="store_true",
		help="Replace output file if it already exists.",
	)
	return parser.parse_args()


def main() -> None:
	"""Run the field extraction CLI."""
	arguments = parse_arguments()
	logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

	try:
		fields = parse_fields(arguments.fields)
		extract_fields(
			arguments.input,
			arguments.output,
			fields,
			overwrite=arguments.overwrite,
		)
	except (FileNotFoundError, FileExistsError, ValueError) as error:
		logger.error(str(error))
		sys.exit(1)


if __name__ == "__main__":
	main()
