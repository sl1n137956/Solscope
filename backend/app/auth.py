"""Single-admin session auth for a self-hosted paper workspace.

No external identity provider. The password hash lives in the environment.
Loopback binds may run without credentials; any other bind must have them.
"""

from datetime import timedelta
import hashlib
import hmac
import ipaddress
import re
import secrets
import sys
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.responses import JSONResponse

SESSION_COOKIE = 'solscope_session'
CSRF_COOKIE = 'solscope_csrf'
CSRF_HEADER = 'x-csrf-token'
_TOKEN = re.compile(r'^[A-Za-z0-9_-]{32,128}$')
_SCRYPT_N = 2 ** 15
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_MAXMEM = 128 * 1024 * 1024
_ALLOWED_N = {2 ** 14, 2 ** 15, 2 ** 16}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS admin_sessions (
    token_hash text PRIMARY KEY,
    csrf_token text NOT NULL,
    username text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS admin_sessions_expires_idx ON admin_sessions (expires_at);
CREATE TABLE IF NOT EXISTS login_attempts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_ip text NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    succeeded boolean NOT NULL
);
CREATE INDEX IF NOT EXISTS login_attempts_ip_idx ON login_attempts (client_ip, attempted_at DESC);
'''


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError('Password must be at least 12 characters.')
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32, maxmem=_SCRYPT_MAXMEM,
    )
    return f'scrypt:{_SCRYPT_N}:{_SCRYPT_R}:{_SCRYPT_P}:{salt.hex()}:{digest.hex()}'


def password_hash_valid(stored: str) -> bool:
    try:
        algo, n, r, p, salt_hex, digest_hex = stored.split(':')
        salt = bytes.fromhex(salt_hex)
        digest = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    return (
        algo == 'scrypt' and int(n) in _ALLOWED_N and int(r) == 8 and int(p) == 1
        and 8 <= len(salt) <= 64 and len(digest) == 32
    )


def verify_password(password: str, stored: str) -> bool:
    if not password_hash_valid(stored):
        return False
    _, n, r, p, salt_hex, digest_hex = stored.split(':')
    digest = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt_hex), n=int(n), r=int(r), p=int(p),
        dklen=32, maxmem=_SCRYPT_MAXMEM,
    )
    return hmac.compare_digest(digest, bytes.fromhex(digest_hex))


def is_loopback(host: str) -> bool:
    value = host.strip().lower()
    if value.startswith('[') and value.endswith(']'):
        value = value[1:-1]
    if '%' in value:
        value = value.split('%', 1)[0]
    if value == 'localhost':
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def bind_targets(argv: list[str], configured: str) -> list[str]:
    found: list[str] = []
    for index, arg in enumerate(argv):
        if arg == '--host' and index + 1 < len(argv):
            found.append(argv[index + 1])
        elif arg.startswith('--host='):
            found.append(arg.split('=', 1)[1])
    found.append(configured)
    return found


def credential_state(settings) -> Literal['disabled', 'enabled', 'invalid']:
    user = settings.admin_user.strip()
    stored = settings.admin_password_hash.strip()
    if not user and not stored:
        return 'disabled'
    if not user or not stored or not password_hash_valid(stored):
        return 'invalid'
    return 'enabled'


def auth_required(settings) -> bool:
    return credential_state(settings) == 'enabled'


def assert_startup(settings, argv: list[str] | None = None) -> None:
    state = credential_state(settings)
    targets = bind_targets(list(sys.argv if argv is None else argv), settings.bind_host)
    if state == 'invalid':
        raise SystemExit(
            'ADMIN_USER and ADMIN_PASSWORD_HASH must both be set, and the hash must be a scrypt hash '
            'from `python -m app.cli hash-password`.',
        )
    if state == 'disabled' and any(not is_loopback(host) for host in targets):
        raise SystemExit(
            'Refusing to start without ADMIN_USER and ADMIN_PASSWORD_HASH while the bind address '
            f'({", ".join(targets)}) is not loopback.',
        )


def initialize(db) -> None:
    with db.connect() as connection:
        connection.execute('SELECT pg_advisory_xact_lock(3043094)')
        connection.execute(SCHEMA)


def client_ip(request) -> str:
    host = request.client.host if request.client else 'unknown'
    return host[:64]


def cookie_secure(request, settings) -> bool:
    if settings.cookie_secure == 'always':
        return True
    if settings.cookie_secure == 'never':
        return False
    client = client_ip(request)
    if is_loopback(client):
        forwarded = request.headers.get('x-forwarded-proto', '')
        if forwarded:
            return forwarded.split(',')[0].strip().lower() == 'https'
    return request.url.scheme == 'https'


def _cookie_kwargs(request, settings, *, http_only: bool) -> dict:
    return {
        'path': '/',
        'httponly': http_only,
        'secure': cookie_secure(request, settings),
        'samesite': 'lax',
    }


def _set_cookie(response, request, settings, name: str, value: str, *, http_only: bool, max_age: int | None):
    response.set_cookie(name, value, max_age=max_age, **_cookie_kwargs(request, settings, http_only=http_only))


def _clear_cookie(response, request, settings, name: str, *, http_only: bool):
    response.delete_cookie(name, **_cookie_kwargs(request, settings, http_only=http_only))


def _session_max_age(settings) -> int:
    return int(timedelta(hours=settings.session_ttl_hours).total_seconds())


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def read_session(db, request) -> dict | None:
    token = request.cookies.get(SESSION_COOKIE, '')
    if not _TOKEN.fullmatch(token):
        return None
    with db.connect() as connection:
        row = connection.execute(
            '''SELECT username, csrf_token, expires_at FROM admin_sessions
               WHERE token_hash = %s AND expires_at > clock_timestamp()''',
            (_token_hash(token),),
        ).fetchone()
    return row


def _anonymous_csrf(request) -> str:
    current = request.cookies.get(CSRF_COOKIE, '')
    if _TOKEN.fullmatch(current):
        return current
    return secrets.token_urlsafe(32)


def session_payload(db, request, response, settings) -> dict:
    if not auth_required(settings):
        return {'auth_required': False, 'authenticated': True, 'csrf_token': None, 'username': None}
    session = read_session(db, request)
    if session is not None:
        _set_cookie(
            response, request, settings, CSRF_COOKIE, session['csrf_token'],
            http_only=True, max_age=_session_max_age(settings),
        )
        return {
            'auth_required': True, 'authenticated': True, 'csrf_token': session['csrf_token'],
            'username': session['username'],
        }
    csrf = _anonymous_csrf(request)
    _set_cookie(response, request, settings, CSRF_COOKIE, csrf, http_only=True, max_age=None)
    return {'auth_required': True, 'authenticated': False, 'csrf_token': csrf, 'username': None}


def _purge_attempts(connection):
    connection.execute("DELETE FROM login_attempts WHERE attempted_at < clock_timestamp() - interval '2 days'")


def login_is_limited(db, ip: str, settings) -> bool:
    with db.connect() as connection:
        _purge_attempts(connection)
        count = connection.execute(
            '''SELECT count(*) AS n FROM login_attempts
               WHERE client_ip = %s AND NOT succeeded
                 AND attempted_at > clock_timestamp() - make_interval(secs => %s)''',
            (ip, settings.login_window_seconds),
        ).fetchone()['n']
    return count >= settings.login_max_failures


def _record_attempt(db, ip: str, succeeded: bool) -> None:
    with db.connect() as connection:
        if succeeded:
            connection.execute('DELETE FROM login_attempts WHERE client_ip = %s AND NOT succeeded', (ip,))
        connection.execute(
            'INSERT INTO login_attempts (client_ip, succeeded) VALUES (%s, %s)', (ip, succeeded),
        )


def credentials_match(username: str, password: str, settings) -> bool:
    configured = settings.admin_user.strip()
    user_ok = hmac.compare_digest(username, configured) if len(username) == len(configured) else False
    password_ok = verify_password(password, settings.admin_password_hash.strip())
    return bool(user_ok and password_ok)


def origin_allowed(request, settings) -> bool:
    origin = request.headers.get('origin')
    if not origin:
        referer = request.headers.get('referer')
        if not referer:
            return is_loopback(client_ip(request))
        origin = referer
    host = urlsplit(origin).netloc.lower()
    if not host:
        return False
    allowed = {request.headers.get('host', '').lower()}
    if settings.public_origin.strip():
        allowed.add(urlsplit(settings.public_origin.strip()).netloc.lower())
    if is_loopback(client_ip(request)):
        forwarded = request.headers.get('x-forwarded-host', '')
        if forwarded:
            allowed.add(forwarded.split(',')[0].strip().lower())
    return host in allowed


def _same(left: str, right: str) -> bool:
    if not left or not right or len(left) != len(right):
        return False
    return hmac.compare_digest(left, right)


def csrf_valid(request, expected: str) -> bool:
    header = request.headers.get(CSRF_HEADER, '')
    cookie = request.cookies.get(CSRF_COOKIE, '')
    return _same(header, expected) and _same(header, cookie)


def is_public(request) -> bool:
    path = request.url.path
    if request.method == 'GET' and path in {'/api/health', '/api/session'}:
        return True
    return request.method == 'POST' and path == '/api/login'


def login(db, request, response, settings, username: str, password: str) -> dict:
    if not auth_required(settings):
        raise HTTPException(404, 'Sign-in is not enabled.')
    if not origin_allowed(request, settings) or not csrf_valid(request, request.cookies.get(CSRF_COOKIE, '')):
        raise HTTPException(403, 'CSRF token missing or invalid.')
    ip = client_ip(request)
    if login_is_limited(db, ip, settings):
        raise HTTPException(429, 'Too many sign-in attempts. Try again later.', headers={
            'Retry-After': str(settings.login_window_seconds),
        })
    if not credentials_match(username, password, settings):
        _record_attempt(db, ip, False)
        raise HTTPException(401, 'Invalid username or password.')
    _record_attempt(db, ip, True)
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    with db.connect() as connection:
        connection.execute('DELETE FROM admin_sessions WHERE expires_at <= clock_timestamp()')
        connection.execute(
            '''INSERT INTO admin_sessions (token_hash, csrf_token, username, expires_at)
               VALUES (%s, %s, %s, clock_timestamp() + make_interval(hours => %s))''',
            (_token_hash(token), csrf, settings.admin_user.strip(), settings.session_ttl_hours),
        )
    max_age = _session_max_age(settings)
    _set_cookie(response, request, settings, SESSION_COOKIE, token, http_only=True, max_age=max_age)
    _set_cookie(response, request, settings, CSRF_COOKIE, csrf, http_only=True, max_age=max_age)
    return {'auth_required': True, 'authenticated': True, 'csrf_token': csrf, 'username': settings.admin_user.strip()}


def logout(db, request, response, settings) -> None:
    if not auth_required(settings):
        raise HTTPException(404, 'Sign-in is not enabled.')
    token = request.cookies.get(SESSION_COOKIE, '')
    if _TOKEN.fullmatch(token):
        with db.connect() as connection:
            connection.execute('DELETE FROM admin_sessions WHERE token_hash = %s', (_token_hash(token),))
    _clear_cookie(response, request, settings, SESSION_COOKIE, http_only=True)
    _clear_cookie(response, request, settings, CSRF_COOKIE, http_only=True)


async def enforce(request, call_next, db, settings):
    if not auth_required(settings):
        return await call_next(request)
    if is_public(request):
        return await call_next(request)
    session = read_session(db, request)
    if session is None:
        return JSONResponse({'detail': 'Sign in required.'}, status_code=401)
    if request.method.upper() in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        if not origin_allowed(request, settings) or not csrf_valid(request, session['csrf_token']):
            return JSONResponse({'detail': 'CSRF token missing or invalid.'}, status_code=403)
    request.state.admin_session = session
    return await call_next(request)
