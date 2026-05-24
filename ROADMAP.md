# Innovation Roadmap

The current product is a working local MVP: PostGIS data model, Kazakhstan AOI registry, AOI-scoped OSM ingestion, ecological risk grid, AI Investigator, scenario simulation, GeoPackage export, QGIS compatibility, and browser dashboard.

## V0.2 Hardening

- Add repeatable toolchain checks and keep `scripts/rebuild_all.sh` as the single full rebuild command.
- Add priority-zone exports to the GeoPackage so QGIS sees the same intelligence layer as the web app.
- Keep smoke tests for API health, grid, source layers, priority zones, cell investigation, and scenario simulation.
- Expand enabled AOI coverage from Almaty and Astana to all 24 enabled city AOIs in `data/kazakhstan_aoi.json`.

## V0.3 Satellite Intelligence Layer

- Sentinel-2 NDVI per grid cell.
- Vegetation loss trend by month and season.
- Bare-soil and dust-exposure proxy.
- Urban heat proxy from thermal datasets where available.
- Confidence score per cell based on cloud cover, source freshness, and source density.

## V0.4 Real-Time Alerting

- NASA FIRMS fire hotspot ingestion.
- OpenAQ air-quality observations where available.
- Weekly change detection for new waste/industrial pressure signals.
- Alert rules: new hotspot near sensitive places, high-risk cell worsening, green cover drop, unvalidated urgent zone.

## V0.5 Field Intelligence

- Mobile-friendly field report form with photos, GPS, severity, and source confidence.
- Field validation queue from `mart.almaty_priority_zones`.
- Before/after evidence timeline for cleanup or mitigation.
- Inspector reports as HTML/PDF.

## V0.6 Differentiating AI

- Multi-factor explainability for every cell.
- Scenario simulation for mitigation options.
- Cross-country ecological risk comparison with normalized local weights.
- Vision model for illegal dumping, burn scars, bare soil, and visible industrial plumes.
- Natural-language analyst interface over PostGIS and raster summaries.

## V1.0 Product Shape

- Country dashboards.
- City and district aggregation.
- Public web map plus expert analyst mode.
- QGIS plugin/export workflow for government and NGO users.
- Evidence-backed API that can feed reports, alerts, and policy dashboards.
