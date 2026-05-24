# Free Data Sources

Downloaded local sources live in `data/external`.

## Downloaded

| Source | Local file | Use |
| --- | --- | --- |
| Geofabrik Kazakhstan OSM PBF | `data/external/geofabrik/kazakhstan-latest.osm.pbf` | Daily OpenStreetMap extract for precise offline processing. |
| Geofabrik Kazakhstan QGIS GeoPackage | `data/external/geofabrik/kazakhstan-latest-free.gpkg.zip` | QGIS-ready OSM layers. |
| Overture Places | `data/external/overture/kazakhstan_places.geoparquet` | Free POI/place/business-style data to replace paid directory APIs where possible. |
| Overture Buildings | `data/external/overture/kazakhstan_buildings.geoparquet` | Building footprints for exposure, density, urban form, and risk context. |

## Counts From Current Download

- Overture Places: 221,554 point features.
- Overture Buildings: 34,763,412 multipolygon features.
- Geofabrik QGIS package: zipped GeoPackage containing `kazakhstan.gpkg`.

## Refresh

```bash
scripts/download_free_sources.sh
```

The script uses resumable `curl` for Geofabrik and Overture's official downloader for Places and Buildings.

## Sources That Need Credentials

- NASA FIRMS active-fire CSV/archive downloads require Earthdata/FIRMS access.
- OpenAQ API access can require an API key depending on endpoint and quota.
- Google Earth Engine requires authentication with `earthengine authenticate`.

Keep these credentials out of git and pass them through `.env` or local shell environment.
