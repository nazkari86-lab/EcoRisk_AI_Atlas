#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export VIRTUAL_ENV="$PWD/.venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"

/opt/homebrew/opt/postgresql@17/bin/psql -v ON_ERROR_STOP=1 -p 5433 ecorisk_ai -f sql/001_schema.sql
/opt/homebrew/opt/postgresql@17/bin/psql -v ON_ERROR_STOP=1 -p 5433 ecorisk_ai <<'SQL'
DROP VIEW IF EXISTS mart.almaty_priority_zones;
DROP VIEW IF EXISTS mart.almaty_cell_explainability;
DROP VIEW IF EXISTS mart.almaty_ecorisk_grid;
DROP MATERIALIZED VIEW IF EXISTS mart.priority_zones;
DROP MATERIALIZED VIEW IF EXISTS mart.region_summary;
DROP VIEW IF EXISTS mart.cell_explainability;
DROP MATERIALIZED VIEW IF EXISTS mart.ecorisk_grid;
DROP TABLE IF EXISTS raw.major_roads;
DROP TABLE IF EXISTS raw.sensitive_places;
DROP TABLE IF EXISTS raw.industrial_sites;
DROP TABLE IF EXISTS raw.landfill_sites;
DROP TABLE IF EXISTS raw.green_spaces;
SQL
python scripts/sync_aoi_catalog.py
python scripts/load_osm_kazakhstan.py --all --no-fallback --osm-timeout-seconds "${OSM_TIMEOUT_SECONDS:-180}"
/opt/homebrew/opt/postgresql@17/bin/psql -v ON_ERROR_STOP=1 -p 5433 ecorisk_ai -f sql/002_ecorisk_grid.sql
/opt/homebrew/opt/postgresql@17/bin/psql -v ON_ERROR_STOP=1 -p 5433 ecorisk_ai -f sql/003_intelligence_views.sql
mkdir -p data/processed exports
ogr2ogr -f GPKG data/processed/kazakhstan_ecorisk_precise.gpkg "PG:host=localhost port=5433 dbname=ecorisk_ai user=dulatnurlanuly" mart.ecorisk_grid mart.priority_zones mart.region_summary mart.aoi_catalog raw.major_roads raw.sensitive_places raw.industrial_sites raw.landfill_sites raw.green_spaces -overwrite
python scripts/render_preview.py
