#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export VIRTUAL_ENV="$PWD/.venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"

echo "EcoRisk AI Atlas toolchain check"
echo

check_cmd() {
  local label="$1"
  local cmd="$2"
  if command -v "$cmd" >/dev/null 2>&1; then
    echo "[ok]      $label: $(command -v "$cmd")"
  else
    echo "[missing] $label"
  fi
}

check_app() {
  local label="$1"
  local path="$2"
  if [ -d "$path" ]; then
    echo "[ok]      $label: $path"
  else
    echo "[missing] $label: $path"
  fi
}

check_cmd "PostgreSQL client" "psql"
check_cmd "GDAL ogr2ogr" "ogr2ogr"
check_cmd "Docker CLI" "docker"
check_cmd "VS Code CLI" "code"
check_cmd "Earth Engine CLI" "earthengine"
check_cmd "Hugging Face CLI" "huggingface-cli"
check_cmd "JupyterLab" "jupyter"
check_cmd "GeoAI CLI" "geoai"

check_app "QGIS" "/Applications/QGIS-final-4_0_2.app"
check_app "Docker Desktop" "/Applications/Docker.app"
check_app "DBeaver" "/Applications/DBeaver.app"
check_app "pgAdmin 4" "/Applications/pgAdmin 4.app"
check_app "Visual Studio Code" "/Applications/Visual Studio Code.app"

echo
python - <<'PY'
import importlib.util

packages = {
    "geoai": "GeoAI workflows",
    "geopandas": "Vector GIS analysis",
    "rasterio": "Raster IO",
    "rioxarray": "Raster analytics",
    "osmnx": "OpenStreetMap ingestion",
    "ee": "Google Earth Engine client",
    "pystac_client": "STAC catalogue access",
    "planetary_computer": "Planetary Computer signing",
    "torch": "Deep learning runtime",
    "torchgeo": "Geospatial ML datasets",
    "ultralytics": "YOLO detection models",
    "fastapi": "Local API",
    "psycopg": "PostgreSQL driver",
}

for package, purpose in packages.items():
    status = "ok" if importlib.util.find_spec(package) else "missing"
    print(f"[{status:<7}] {package}: {purpose}")
PY
