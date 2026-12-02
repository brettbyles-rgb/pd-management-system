"""Restricted PostgreSQL connection for authenticated catalogue administration."""
import os
import re
from contextlib import contextmanager
from fastapi import HTTPException
from .database import connect_database, PostgresConnection


def enabled(settings):
    return bool(settings.database_url and os.environ.get('PD_CATALOGUE_ADMIN_DATABASE_URL'))


def write_request(request):
    path = request.url.path
    if request.method == 'PUT':
        return path == '/api/classifications'
    return request.method == 'POST' and (
        path in {'/api/imports/preview','/api/imports/apply'}
        or re.fullmatch(r'/api/catalogue/\d+/(?:reference|status)',path)
        or re.fullmatch(r'/api/pds/\d+/(?:preparation|assign-mappings)',path)
    )


class ManagedTransaction(PostgresConnection):
    """Model functions may nest connection contexts within the request transaction."""
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False


@contextmanager
def writer(settings, local):
    if not settings.database_url:
        with local(settings) as c:
            yield c
        return
    if not enabled(settings):
        raise HTTPException(503,'Hosted catalogue administration is not configured.')
    conn = connect_database(settings.database_path,os.environ['PD_CATALOGUE_ADMIN_DATABASE_URL'])
    try:
        if conn.execute('SELECT current_user AS name').fetchone()['name'] != 'pd_catalogue_manager':
            raise HTTPException(503,'A restricted catalogue writer is required.')
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('pd-catalogue-administration'))")
        yield ManagedTransaction(conn._connection)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
