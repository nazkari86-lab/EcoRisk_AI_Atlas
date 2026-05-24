from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXTERNAL = ROOT / "data" / "external"
MANIFEST = EXTERNAL / "manifests" / "free_sources_manifest.json"

SOURCES = {
    "geofabrik_osm_pbf": {
        "path": "geofabrik/kazakhstan-latest.osm.pbf",
        "url": "https://download.geofabrik.de/asia/kazakhstan-latest.osm.pbf",
        "purpose": "Daily OpenStreetMap Kazakhstan extract for precise offline processing.",
        "license": "OpenStreetMap ODbL",
    },
    "geofabrik_qgis_gpkg": {
        "path": "geofabrik/kazakhstan-latest-free.gpkg.zip",
        "url": "https://download.geofabrik.de/asia/kazakhstan-latest-free.gpkg.zip",
        "purpose": "QGIS-ready Kazakhstan OSM layers.",
        "license": "OpenStreetMap ODbL",
    },
    "overture_places": {
        "path": "overture/kazakhstan_places.geoparquet",
        "url": "https://docs.overturemaps.org/guides/places/",
        "purpose": "Free POI/business/place data to replace paid directory APIs.",
        "license": "Overture dataset licenses vary by source; see Overture metadata.",
    },
    "overture_buildings": {
        "path": "overture/kazakhstan_buildings.geoparquet",
        "url": "https://docs.overturemaps.org/getting-data/",
        "purpose": "Free building footprints for exposure and urban density analysis.",
        "license": "Overture dataset licenses vary by source; see Overture metadata.",
    },
}


def sha256(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    rows = []
    for key, source in SOURCES.items():
        path = EXTERNAL / source["path"]
        rows.append(
            {
                "id": key,
                **source,
                "exists": path.exists(),
                "size_bytes": path.stat().st_size if path.exists() else 0,
                "sha256": sha256(path),
            }
        )
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "sources": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(MANIFEST)


if __name__ == "__main__":
    main()
