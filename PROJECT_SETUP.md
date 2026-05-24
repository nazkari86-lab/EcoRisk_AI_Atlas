# EcoRisk AI Atlas local setup

## Python

Use the project virtual environment:

```bash
cd /Users/dulatnurlanuly/Downloads/ecorisk-ai-atlas
source .venv/bin/activate
```

Useful checks:

```bash
python -c "import geoai, geopandas, rasterio, geemap, torch, torchgeo; print('ok')"
geoai --help
jupyter lab
```

## PostgreSQL / PostGIS

PostgreSQL 15 remains on the default port:

```bash
psql -p 5432 postgres
```

PostGIS is configured on PostgreSQL 17 at port 5433:

```bash
/opt/homebrew/opt/postgresql@17/bin/psql -p 5433 ecorisk_ai
```

Connection settings for QGIS, DBeaver, or pgAdmin:

```text
Host: localhost
Port: 5433
Database: ecorisk_ai
Username: dulatnurlanuly
Password: empty / local trust auth
```

PostGIS verification:

```sql
SELECT postgis_full_version();
```

## Installed desktop apps

- QGIS: `/Applications/QGIS-final-4_0_2.app`
- Docker Desktop: `/Applications/Docker.app`
- Visual Studio Code: `/Applications/Visual Studio Code.app`
- pgAdmin 4: `/Applications/pgAdmin 4.app`
- DBeaver: `/Applications/DBeaver.app`

