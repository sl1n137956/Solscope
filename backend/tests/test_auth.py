import os
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.sql import Identifier, SQL

from app import main
from app.auth import assert_startup, hash_password, verify_password
from app.db import Database
from app.settings import settings


PASSWORD = 'correct horse battery'
PASSWORD_HASH = hash_password(PASSWORD)


@pytest.fixture
def database():
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to exercise auth against Postgres.')
    schema = f'test_auth_{uuid4().hex}'
    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(SQL('CREATE SCHEMA {}').format(Identifier(schema)))
        try:
            yield Database(make_conninfo(url, options=f'-csearch_path={schema}'))
        finally:
            connection.execute(SQL('DROP SCHEMA {} CASCADE').format(Identifier(schema)))


@pytest.fixture
def client(database):
    previous = {
        name: getattr(settings, name) for name in (
            'admin_user', 'admin_password_hash', 'bind_host', 'database_url',
            'login_max_failures', 'login_window_seconds', 'session_ttl_hours', 'cookie_secure',
        )
    }
    previous_db = main.db
    settings.admin_user = 'admin'
    settings.admin_password_hash = PASSWORD_HASH
    settings.bind_host = '127.0.0.1'
    settings.database_url = database.url
    settings.login_max_failures = 3
    settings.login_window_seconds = 900
    settings.session_ttl_hours = 12
    settings.cookie_secure = 'auto'
    main.db = Database(database.url)
    try:
        with TestClient(main.app) as test_client:
            yield test_client
    finally:
        for name, value in previous.items():
            setattr(settings, name, value)
        main.db = previous_db


def _headers(token: str, origin: str = 'http://testserver') -> dict[str, str]:
    return {'Origin': origin, 'X-CSRF-Token': token}


def test_password_hash_and_bind_policy():
    assert verify_password(PASSWORD, PASSWORD_HASH)
    assert not verify_password('wrong password!!', PASSWORD_HASH)
    blank = SimpleNamespace(admin_user='', admin_password_hash='', bind_host='127.0.0.1')
    assert_startup(blank, argv=['uvicorn', '--host', '127.0.0.1'])
    assert_startup(SimpleNamespace(admin_user='', admin_password_hash='', bind_host='::1'), argv=['serve'])
    assert_startup(SimpleNamespace(admin_user='', admin_password_hash='', bind_host='localhost'), argv=['serve'])
    with pytest.raises(SystemExit, match='not loopback'):
        assert_startup(blank, argv=['uvicorn', '--host', '0.0.0.0'])
    with pytest.raises(SystemExit, match='not loopback'):
        assert_startup(SimpleNamespace(admin_user='', admin_password_hash='', bind_host='0.0.0.0'), argv=['serve'])
    with pytest.raises(SystemExit, match='ADMIN_PASSWORD_HASH'):
        assert_startup(SimpleNamespace(admin_user='admin', admin_password_hash='nope', bind_host='127.0.0.1'), argv=['serve'])
    enabled = SimpleNamespace(admin_user='admin', admin_password_hash=PASSWORD_HASH, bind_host='0.0.0.0')
    assert_startup(enabled, argv=['uvicorn', '--host=0.0.0.0'])


def test_loopback_without_credentials_leaves_the_api_open(database):
    previous = (settings.admin_user, settings.admin_password_hash, settings.bind_host, settings.database_url)
    previous_db = main.db
    settings.admin_user = ''
    settings.admin_password_hash = ''
    settings.bind_host = '127.0.0.1'
    settings.database_url = database.url
    main.db = Database(database.url)
    try:
        with TestClient(main.app) as test_client:
            assert test_client.get('/api/health').json()['status'] == 'ok'
            assert test_client.get('/api/session').json()['auth_required'] is False
            assert test_client.get('/api/tokens').status_code == 200
            assert test_client.post('/api/backtests', json={'strategy_id': 'missing', 'confirm_test': True}).status_code == 404
    finally:
        settings.admin_user, settings.admin_password_hash, settings.bind_host, settings.database_url = previous
        main.db = previous_db


def test_session_requires_csrf_on_state_changes_and_logout(client):
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/tokens').status_code == 401
    assert client.get('/docs').status_code == 401
    assert client.get('/openapi.json').status_code == 401
    anonymous = client.get('/api/session')
    body = anonymous.json()
    assert body['auth_required'] is True and body['authenticated'] is False
    assert client.cookies.get('solscope_csrf') == body['csrf_token']
    missing = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD})
    assert missing.status_code == 403
    foreign = client.post(
        '/api/login', json={'username': 'admin', 'password': PASSWORD},
        headers=_headers(body['csrf_token'], 'http://evil.example'),
    )
    assert foreign.status_code == 403
    wrong = client.post(
        '/api/login', json={'username': 'admin', 'password': 'not-the-password'},
        headers=_headers(body['csrf_token']),
    )
    assert wrong.status_code == 401
    signed_in = client.post(
        '/api/login', json={'username': 'admin', 'password': PASSWORD}, headers=_headers(body['csrf_token']),
    )
    assert signed_in.status_code == 200
    csrf = signed_in.json()['csrf_token']
    cookies = signed_in.headers.get_list('set-cookie')
    assert any('solscope_session=' in cookie and 'HttpOnly' in cookie for cookie in cookies)
    assert all('Secure' not in cookie for cookie in cookies)
    assert client.get('/api/tokens').status_code == 200
    assert client.post('/api/models/approve', json={}).status_code == 403
    approved = client.post('/api/models/approve', json={}, headers=_headers(csrf))
    assert approved.status_code == 400
    backtest = client.post(
        '/api/backtests', json={'strategy_id': 'missing', 'confirm_test': True}, headers=_headers(csrf),
    )
    assert backtest.status_code == 404
    assert client.post('/api/models/rollback', json={}, headers=_headers(csrf)).status_code == 409
    logged_out = client.post('/api/logout', headers=_headers(csrf))
    assert logged_out.status_code == 200
    assert client.get('/api/tokens').status_code == 401
    assert client.get('/api/health').status_code == 200


def test_login_rate_limit_blocks_the_next_attempt(client):
    token = client.get('/api/session').json()['csrf_token']
    for _ in range(3):
        failed = client.post(
            '/api/login', json={'username': 'admin', 'password': 'still-wrong-pass'}, headers=_headers(token),
        )
        assert failed.status_code == 401
    blocked = client.post('/api/login', json={'username': 'admin', 'password': PASSWORD}, headers=_headers(token))
    assert blocked.status_code == 429
    assert blocked.headers['retry-after'] == '900'
