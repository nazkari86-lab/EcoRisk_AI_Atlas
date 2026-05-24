# Data Sources And External Services

This file is the integration shortlist for turning the Almaty pilot into a repeatable monitoring product.

## Already Used

- OpenStreetMap through OSMnx: roads, sensitive places, industrial areas, waste sites, and green spaces.
- Local PostGIS: analysis database and serving source for QGIS, DBeaver, pgAdmin, and the FastAPI dashboard.

## Next Priority Sources

| Source | Use | Tooling | Notes |
| --- | --- | --- | --- |
| Copernicus Sentinel-2 L2A | NDVI, vegetation stress, urban heat proxy, bare soil | `pystac-client`, `rasterio`, `rioxarray`, `geemap` | Use STAC search first, then cache AOI rasters locally. |
| Google Earth Engine | Fast prototyping for NDVI, land surface temperature, time series | `earthengine-api`, `geemap` | Needs one-time authentication. |
| NASA FIRMS | Fire and smoke hotspot alerts | FIRMS Area API, `pandas`, PostGIS points | Needs a FIRMS map key for production. |
| OpenAQ | PM2.5, PM10, NO2, O3 measurements | OpenAQ v3 API, `requests`, PostGIS time-series tables | Registration/API access may be required. |
| GHSL / WorldPop | Population exposure and vulnerable groups proxy | raster ingestion, PostGIS raster/vector summaries | Use for exposure-weighted risk, not just hazard. |
| Overture Maps | More complete buildings, POIs, roads, places | `overturemaps` CLI/Python, DuckDB, GeoParquet | Useful for country-scale expansion where OSM is uneven. |

Official references checked on 2026-05-22:

- Copernicus Data Space STAC API: https://documentation.v1.dataspace.copernicus.eu/APIs/STAC.html
- Google Earth Engine API reference: https://developers.google.com/earth-engine/apidocs
- NASA FIRMS Area API: https://firms.modaps.eosdis.nasa.gov/api/area/
- OpenAQ API v3 docs: https://docs.openaq.org/
- Overture Maps docs: https://docs.overturemaps.org/

## Country Expansion Order

Start with countries where environmental monitoring need is high and open data can be assembled quickly:

1. Kazakhstan: industrial cities, mining, landfills, dust, water stress. Almaty pilot is already running.
2. Uzbekistan: Aral Sea legacy, dust, water stress, fast urban growth.
3. Kyrgyzstan: mining tailings, mountain hazards, Bishkek winter air pollution.
4. Tajikistan: landslides, mining, water and glacier-linked exposure.
5. Mongolia: coal, mining, Ulaanbaatar air pollution, steppe fires.
6. India and Pakistan: high population exposure, PM2.5, heat, flooding, industrial corridors.
7. Bangladesh: flooding, cyclones, heat, dense population exposure.
8. Indonesia: peat fires, deforestation, urban air pollution.
9. Nigeria: oil pollution, urban waste, flooding, population growth.
10. Türkiye: wildfire, earthquake-related industrial risk, urban heat, coastal pressure.

## Production Credentials Needed Later

- Google Earth Engine authentication.
- NASA FIRMS map key.
- OpenAQ API account if rate limits require it.
- Optional cloud storage bucket for raster cache.
- Optional alert channel: Telegram, Slack, email, or SMS provider.
