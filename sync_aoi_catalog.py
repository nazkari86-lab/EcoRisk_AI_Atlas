from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text


ROOT = Path(__file__).resolve().parents[1]
AOI_FILE = ROOT / "data" / "kazakhstan_aoi.json"
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://dulatnurlanuly@localhost:5433/ecorisk_ai",
)


def load_aois() -> list[dict[str, Any]]:
    with AOI_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def main() -> None:
    engine = create_engine(DATABASE_URL)
    aois = load_aois()
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS mart"))
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS mart.aoi_catalog (
                    aoi_id text PRIMARY KEY,
                    name_ru text NOT NULL,
                    name_en text NOT NULL,
                    aoi_type text NOT NULL CHECK (aoi_type IN ('region', 'republican_city', 'city')),
                    parent_region_id text,
                    osm_place_query text NOT NULL,
                    center_lat double precision NOT NULL,
                    center_lon double precision NOT NULL,
                    grid_size_m integer NOT NULL DEFAULT 1000,
                    enabled boolean NOT NULL DEFAULT false,
                    priority integer NOT NULL DEFAULT 999,
                    updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        for aoi in aois:
            conn.execute(
                text(
                    """
                    INSERT INTO mart.aoi_catalog (
                        aoi_id, name_ru, name_en, aoi_type, parent_region_id,
                        osm_place_query, center_lat, center_lon, grid_size_m,
                        enabled, priority
                    )
                    VALUES (
                        :aoi_id, :name_ru, :name_en, :aoi_type, :parent_region_id,
                        :osm_place_query, :center_lat, :center_lon, :grid_size_m,
                        :enabled, :priority
                    )
                    ON CONFLICT (aoi_id) DO UPDATE SET
                        name_ru = EXCLUDED.name_ru,
                        name_en = EXCLUDED.name_en,
                        aoi_type = EXCLUDED.aoi_type,
                        parent_region_id = EXCLUDED.parent_region_id,
                        osm_place_query = EXCLUDED.osm_place_query,
                        center_lat = EXCLUDED.center_lat,
                        center_lon = EXCLUDED.center_lon,
                        grid_size_m = EXCLUDED.grid_size_m,
                        enabled = EXCLUDED.enabled,
                        priority = EXCLUDED.priority,
                        updated_at = now()
                    """
                ),
                {
                    **aoi,
                    "aoi_type": aoi["type"],
                },
            )
    top_level = sum(1 for aoi in aois if aoi["type"] in {"region", "republican_city"})
    enabled = sum(1 for aoi in aois if aoi["enabled"])
    print(f"Synced {len(aois)} AOIs ({top_level} top-level, {enabled} enabled)")


if __name__ == "__main__":
    main()
