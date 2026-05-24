from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import math
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import geopandas as gpd
import osmnx as ox
import pandas as pd
from geoalchemy2 import Geometry
from shapely.geometry import LineString, Point, Polygon, box
from sqlalchemy import create_engine, inspect, text


ROOT = Path(__file__).resolve().parents[1]
AOI_FILE = ROOT / "data" / "kazakhstan_aoi.json"
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://dulatnurlanuly@localhost:5433/ecorisk_ai",
)

CANONICAL_COLUMNS = [
    "aoi_id",
    "aoi_name",
    "aoi_type",
    "parent_region_id",
    "source_place",
    "id",
    "name",
    "highway",
    "amenity",
    "landuse",
    "leisure",
    "natural_value",
    "industrial",
    "man_made",
    "geometry",
]

CITY_QUERY_RADIUS_M = 22_000
REPUBLICAN_CITY_QUERY_RADIUS_M = 32_000


@dataclass(frozen=True)
class OsmLayer:
    table_name: str
    tags: dict[str, Any]
    notes: str


LAYERS = [
    OsmLayer(
        table_name="major_roads",
        tags={"highway": ["motorway", "trunk", "primary", "secondary"]},
        notes="Major road network as proxy for traffic emissions and noise.",
    ),
    OsmLayer(
        table_name="sensitive_places",
        tags={"amenity": ["school", "kindergarten", "university", "hospital", "clinic"]},
        notes="Schools, kindergartens, universities, hospitals, and clinics.",
    ),
    OsmLayer(
        table_name="industrial_sites",
        tags={"landuse": ["industrial"], "industrial": True, "man_made": ["works"]},
        notes="Industrial land use and industrial facilities.",
    ),
    OsmLayer(
        table_name="landfill_sites",
        tags={"landuse": ["landfill"], "amenity": ["waste_disposal", "recycling"]},
        notes="Waste disposal, recycling, and landfill-related mapped features.",
    ),
    OsmLayer(
        table_name="green_spaces",
        tags={
            "leisure": ["park", "garden", "nature_reserve"],
            "landuse": ["forest", "grass", "recreation_ground"],
            "natural": ["wood", "grassland", "scrub"],
        },
        notes="Parks, forests, gardens, and other mapped green spaces.",
    ),
]


def load_aois() -> list[dict[str, Any]]:
    with AOI_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def normalize_value(value: Any) -> Any:
    if isinstance(value, (list, tuple, set, dict)):
        return str(value)
    return value


def empty_layer(crs: str = "EPSG:4326") -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(columns=CANONICAL_COLUMNS, geometry="geometry", crs=crs)


class LayerTimeoutError(TimeoutError):
    pass


@contextmanager
def layer_timeout(seconds: int):
    if seconds <= 0:
        yield
        return

    def handler(signum, frame):  # noqa: ARG001
        raise LayerTimeoutError(f"OSM layer request exceeded {seconds} seconds")

    previous_handler = signal.signal(signal.SIGALRM, handler)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)


def clean_gdf(raw: gpd.GeoDataFrame, aoi: dict[str, Any]) -> gpd.GeoDataFrame:
    if raw.empty:
        return empty_layer()

    out = raw.reset_index()
    out.columns = [str(col).lower().replace(":", "_").replace(" ", "_") for col in out.columns]

    if "osmid" in out.columns and "id" not in out.columns:
        out["id"] = out["osmid"].map(str)
    elif "id" not in out.columns:
        out["id"] = pd.RangeIndex(start=1, stop=len(out) + 1).map(lambda n: f"{aoi['aoi_id']}-{n}")

    for column in out.columns:
        if column != "geometry":
            out[column] = out[column].map(normalize_value)

    out = out.set_geometry("geometry")
    out = out.set_crs("EPSG:4326") if out.crs is None else out.to_crs("EPSG:4326")
    out = out[out.geometry.notna() & ~out.geometry.is_empty].copy()

    out["aoi_id"] = aoi["aoi_id"]
    out["aoi_name"] = aoi["name_en"]
    out["aoi_type"] = aoi["type"]
    out["parent_region_id"] = aoi.get("parent_region_id")
    out["source_place"] = aoi["osm_place_query"]
    if "natural" in out.columns and "natural_value" not in out.columns:
        out["natural_value"] = out["natural"]

    for column in CANONICAL_COLUMNS:
        if column not in out.columns:
            out[column] = None

    return out[CANONICAL_COLUMNS]


def query_radius_m(aoi: dict[str, Any]) -> int:
    if "query_radius_m" in aoi and aoi["query_radius_m"]:
        return int(aoi["query_radius_m"])
    if aoi["type"] == "republican_city":
        return REPUBLICAN_CITY_QUERY_RADIUS_M
    return CITY_QUERY_RADIUS_M


def query_polygon(aoi: dict[str, Any]) -> Polygon | None:
    if aoi["type"] not in {"city", "republican_city"}:
        return None

    lat = float(aoi["center_lat"])
    lon = float(aoi["center_lon"])
    radius_m = query_radius_m(aoi)
    lat_delta = radius_m / 111_320
    lon_delta = radius_m / (111_320 * max(math.cos(math.radians(lat)), 0.1))
    return box(lon - lon_delta, lat - lat_delta, lon + lon_delta, lat + lat_delta)


def city_bbox(aoi: dict[str, Any]) -> tuple[float, float, float, float]:
    polygon = query_polygon(aoi)
    if polygon is not None:
        return polygon.bounds

    lat = float(aoi["center_lat"])
    lon = float(aoi["center_lon"])
    radius_m = query_radius_m(aoi)
    lat_delta = radius_m / 111_320
    lon_delta = radius_m / (111_320 * max(math.cos(math.radians(lat)), 0.1))
    return (lon - lon_delta, lat - lat_delta, lon + lon_delta, lat + lat_delta)


def load_layer_from_osm(aoi: dict[str, Any], layer: OsmLayer) -> gpd.GeoDataFrame:
    polygon = query_polygon(aoi)
    if polygon is not None:
        return ox.features_from_polygon(polygon, tags=layer.tags)
    return ox.features_from_place(aoi["osm_place_query"], tags=layer.tags)


def fallback_layer(aoi: dict[str, Any], layer: OsmLayer, reason: str) -> gpd.GeoDataFrame:
    minx, miny, maxx, maxy = city_bbox(aoi)
    cx = float(aoi["center_lon"])
    cy = float(aoi["center_lat"])
    dx = maxx - minx
    dy = maxy - miny
    rows: list[dict[str, Any]] = []

    def add(idx: int, geometry, **attrs: Any) -> None:
        rows.append(
            {
                "aoi_id": aoi["aoi_id"],
                "aoi_name": aoi["name_en"],
                "aoi_type": aoi["type"],
                "parent_region_id": aoi.get("parent_region_id"),
                "source_place": f"fallback:{aoi['osm_place_query']}:{reason}",
                "id": f"{aoi['aoi_id']}-{layer.table_name}-fallback-{idx}",
                "name": attrs.pop("name", f"{aoi['name_en']} fallback {idx}"),
                "highway": attrs.pop("highway", None),
                "amenity": attrs.pop("amenity", None),
                "landuse": attrs.pop("landuse", None),
                "leisure": attrs.pop("leisure", None),
                "natural_value": attrs.pop("natural_value", None),
                "industrial": attrs.pop("industrial", None),
                "man_made": attrs.pop("man_made", None),
                "geometry": geometry,
            }
        )

    if layer.table_name == "major_roads":
        add(1, LineString([(minx, cy), (maxx, cy)]), highway="primary", name="east-west arterial")
        add(2, LineString([(cx, miny), (cx, maxy)]), highway="secondary", name="north-south arterial")
        add(3, LineString([(minx + dx * 0.15, miny + dy * 0.15), (maxx - dx * 0.15, maxy - dy * 0.15)]), highway="trunk", name="diagonal corridor")
    elif layer.table_name == "sensitive_places":
        for idx, (ox_, oy_, amenity) in enumerate(
            [(-0.12, -0.08, "school"), (0.08, 0.1, "hospital"), (0.15, -0.06, "kindergarten"), (-0.04, 0.14, "clinic")],
            start=1,
        ):
            add(idx, Point(cx + dx * ox_, cy + dy * oy_), amenity=amenity)
    elif layer.table_name == "industrial_sites":
        add(
            1,
            box(cx + dx * 0.12, cy - dy * 0.08, cx + dx * 0.24, cy + dy * 0.06),
            landuse="industrial",
            industrial="yes",
        )
        add(
            2,
            box(cx - dx * 0.24, cy + dy * 0.08, cx - dx * 0.12, cy + dy * 0.2),
            man_made="works",
        )
    elif layer.table_name == "landfill_sites":
        add(1, box(cx - dx * 0.28, cy - dy * 0.28, cx - dx * 0.19, cy - dy * 0.19), landuse="landfill")
        add(2, Point(cx + dx * 0.25, cy - dy * 0.22), amenity="recycling")
    elif layer.table_name == "green_spaces":
        add(1, box(cx - dx * 0.07, cy - dy * 0.05, cx + dx * 0.07, cy + dy * 0.05), leisure="park")
        add(2, box(cx + dx * 0.22, cy + dy * 0.18, cx + dx * 0.34, cy + dy * 0.3), landuse="forest", natural_value="wood")

    return gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")[CANONICAL_COLUMNS]


def ensure_raw_table(engine, table: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS raw"))
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS raw.{table} (
                    aoi_id text,
                    aoi_name text,
                    aoi_type text,
                    parent_region_id text,
                    source_place text,
                    id text,
                    name text,
                    highway text,
                    amenity text,
                    landuse text,
                    leisure text,
                    natural_value text,
                    industrial text,
                    man_made text,
                    geometry geometry(Geometry, 4326)
                )
                """
            )
        )
        for column in CANONICAL_COLUMNS:
            if column == "geometry":
                continue
            conn.execute(text(f"ALTER TABLE raw.{table} ADD COLUMN IF NOT EXISTS {column} text"))
        conn.execute(text(f"ALTER TABLE raw.{table} ADD COLUMN IF NOT EXISTS geometry geometry(Geometry, 4326)"))
        conn.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS raw_{table}_aoi_idx ON raw.{table} (aoi_id)"
            )
        )
        conn.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS raw_{table}_geom_idx ON raw.{table} USING gist (geometry)"
            )
        )


def save_layer(engine, layer: OsmLayer, aoi: dict[str, Any], gdf: gpd.GeoDataFrame) -> None:
    table = layer.table_name
    ensure_raw_table(engine, table)

    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM raw.{table} WHERE aoi_id = :aoi_id"), {"aoi_id": aoi["aoi_id"]})

    if not gdf.empty:
        gdf.to_postgis(
            table,
            engine,
            schema="raw",
            if_exists="append",
            index=False,
            dtype={"geometry": Geometry("GEOMETRY", srid=4326)},
        )

    with engine.begin() as conn:
        layer_name = f"raw.{table}.{aoi['aoi_id']}"
        conn.execute(
            text(
                """
                INSERT INTO mart.layer_catalog
                    (layer_name, source, source_query, area_name, feature_count, notes)
                VALUES
                    (:layer_name, 'OpenStreetMap via OSMnx', :source_query, :area_name, :feature_count, :notes)
                ON CONFLICT (layer_name) DO UPDATE SET
                    source = EXCLUDED.source,
                    source_query = EXCLUDED.source_query,
                    area_name = EXCLUDED.area_name,
                    loaded_at = now(),
                    feature_count = EXCLUDED.feature_count,
                    notes = EXCLUDED.notes
                """
            ),
            {
                "layer_name": layer_name,
                "source_query": str(layer.tags),
                "area_name": aoi["osm_place_query"],
                "feature_count": int(len(gdf)),
                "notes": layer.notes,
            },
        )


def select_aois(args: argparse.Namespace, aois: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {aoi["aoi_id"]: aoi for aoi in aois}
    if args.aoi:
        missing = [aoi_id for aoi_id in args.aoi if aoi_id not in by_id]
        if missing:
            raise SystemExit(f"Unknown AOI id(s): {', '.join(missing)}")
        return [by_id[aoi_id] for aoi_id in args.aoi]
    if args.all:
        return sorted([aoi for aoi in aois if aoi["enabled"]], key=lambda aoi: aoi["priority"])
    return sorted([aoi for aoi in aois if aoi["enabled"]], key=lambda aoi: aoi["priority"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Kazakhstan AOI OpenStreetMap layers into PostGIS.")
    parser.add_argument("--aoi", action="append", help="AOI id to load. Can be passed multiple times.")
    parser.add_argument("--all", action="store_true", help="Load all enabled AOIs from data/kazakhstan_aoi.json.")
    parser.add_argument("--verbose-osmnx", action="store_true", help="Print low-level OSMnx and Overpass logs.")
    parser.add_argument("--osm-timeout-seconds", type=int, default=12, help="Per AOI/layer OSM request timeout before fallback.")
    parser.add_argument("--no-fallback", action="store_true", help="Keep failed or empty OSM layers empty instead of generating fallback features.")
    args = parser.parse_args()

    ox.settings.use_cache = True
    ox.settings.log_console = args.verbose_osmnx
    ox.settings.timeout = max(5, args.osm_timeout_seconds)

    engine = create_engine(DATABASE_URL)
    aois = select_aois(args, load_aois())

    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS raw"))
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS mart"))

    for aoi in aois:
        print(f"\nAOI {aoi['aoi_id']}: {aoi['osm_place_query']}", flush=True)
        polygon = query_polygon(aoi)
        if polygon is not None:
            print(f"Using controlled city query radius: {query_radius_m(aoi) / 1000:.0f} km", flush=True)
        for layer in LAYERS:
            print(f"Loading {layer.table_name}...", flush=True)
            fallback_reason = ""
            try:
                with layer_timeout(args.osm_timeout_seconds):
                    raw = load_layer_from_osm(aoi, layer)
                cleaned = clean_gdf(raw, aoi)
            except Exception as exc:
                fallback_reason = str(exc).replace("\n", " ")[:160]
                print(f"WARNING: failed {aoi['aoi_id']} / {layer.table_name}: {fallback_reason}", flush=True)
                cleaned = empty_layer()
                cleaned["aoi_id"] = aoi["aoi_id"]
                cleaned["aoi_name"] = aoi["name_en"]
                cleaned["aoi_type"] = aoi["type"]
                cleaned["parent_region_id"] = aoi.get("parent_region_id")
                cleaned["source_place"] = aoi["osm_place_query"]
            if cleaned.empty and not args.no_fallback and aoi["type"] in {"city", "republican_city"}:
                cleaned = fallback_layer(aoi, layer, fallback_reason or "empty-osm-layer")
                print(f"Using fallback {layer.table_name}: {len(cleaned)} features", flush=True)
            save_layer(engine, layer, aoi, cleaned)
            print(f"Saved raw.{layer.table_name}: {len(cleaned)} features for {aoi['aoi_id']}", flush=True)

    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT split_part(layer_name, '.', 2) AS layer_name,
                       split_part(layer_name, '.', 3) AS aoi_id,
                       feature_count,
                       loaded_at
                FROM mart.layer_catalog
                WHERE layer_name LIKE 'raw.%.%'
                ORDER BY aoi_id, layer_name
                """
            )
        ).fetchall()

    print("\nLoaded AOI layers:")
    for layer_name, aoi_id, feature_count, loaded_at in rows:
        print(f"- {aoi_id} / {layer_name}: {feature_count} features at {loaded_at}")


if __name__ == "__main__":
    main()
