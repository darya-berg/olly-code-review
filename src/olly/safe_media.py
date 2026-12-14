"""Bounded media reads: pinned public IPs, no ambient credentials or local-file escape."""
from __future__ import annotations

import http.client
import ipaddress
from pathlib import Path
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

from olly.config import BASE_DIR

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
LOCAL_MEDIA_ROOTS = (BASE_DIR / 'data/facebook/media', BASE_DIR / 'data/telegram_media', BASE_DIR / 'data/telegram/media')


def public_photo_url(url: str) -> bool:
    try:
        p = urlsplit(url)
        if p.scheme not in ('https', 'http') or not p.hostname or p.username or p.password:
            return False
        if p.port not in (None, 80, 443) or '%' in p.hostname:
            return False
        host = p.hostname.lower().rstrip('.')
        if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
            return False
        try:
            return _public_ip(host)
        except ValueError:
            return '.' in host
    except ValueError:
        return False


def _public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _resolve_public(host: str, port: int) -> str:
    addresses = [r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not addresses or not all(_public_ip(a) for a in addresses):
        raise ValueError('Non-public media address')
    return addresses[0]


class _PinnedConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: str, *, tls: bool):
        super().__init__(host, port, timeout=5)
        self.address = address
        self.tls = tls

    def connect(self):
        sock = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host) if self.tls else sock
        except BaseException:
            sock.close()
            raise


def read_public_image(url: str) -> bytes:
    deadline = time.monotonic() + 15
    for _ in range(4):
        if not public_photo_url(url):
            raise ValueError('Unsupported media URL')
        parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        address = _resolve_public(parsed.hostname, port)
        conn = _PinnedConnection(parsed.hostname, port, address, tls=parsed.scheme == 'https')
        try:
            path = parsed.path or '/'
            if parsed.query:
                path += '?' + parsed.query
            conn.request('GET', path, headers={'User-Agent': 'OllyPhoto/1.0', 'Accept': 'image/jpeg,image/png,image/webp'})
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.getheader('Location', ''))
                continue
            if response.status != 200:
                raise ValueError('Media request failed')
            if int(response.getheader('Content-Length', '0')) > MAX_IMAGE_BYTES:
                raise ValueError('Media too large')
            chunks = []
            size = 0
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError('Media deadline exceeded')
                chunk = response.read1(min(65536, MAX_IMAGE_BYTES + 1 - size))
                if not chunk:
                    return b''.join(chunks)
                size += len(chunk)
                if size > MAX_IMAGE_BYTES:
                    raise ValueError('Media too large')
                chunks.append(chunk)
        finally:
            conn.close()
    raise ValueError('Too many media redirects')


def read_local_image(value: str) -> bytes:
    path = Path(value).expanduser().resolve()
    if not any(path.is_relative_to(root.resolve()) for root in LOCAL_MEDIA_ROOTS):
        raise ValueError('Media outside permitted directories')
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError('Media too large')
    with path.open('rb') as source:
        data = source.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('Media too large')
    return data


def trusted_source_url(url: str, domain: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.hostname in (domain, 'www.' + domain)
                and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except ValueError:
        return False
