"""SQLAlchemy connection helpers; schema installation belongs to the harness."""
from sqlalchemy import text


def run(conn, sql, **params):
    return conn.execute(text(sql), params)


def one(conn, sql, **params):
    return run(conn, sql, **params).mappings().one_or_none()


def check_engine(engine):
    if engine.dialect.name != "mysql" or engine.echo or not engine.hide_parameters:
        raise ValueError("isolated MySQL engine with hidden parameters required")
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT VERSION()")).startswith("8.4."):
            raise ValueError("MySQL 8.4 required")
