from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import matplotlib.pyplot as plt
from sqlalchemy import create_engine


DATABASE_URL = "postgresql+psycopg://dulatnurlanuly@localhost:5433/ecorisk_ai"
DEFAULT_AOI = "almaty_city"
OUTPUT = Path("exports/kazakhstan_ecorisk_preview.png")


def main() -> None:
    engine = create_engine(DATABASE_URL)
    grid = gpd.read_postgis(
        """
        SELECT cell_id, aoi_id, risk_score, risk_class, geometry
        FROM mart.ecorisk_grid
        WHERE aoi_id = %(aoi_id)s
        """,
        engine,
        geom_col="geometry",
        params={"aoi_id": DEFAULT_AOI},
    )
    roads = gpd.read_postgis(
        "SELECT geometry FROM raw.major_roads WHERE aoi_id = %(aoi_id)s",
        engine,
        geom_col="geometry",
        params={"aoi_id": DEFAULT_AOI},
    )

    grid = grid.to_crs(3857)
    roads = roads.to_crs(3857)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    fig, ax = plt.subplots(figsize=(14, 10), dpi=180)
    grid.plot(
        column="risk_score",
        ax=ax,
        cmap="inferno_r",
        linewidth=0.12,
        edgecolor="#333333",
        legend=True,
        legend_kwds={"label": "EcoRisk score (0-100)", "shrink": 0.72},
    )
    roads.plot(ax=ax, color="#1f2937", linewidth=0.25, alpha=0.45)
    ax.set_title("EcoRisk AI Atlas - Kazakhstan AOI risk grid", fontsize=18, pad=14)
    ax.set_axis_off()
    fig.tight_layout()
    fig.savefig(OUTPUT, bbox_inches="tight", facecolor="white")
    print(OUTPUT.resolve())


if __name__ == "__main__":
    main()
