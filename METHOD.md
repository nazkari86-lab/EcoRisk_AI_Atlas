# EcoRisk AI Atlas Method

## Scope

Area: Kazakhstan AOI registry.

Spatial strategy:

- City AOIs use detailed 1 km square grids stored in `mart.ecorisk_grid`.
- Regions and cities of republican significance are top-level summary units in `mart.region_summary`.
- Legacy Almaty views are kept for compatibility: `mart.almaty_ecorisk_grid`, `mart.almaty_cell_explainability`, and `mart.almaty_priority_zones`.

## Current Inputs

The current version uses OpenStreetMap layers loaded through OSMnx for each enabled AOI:

- Major roads: traffic emissions and noise proxy.
- Industrial sites: industrial pollution pressure proxy.
- Landfill and waste sites: waste exposure proxy.
- Sensitive places: schools, kindergartens, universities, hospitals, clinics.
- Green spaces: parks, forests, gardens, grassland, and similar mapped vegetation.

## Score

The current risk score is an interpretable weighted index from 0 to 100:

```text
roads proximity          18%
industrial proximity     24%
waste proximity          22%
sensitive exposure       18%
green deficit            18%
```

Risk classes:

```text
0-29.99    low
30-49.99   medium
50-69.99   high
70-100     very_high
```

## Spatial Performance

`sql/002_ecorisk_grid.sql` creates projected helper tables before calculating distances and intersections. This keeps spatial joins indexable and makes rebuilds practical:

- `mart.major_roads_m`
- `mart.sensitive_places_m`
- `mart.industrial_sites_m`
- `mart.landfill_sites_m`
- `mart.green_spaces_m`

These are internal helper tables. The public analysis outputs are `mart.ecorisk_grid`, `mart.cell_explainability`, `mart.priority_zones`, and `mart.region_summary`.

## Intelligence Layer

`sql/003_intelligence_views.sql` adds an investigation layer on top of the base grid:

- `mart.cell_explainability`: per-cell factor contribution points, dominant factor, recommended action, priority, and field-validation need.
- `mart.priority_zones`: high and very-high risk cells that should be inspected first.
- `mart.region_summary`: aggregate ranking for 17 regions and 3 republican cities.
- `/api/cells/{cell_id}`: narrative summary, factor bars, and mitigation scenarios.
- `/api/scenario/{cell_id}`: fast "what-if" simulation for green corridors, waste cleanup, industrial buffers, traffic buffers, and combined intervention.
- `/api/report/{cell_id}`: printable HTML investigation report.

The scenario model is deliberately transparent. It changes factor intensities using documented assumptions and recomputes the same weighted score, so every result can be audited before scientific calibration.

## Known Limitations

This is a credible MVP, not a scientific final model yet.

- OSM completeness varies by neighborhood.
- Only loaded city AOIs have detailed 1 km grids; regions are aggregate summaries for v1.
- Green-space coverage should be replaced or validated with Sentinel-2 NDVI.
- Air quality is not yet included as measured PM2.5/NO2.
- Industrial and waste layers represent mapped presence, not verified emissions.
- Population exposure is represented indirectly through sensitive places only.

## Next Data Upgrades

1. Sentinel-2 NDVI and vegetation loss by season.
2. VIIRS/MODIS fire hotspots.
3. OpenAQ or Kazhydromet air-quality measurements.
4. GHSL or WorldPop population exposure.
5. Administrative district aggregation.
6. Field-verified illegal dumping points.

See `docs/DATA_SOURCES.md` and `docs/ROADMAP.md` for the implementation order.
