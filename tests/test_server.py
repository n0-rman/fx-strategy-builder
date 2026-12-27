"""The local server answers this computer only and serves nothing but the site."""
import http.client, threading
from functools import partial
from http.server import ThreadingHTTPServer

import pytest

import server


@pytest.fixture(scope="module")
def port():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.ROOT)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_port
    httpd.shutdown()
    httpd.server_close()


def ask(port, method, path, host=None, body=None, kind="application/json"):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest(method, path, skip_host=True)
    connection.putheader("Host", host or f"localhost:{port}")
    if body is not None:
        connection.putheader("Content-Type", kind)
        connection.putheader("Content-Length", str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    return response.status, response.read()


@pytest.mark.parametrize("path", [
    "/.git/config", "/.git/HEAD", "/data/", "/data/EURUSD_M30.csv", "/server.py", "/terminal/data.py", "/weights/",
    "/runs/terminal.db", "/cache/x",
    "/fonts/", "/fonts/../data/EURUSD_M30.csv", "/fonts/..%2f.git/config", "/vendor/%2e%2e/server.py", "/.env", "/Kronos/LICENSE",
])
def test_private_paths_are_not_served(port, path):
    assert ask(port, "GET", path)[0] == 404


@pytest.mark.parametrize("path", ["/", "/index.html", "/forecast.html", "/legal.html", "/vendor/LICENSE"])
def test_the_site_is_served(port, path):
    assert ask(port, "GET", path)[0] == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "localhost.evil.example", ""])
def test_other_host_names_are_refused(port, host):
    """DNS rebinding: a hostile site can point its own name at this computer, but it cannot change the Host header."""
    assert ask(port, "GET", "/", host=host or " ")[0] == 403
    assert ask(port, "POST", "/api/forecast", host=host or " ", body=b"{}")[0] == 403


@pytest.mark.parametrize("kind", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_types_another_site_can_send_are_refused(port, kind):
    status, reply = ask(port, "POST", "/api/forecast", body=b'{"candles": []}', kind=kind)
    assert status == 415 and b"JSON" in reply
