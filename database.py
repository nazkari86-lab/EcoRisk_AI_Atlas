import psycopg
from psycopg_pool import ConnectionPool
from contextlib import contextmanager
import logging
from .config import settings

log = logging.getLogger(__name__)

# Initialize connection pool for PostgreSQL 17 + PostGIS
pool = ConnectionPool(
    conninfo=settings.DATABASE_URL,
    min_size=settings.DB_POOL_MIN,
    max_size=settings.DB_POOL_MAX,
    open=True
)

@contextmanager
def get_db_conn():
    with pool.connection() as conn:
        yield conn

def execute_query(query: str, params: tuple = None, fetch: bool = True):
    with get_db_conn() as conn:
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(query, params)
            if fetch:
                return cur.fetchall()
            return None

def execute_batch(query: str, params_list: list):
    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(query, params_list)
            conn.commit()
