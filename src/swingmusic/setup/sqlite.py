"""
Module to setup Sqlite databases and tables.
Applies migrations.
"""

from sqlalchemy import create_engine, inspect
from swingmusic.settings import Paths
from swingmusic.db.engine import DbEngine
from swingmusic.db import create_all_tables
from swingmusic.db.userdata import FavoritesTable


def make_favorites_per_user():
    """
    Rebuilds a favorite table that allows a hash once across all users,
    so each user can favorite it.
    """
    table = FavoritesTable.__table__
    uniques = inspect(DbEngine.engine).get_unique_constraints(table.name)

    if not any(u["column_names"] == ["hash"] for u in uniques):
        return

    columns = ", ".join(c.name for c in table.columns)

    with DbEngine.engine.begin() as conn:
        # sqlite3 opens no transaction for schema changes on its own
        conn.exec_driver_sql("BEGIN")
        conn.exec_driver_sql("ALTER TABLE favorite RENAME TO favorite_old")
        for index in table.indexes:
            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {index.name}")

        table.create(conn)
        conn.exec_driver_sql(f"INSERT INTO favorite ({columns}) SELECT {columns} FROM favorite_old")
        conn.exec_driver_sql("DROP TABLE favorite_old")


def setup_sqlite():
    """
    Create Sqlite databases and tables.
    """
    DbEngine._engine = create_engine(
        f"sqlite+pysqlite:///{Paths().app_db_path}",
        echo=False,
        max_overflow=20,
        pool_size=10,
    )

    create_all_tables()
    make_favorites_per_user()
