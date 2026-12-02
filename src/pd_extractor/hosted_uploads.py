"""Restricted hosted ingestion; source bytes and extracted rows commit together."""
import base64
import binascii
import hashlib
import io
import os
import re
import tempfile
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException

from .database import connect_database, import_document
from .extractor import extract_document

MAX_BYTES = 20 * 1024 * 1024


def enabled(settings):
    return bool(settings.database_url and os.environ.get('PD_UPLOAD_DATABASE_URL'))


def is_upload_write(request):
    if request.method == 'POST' and request.url.path == '/api/import-pd':
        return True
    return bool(re.fullmatch(r'/api/(?:validation/)?pds/\d+/(?:draft|confirm|prepare-intelligence)', request.url.path)
                and request.method == ('PUT' if request.url.path.endswith('/draft') else 'POST'))


def connect(settings):
    url = os.environ.get('PD_UPLOAD_DATABASE_URL', '')
    if not enabled(settings):
        raise HTTPException(503, 'Hosted PD uploads are not configured.')
    connection = connect_database(Path('.'), url)
    try:
        if connection.execute('SELECT current_user AS role').fetchone()['role'] != 'pd_uploader':
            raise HTTPException(503, 'Hosted uploads require the restricted pd_uploader account.')
        return connection
    except Exception:
        connection.close()
        raise


def require_uploaded(connection, pd_id):
    if not connection.execute('SELECT 1 FROM pd_source_documents WHERE position_description_id=?', (pd_id,)).fetchone():
        raise HTTPException(403, 'This write path is limited to PDs added through hosted upload.')


def decode_document(payload):
    if not isinstance(payload, dict):
        raise ValueError('Invalid upload request.')
    filename = payload.get('filename')
    if not isinstance(filename, str) or not filename.lower().endswith('.docx'):
        raise ValueError('Choose a Word .docx file.')
    filename = filename.replace('\\', '/').split('/')[-1]
    if len(filename) > 180 or any(ord(c) < 32 for c in filename):
        raise ValueError('Use a shorter document filename without control characters.')
    encoded = payload.get('content_base64')
    if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError('Choose a document no larger than 20 MB.')
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError('Invalid document encoding.') from error
    if not content or len(content) > MAX_BYTES:
        raise ValueError('Choose a document no larger than 20 MB.')
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if 'word/document.xml' not in archive.namelist():
                raise ValueError('The file is not a Word document.')
            if len(archive.infolist()) > 5000 or sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError('The expanded document is too large.')
    except zipfile.BadZipFile as error:
        raise ValueError('The file is not a valid Word document.') from error
    return filename, content


def upload(settings, payload, actor):
    filename, content = decode_document(payload)
    with tempfile.TemporaryDirectory(prefix='pd-upload-') as folder:
        path = Path(folder) / filename
        path.write_bytes(content)
        try:
            extracted = extract_document(path)
        except Exception as error:
            raise ValueError('Could not extract this Word document.') from error
    number = str(extracted.get('role_description_fields', {}).get('position_description_no') or '').strip()
    if not re.fullmatch(r'[0-9]{5}-[0-9]{2}', number):
        raise ValueError('The Word document must contain a full PD number (XXXXX-XX).')
    with connect(settings) as connection:
        # Serialize duplicate checks and insertion; never replace an existing PD.
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('hosted-pd-upload'))")
        duplicate = connection.execute('SELECT id FROM position_descriptions WHERE UPPER(TRIM(position_description_no))=UPPER(?) OR source_filename=?', (number, filename)).fetchone()
        if duplicate:
            raise HTTPException(409, f'This PD number or filename already exists (record {duplicate["id"]}). Open the existing record.')
        pd_id = import_document(connection, extracted)
        connection.execute("UPDATE position_descriptions SET role_id=?,record_status='draft' WHERE id=?", (str(uuid.uuid4()), pd_id))
        connection.execute('INSERT INTO pd_source_documents(position_description_id,filename,content,sha256,uploaded_by) VALUES(?,?,?,?,?)',
                           (pd_id, filename, content, hashlib.sha256(content).hexdigest(), actor))
        connection.execute("INSERT INTO validation_events(position_description_id,event_type,event_details) VALUES(?,'Hosted upload',?)", (pd_id, actor))
    return {'ok': True, 'position_description_id': pd_id, 'role_title': extracted['pd_record']['role_title'],
            'validation_url': f'/validation?pd={pd_id}'}
