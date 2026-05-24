CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS mart;

CREATE TABLE IF NOT EXISTS mart.layer_catalog (
    id bigserial PRIMARY KEY,
    layer_name text NOT NULL UNIQUE,
    source text NOT NULL,
    source_query text,
    area_name text NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now(),
    feature_count integer NOT NULL DEFAULT 0,
    notes text
);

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
);

CREATE TABLE IF NOT EXISTS mart.risk_factor_weights (
    factor_key text PRIMARY KEY,
    factor_name text NOT NULL,
    default_weight numeric(8,4) NOT NULL,
    risk_direction text NOT NULL CHECK (risk_direction IN ('higher_is_worse', 'lower_is_worse', 'presence_is_worse')),
    notes text
);

INSERT INTO mart.risk_factor_weights (factor_key, factor_name, default_weight, risk_direction, notes)
VALUES
    ('major_roads', 'Major roads proximity', 0.18, 'presence_is_worse', 'Proxy for traffic emissions and noise'),
    ('industrial_sites', 'Industrial land use proximity', 0.24, 'presence_is_worse', 'Proxy for industrial pollution pressure'),
    ('landfill_sites', 'Landfill and waste sites proximity', 0.22, 'presence_is_worse', 'Proxy for waste exposure risk'),
    ('sensitive_places', 'Schools and hospitals exposure', 0.18, 'presence_is_worse', 'Sensitive population receptors'),
    ('green_spaces', 'Green space availability', 0.18, 'lower_is_worse', 'Vegetation and recreation buffer')
ON CONFLICT (factor_key) DO UPDATE SET
    factor_name = EXCLUDED.factor_name,
    default_weight = EXCLUDED.default_weight,
    risk_direction = EXCLUDED.risk_direction,
    notes = EXCLUDED.notes;
