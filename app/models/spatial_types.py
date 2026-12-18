"""Dialect-aware spatial geometry SQLAlchemy type and Shapely/GeoJSON helpers."""

import json
from typing import Any

from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator


def to_shapely(value: dict[str, Any] | BaseGeometry | str | None) -> BaseGeometry | None:
    """Convert a GeoJSON dict, JSON string, or Shapely geometry into a Shapely geometry."""
    if value is None:
        return None
    if isinstance(value, BaseGeometry):
        return value
    if isinstance(value, str):
        value = json.loads(value)
    if isinstance(value, dict):
        return shape(value)
    raise TypeError(f"Unsupported geometry representation: {type(value)!r}")


def from_shapely(geom: BaseGeometry | dict[str, Any] | None) -> dict[str, Any] | None:
    """Convert a Shapely geometry or GeoJSON dict into a canonical GeoJSON geometry dict."""
    if geom is None:
        return None
    if isinstance(geom, dict):
        return geom
    if isinstance(geom, BaseGeometry):
        # mapping() returns nested tuples in some Shapely versions; normalize via JSON-compatible lists
        return json.loads(json.dumps(mapping(geom)))
    raise TypeError(f"Unsupported geometry type: {type(geom)!r}")


class SpatialGeometry(TypeDecorator):
    """Stores canonical GeoJSON geometry in SQLite/Text and interoperates with Shapely/PostGIS."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, BaseGeometry):
            value = from_shapely(value)
        if isinstance(value, dict):
            return json.dumps(value)
        if isinstance(value, str):
            return value
        raise TypeError(f"Cannot serialize geometry of type {type(value)!r}")

    def process_result_value(self, value: Any, dialect: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            return json.loads(value)
        return value
