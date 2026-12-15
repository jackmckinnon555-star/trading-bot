"""FastAPI dependency providers — pull singletons off app.state.

We type the connection as Starlette's HTTPConnection (the common parent of
both Request and WebSocket) so each dep works for HTTP routes AND the /ws
endpoint without duplication.
"""
from starlette.requests import HTTPConnection

from app.config import Settings


def get_settings(conn: HTTPConnection) -> Settings:
    return conn.app.state.settings


def get_db(conn: HTTPConnection):
    return conn.app.state.db


def get_engine(conn: HTTPConnection):
    return conn.app.state.engine


def get_broadcaster(conn: HTTPConnection):
    return conn.app.state.broadcaster


def get_market_data(conn: HTTPConnection):
    return conn.app.state.market_data


def get_write_queue(conn: HTTPConnection):
    return conn.app.state.write_queue
