"""Durable scheduled result delivery. OAuth secrets are supplied by the server environment."""
import datetime as dt
import json
import os
import time
import urllib.parse
import urllib.request
import uuid
from zoneinfo import ZoneInfo

KEYS = ('GOOGLE_DRIVE_CLIENT_ID', 'GOOGLE_DRIVE_CLIENT_SECRET',
        'GOOGLE_DRIVE_REFRESH_TOKEN', 'GOOGLE_DRIVE_FOLDER_ID')


def configured():
    return all(os.environ.get(k) for k in KEYS)


def filename(meta):
    stamp = dt.datetime.fromisoformat(meta['started_utc']).astimezone(ZoneInfo('America/Los_Angeles'))
    return f"{meta['strategy']}, {stamp:%d-%b-%Y %H-%M-%S %Z}.csv"


def save(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value), encoding='utf-8')
    temp.replace(path)


def request(url, token=None, data=None, method=None, content_type='application/json'):
    headers = {'Content-Type': content_type}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def deliver(folder, meta, state):
    payload = urllib.parse.urlencode(dict(client_id=os.environ[KEYS[0]],
        client_secret=os.environ[KEYS[1]], refresh_token=os.environ[KEYS[2]],
        grant_type='refresh_token')).encode()
    token = request('https://oauth2.googleapis.com/token', data=payload,
                    content_type='application/x-www-form-urlencoded')['access_token']
    # Persist a generated ID before upload, so retries after ambiguous network failures cannot duplicate files.
    if not state.get('file_id'):
        state['file_id'] = request('https://www.googleapis.com/drive/v3/files/generateIds?count=1&space=drive', token)['ids'][0]
        save(folder / 'drive_delivery.json', state)
    from urllib.error import HTTPError
    try:
        request('https://www.googleapis.com/drive/v3/files/' + state['file_id'] + '?fields=id', token)
        return
    except HTTPError as err:
        if err.code != 404:
            raise
    boundary = uuid.uuid4().hex
    info = dict(id=state['file_id'], name=filename(meta), parents=[os.environ[KEYS[3]]])
    body = (f'--{boundary}\r\nContent-Type: application/json\r\n\r\n'.encode()
            + json.dumps(info).encode() + f'\r\n--{boundary}\r\nContent-Type: text/csv\r\n\r\n'.encode()
            + (folder / 'signals.csv').read_bytes() + f'\r\n--{boundary}--\r\n'.encode())
    request('https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id',
            token, body, content_type='multipart/related; boundary=' + boundary)


def process(results, log):
    if not configured():
        return
    for path in sorted(results.glob('*/drive_delivery.json')):
        state = {}
        try:
            state = json.loads(path.read_text())
            if state.get('status') == 'sent' or state.get('retry_at', 0) > time.time():
                continue
            meta = json.loads((path.parent / 'meta.json').read_text())
            if meta.get('reason') != 'scheduled' or meta.get('status') != 'ok':
                continue
            deliver(path.parent, meta, state)
            state.update(status='sent', filename=filename(meta), sent_utc=dt.datetime.now(dt.timezone.utc).isoformat())
            save(path, state)
        except Exception:
            # Provider errors may contain credentials. Do not log exception bodies.
            state.update(status='retrying', retry_at=time.time() + 300)
            save(path, state)
            log('Google Drive delivery failed; will retry in five minutes. Results remain saved locally.')
        break  # bound work per polling cycle


def run_loop(results, stop, log):
    if not configured():
        log('Google Drive exports awaiting authorization; scheduled results remain queued locally.')
    while not stop.is_set():
        try:
            process(results, log)
        except Exception:
            log('Google Drive delivery queue could not be read; will retry.')
        stop.wait(15)
