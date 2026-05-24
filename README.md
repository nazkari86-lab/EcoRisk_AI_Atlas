# EcoRisk AI Atlas

Kazakhstan-scale ecological risk monitoring with PostGIS, QGIS, Python, satellite/GIS data, and AI.

Current implementation: Kazakhstan AOI registry with detailed 1 km grids for loaded city AOIs and aggregate region summaries.

## Quick Start

```bash
cd /Users/dulatnurlanuly/Downloads/ecorisk-ai-atlas
source .venv/bin/activate
```

Run the local web dashboard:

```bash
scripts/run_api.sh
```

Open:

```text
http://127.0.0.1:8020/
```

API docs:

```text
http://127.0.0.1:8020/docs
```

Smoke check while the API is running:

```bash
python tests/smoke_check.py
```

Check local GIS/AI tool readiness:

```bash
scripts/check_tools.sh
```

Apply database schema:

```bash
/opt/homebrew/opt/postgresql@17/bin/psql -p 5433 ecorisk_ai -f sql/001_schema.sql
```

Sync Kazakhstan AOI catalogue:

```bash
python scripts/sync_aoi_catalog.py
```

Load OpenStreetMap layers for a selected AOI:

```bash
python scripts/load_osm_kazakhstan.py --aoi almaty_city
python scripts/load_osm_kazakhstan.py --aoi astana
```

Load all enabled city AOIs:

```bash
python scripts/load_osm_kazakhstan.py --all
```

The loader is batch-safe: if Overpass/OSM times out for an AOI layer, it writes a small deterministic fallback layer tagged in `source_place` with a `fallback:` prefix. Use `--no-fallback` to require strictly live OSM data.

Strict live-OSM rebuild for the most accurate maps:

```bash
scripts/rebuild_precise.sh
```

This command refuses fallback geometry. It is slower and depends on Overpass availability, but the resulting raw layers are live OSM-only.

Build AOI-scoped 1 km ecological risk grids:

```bash
/opt/homebrew/opt/postgresql@17/bin/psql -p 5433 ecorisk_ai -f sql/002_ecorisk_grid.sql
```

Build AI investigator and priority-zone views:

```bash
/opt/homebrew/opt/postgresql@17/bin/psql -p 5433 ecorisk_ai -f sql/003_intelligence_views.sql
```

Export and render a quick preview:

```bash
ogr2ogr -f GPKG data/processed/kazakhstan_ecorisk.gpkg "PG:host=localhost port=5433 dbname=ecorisk_ai user=dulatnurlanuly" mart.ecorisk_grid mart.priority_zones mart.region_summary mart.aoi_catalog raw.major_roads raw.sensitive_places raw.industrial_sites raw.landfill_sites raw.green_spaces -overwrite
python scripts/render_preview.py
```

Connect QGIS to PostGIS:

```text
Host: localhost
Port: 5433
Database: ecorisk_ai
Username: dulatnurlanuly
Password: empty
```

Useful PostGIS layers:

- `mart.aoi_catalog`
- `mart.ecorisk_grid`
- `mart.cell_explainability`
- `mart.priority_zones`
- `mart.region_summary`
- `raw.major_roads`
- `raw.sensitive_places`
- `raw.industrial_sites`
- `raw.landfill_sites`
- `raw.green_spaces`

Legacy Almaty-only compatibility views remain available:

- `mart.almaty_ecorisk_grid`
- `mart.almaty_cell_explainability`
- `mart.almaty_priority_zones`

Generated local files:

- `data/processed/kazakhstan_ecorisk.gpkg`
- `exports/kazakhstan_ecorisk_preview.png`
- `exports/web-dashboard-kazakhstan-desktop-final.png`
- `exports/web-dashboard-kazakhstan-investigator-final.png`
- `exports/web-dashboard-kazakhstan-mobile-final.png`

## API

- `GET /api/health`
- `GET /api/method`
- `GET /api/tools/status`
- `GET /api/aois`
- `GET /api/regions/summary`
- `GET /api/summary?aoi_id=almaty_city`
- `GET /api/grid?aoi_id=astana&min_score=70`
- `GET /api/layers/major_roads?aoi_id=almaty_city`
- `GET /api/priority-zones?aoi_id=almaty_city`
- `GET /api/cells/506`
- `GET /api/scenario/506?intervention=combined_intervention`
- `GET /api/report/506`

## Rebuild Everything

```bash
scripts/rebuild_all.sh
```

For normal rebuilds, `OSM_TIMEOUT_SECONDS` controls how long each AOI/layer waits for Overpass before fallback:

```bash
OSM_TIMEOUT_SECONDS=90 scripts/rebuild_all.sh
```

## Method

See [docs/METHOD.md](docs/METHOD.md).

## Data And Roadmap

- [docs/FREE_SOURCES.md](docs/FREE_SOURCES.md)
- [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)
- [docs/ROADMAP.md](docs/ROADMAP.md)
