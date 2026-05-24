#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export VIRTUAL_ENV="$PWD/.venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"
export SSL_CERT_FILE="${SSL_CERT_FILE:-$(python -c 'import certifi; print(certifi.where())')}"

mkdir -p data/external/geofabrik data/external/overture data/external/firms data/external/openaq data/external/manifests

echo "Downloading Geofabrik Kazakhstan OSM PBF..."
curl -L -C - --fail --progress-bar \
  -o data/external/geofabrik/kazakhstan-latest.osm.pbf \
  https://download.geofabrik.de/asia/kazakhstan-latest.osm.pbf

echo "Downloading Geofabrik Kazakhstan QGIS-ready GeoPackage..."
curl -L -C - --fail --progress-bar \
  -o data/external/geofabrik/kazakhstan-latest-free.gpkg.zip \
  https://download.geofabrik.de/asia/kazakhstan-latest-free.gpkg.zip

echo "Downloading Overture Places for Kazakhstan bbox..."
overturemaps download \
  --bbox 46.0,40.0,88.0,56.5 \
  -f geoparquet \
  --type place \
  -o data/external/overture/kazakhstan_places.geoparquet

echo "Downloading Overture Buildings for Kazakhstan bbox..."
overturemaps download \
  --bbox 46.0,40.0,88.0,56.5 \
  -f geoparquet \
  --type building \
  -o data/external/overture/kazakhstan_buildings.geoparquet

python scripts/write_free_sources_manifest.py
