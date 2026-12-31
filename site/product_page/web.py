"""One HTTP request on a connection of its own. Redirects are never followed."""
from dataclasses import dataclass
import http.client
import json
import socket
import time
from urllib.parse import urlsplit

from . import REPOSITORY, Problem

# Cloudflare refuses Python's default name.
AGENT = f'quickstop-product-page/1 (+{REPOSITORY})'
MAX_ANSWER = 8 << 20
PUBLIC_DNS = 'https://1.1.1.1/dns-query'


class NoAnswer(Problem):
    """No complete HTTP answer came back."""


class NoSuchHost(NoAnswer):
    """This computer doesn't know the name."""


@dataclass
class Answer:
    status: int
    headers: http.client.HTTPMessage
    body: bytes


def request(method, url, headers=None, body=None, timeout=30, connect_to=None):
    """Send one request. connect_to replaces the name's address; the certificate must still be the name's."""
    parts = urlsplit(url)
    kind = {'https': http.client.HTTPSConnection, 'http': http.client.HTTPConnection}[parts.scheme]
    connection = kind(parts.hostname, parts.port, timeout=timeout)
    if connect_to:
        connection._create_connection = lambda address, *args, **kwargs: socket.create_connection((connect_to, address[1]), *args, **kwargs)
    until = time.monotonic() + timeout
    try:
        connection.request(method, parts.path + (f'?{parts.query}' if parts.query else ''), body,
                           {'User-Agent': AGENT, 'Connection': 'close', **(headers or {})})
        response, body = connection.getresponse(), b''
        while chunk := response.read(1 << 16):
            body += chunk
            if len(body) > MAX_ANSWER or time.monotonic() > until:
                raise NoAnswer('the answer was too large or too slow')
        if response.length:
            raise NoAnswer('the answer was cut off')
        return Answer(response.status, response.headers, body)
    except socket.gaierror as exc:
        raise NoSuchHost('no such host') from exc
    except (OSError, http.client.HTTPException) as exc:
        raise NoAnswer(f'no answer ({type(exc).__name__})') from exc
    finally:
        connection.close()


def public_addresses(name, server=PUBLIC_DNS):
    """The name's addresses in public DNS; empty while it has none.

    Asking this computer too early makes it remember that the name doesn't exist, for up to half an hour.
    """
    answer = request('GET', f'{server}?name={name}&type=A', {'Accept': 'application/dns-json'})
    try:
        found = json.loads(answer.body)
        if answer.status != 200 or found['Status'] not in (0, 3):
            raise ValueError
        return [record['data'] for record in found.get('Answer', []) if record['type'] == 1]
    except (ValueError, KeyError, TypeError) as exc:
        raise NoAnswer('public DNS gave an unexpected answer') from exc
