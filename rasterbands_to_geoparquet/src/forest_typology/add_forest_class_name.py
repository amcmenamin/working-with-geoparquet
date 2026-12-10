"""Add configured forest class names to matching GeoPackage layers."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import geopandas as gpd
import yaml


CONFIG_FOLDER = Path(__file__).with_name("config")
DEFAULT_CLASSES_PATH = CONFIG_FOLDER / "forest_band_class.yml"
CLASS_NAME_FIELD = "class_name"


@dataclass(frozen=True)
class LayerClassNameResult:
    """Details of one GeoPackage layer updated with a class name."""

    layer_name: str
    class_name: str
    feature_count: int


@dataclass(frozen=True)
class GeoPackageClassNameResult:
    """Details of an in-place GeoPackage class-name update."""

    source_path: Path
    updated_layers: tuple[LayerClassNameResult, ...]


def load_class_names(classes_path: str | Path) -> dict[str, str]:
    """Load class names keyed by GeoPackage layer name."""
    path = Path(classes_path)
    if not path.is_file():
        raise FileNotFoundError(f"Forest class configuration not found: {path}")

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(
            f"Invalid forest class configuration {path}: {error}"
        ) from error

    if not isinstance(document, Mapping):
        raise ValueError(
            f"Forest class configuration must contain a mapping: {path}"
        )
    layers = document.get("layers")
    if not isinstance(layers, Mapping) or not layers:
        raise ValueError(
            "Forest class configuration must contain a non-empty 'layers' mapping"
        )

    class_names: dict[str, str] = {}
    for layer_name, metadata in layers.items():
        if not isinstance(layer_name, str) or not layer_name:
            raise ValueError("Forest class layer names must be non-empty strings")
        if not isinstance(metadata, Mapping):
            raise ValueError(
                f"Forest class metadata for layer '{layer_name}' must be a mapping"
            )
        class_name = metadata.get(CLASS_NAME_FIELD)
        if not isinstance(class_name, str) or not class_name:
            raise ValueError(
                f"Layer '{layer_name}' must define a non-empty class_name"
            )
        class_names[layer_name] = class_name

    return class_names


@dataclass(frozen=True)
class GeoPackageClassNameAdder:
    """Add configured class names to matching layers and replace the source."""

    source_path: Path
    classes_path: Path = DEFAULT_CLASSES_PATH

    def add(self) -> GeoPackageClassNameResult:
        """Update the source GeoPackage atomically."""
        source = Path(self.source_path)
        if not source.is_file():
            raise FileNotFoundError(f"Input GeoPackage does not exist: {source}")

        class_names = load_class_names(self.classes_path)
        layer_names = gpd.list_layers(source)["name"].tolist()
        if not layer_names:
            raise ValueError(f"GeoPackage contains no layers: {source}")

        matching_layers = set(layer_names).intersection(class_names)
        if not matching_layers:
            configured = ", ".join(class_names)
            raise ValueError(
                f"GeoPackage contains no configured forest class layers. "
                f"Configured layers: {configured}"
            )

        with NamedTemporaryFile(
            prefix=f"{source.stem}_class_names_",
            suffix=".gpkg",
            dir=source.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
        temporary_path.unlink()

        results: list[LayerClassNameResult] = []
        try:
            for layer_name in layer_names:
                frame = gpd.read_file(source, layer=layer_name)
                if layer_name in matching_layers:
                    if CLASS_NAME_FIELD in frame.columns:
                        raise ValueError(
                            f"Layer '{layer_name}' already contains a "
                            f"'{CLASS_NAME_FIELD}' column"
                        )
                    class_name = class_names[layer_name]
                    frame[CLASS_NAME_FIELD] = class_name
                    results.append(
                        LayerClassNameResult(
                            layer_name=layer_name,
                            class_name=class_name,
                            feature_count=len(frame),
                        )
                    )
                frame.to_file(
                    temporary_path,
                    layer=layer_name,
                    driver="GPKG",
                    mode="w",
                    index=False,
                )
            os.replace(temporary_path, source)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise

        return GeoPackageClassNameResult(
            source_path=source,
            updated_layers=tuple(results),
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument(
        "--classes-path",
        type=Path,
        default=DEFAULT_CLASSES_PATH,
        help=f"Forest class YAML path (default: {DEFAULT_CLASSES_PATH}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = GeoPackageClassNameAdder(
            source_path=args.input_path,
            classes_path=args.classes_path,
        ).add()
    except (FileNotFoundError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    for layer in result.updated_layers:
        print(
            f"Layer: {layer.layer_name}; class_name: {layer.class_name}; "
            f"features: {layer.feature_count}"
        )
    print(f"Updated GeoPackage: {result.source_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
