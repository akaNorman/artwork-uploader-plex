"""The socket answers the web UI's own page and nobody else's.

Every UI action runs over the socket, and load_config sends back the Plex token, the OIDC client
secret and the webhook token. A socket that accepts any Origin lets a page on another site open it
with the operator's cookies and read all of that, or save a config of its own. These tests send
the Engine.IO polling handshake the way a browser would, through the Flask test client, so the
origin check that runs is the one the real server runs.
"""

import pytest

import core.globals as app_globals
from web_routes import origin_of_external_url

HANDSHAKE = "/socket.io/?EIO=4&transport=polling"


def handshake(web_harness, origin):
    return web_harness.http_client().get(HANDSHAKE, headers={"Origin": origin})


@pytest.mark.unit
def test_a_handshake_from_another_site_is_refused(web_harness):
    response = handshake(web_harness, "http://evil.example")

    assert response.status_code == 400
    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.unit
def test_an_opaque_origin_is_refused(web_harness):
    """A sandboxed iframe or a file:// page sends the literal Origin null."""
    assert handshake(web_harness, "null").status_code == 400


@pytest.mark.unit
def test_a_handshake_with_no_origin_is_accepted_without_cors_headers(web_harness):
    """A same origin polling GET carries no Origin, and nor does a client outside a browser."""
    response = web_harness.http_client().get(HANDSHAKE)

    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.unit
def test_a_handshake_from_the_apps_own_host_is_accepted(web_harness):
    response = handshake(web_harness, "http://localhost")

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "http://localhost"


@pytest.mark.unit
def test_a_handshake_through_a_reverse_proxy_is_accepted_without_an_external_url(web_harness):
    response = web_harness.http_client().get(HANDSHAKE, headers={
        "Origin": "https://artwork.lan",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "artwork.lan",
    })

    assert response.status_code == 200


@pytest.mark.unit
def test_a_handshake_from_the_external_url_is_accepted(web_harness):
    web_harness.config.external_url = "https://artwork.example.com/"

    response = handshake(web_harness, "https://artwork.example.com")

    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "https://artwork.example.com"


@pytest.mark.unit
def test_the_external_url_matches_whatever_its_case(web_harness):
    web_harness.config.external_url = "https://Artwork.Example.com"

    assert handshake(web_harness, "https://artwork.example.com").status_code == 200


@pytest.mark.unit
def test_the_origin_check_holds_before_a_config_is_loaded(web_harness, monkeypatch):
    monkeypatch.setattr(app_globals, "config", None)

    assert handshake(web_harness, "http://localhost").status_code == 200
    assert handshake(web_harness, "http://evil.example").status_code == 400


@pytest.mark.unit
def test_the_apps_own_host_still_connects_when_an_external_url_is_set(web_harness):
    """Somebody behind a reverse proxy still opens the app by its LAN address now and then."""
    web_harness.config.external_url = "https://artwork.example.com"

    assert handshake(web_harness, "http://localhost").status_code == 200


@pytest.mark.unit
def test_a_page_on_a_sibling_of_the_external_url_is_refused(web_harness):
    web_harness.config.external_url = "https://artwork.example.com"

    assert handshake(web_harness, "https://evil.example.com").status_code == 400


@pytest.mark.unit
def test_the_session_cookie_is_set_same_site_lax(web_harness):
    http_client = web_harness.http_client()
    with http_client.session_transaction() as flask_session:
        flask_session["authenticated"] = True

    assert web_harness.app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert http_client.get_cookie("session").same_site == "Lax"


@pytest.mark.unit
def test_load_config_answers_only_the_socket_that_asked(web_harness):
    asking = web_harness.socket_client()
    watching = web_harness.socket_client()

    asking.emit("load_config", {"instance_id": "abc"})

    assert [message for message in asking.get_received() if message["name"] == "load_config"]
    assert not [message for message in watching.get_received() if message["name"] == "load_config"]


@pytest.mark.unit
def test_a_malformed_external_url_does_not_shut_the_app_out(web_harness):
    """save_config does not validate external_url, and the settings page that would fix a bad
       value runs over this socket. So a value urlsplit cannot parse must not break the check."""
    web_harness.config.external_url = "https://[artwork.example.com"

    assert handshake(web_harness, "http://localhost").status_code == 200
    assert handshake(web_harness, "http://evil.example").status_code == 400


@pytest.mark.unit
def test_an_external_url_that_is_not_a_string_does_not_shut_the_app_out(web_harness):
    """The settings page writes a string, but a hand edited config can hold a number or a list."""
    for external_url in (443, ["https://artwork.example.com"]):
        web_harness.config.external_url = external_url

        assert handshake(web_harness, "http://localhost").status_code == 200
        assert handshake(web_harness, "http://evil.example").status_code == 400


@pytest.mark.unit
@pytest.mark.parametrize("external_url", [443, ["https://artwork.example.com"]])
def test_an_external_url_that_is_not_a_string_has_no_origin(external_url):
    """Only a hand edited config holds a value that is not a string, but urlsplit raises on it."""
    assert origin_of_external_url(external_url) is None


@pytest.mark.unit
@pytest.mark.parametrize("external_url, origin", [
    ("https://artwork.example.com:443", "https://artwork.example.com"),
    ("http://artwork.example.com:80/", "http://artwork.example.com"),
])
def test_an_external_url_that_states_the_default_port_matches_the_browser_origin(web_harness, external_url, origin):
    """A browser leaves the default port out of the Origin it sends."""
    web_harness.config.external_url = external_url

    assert handshake(web_harness, origin).status_code == 200


@pytest.mark.unit
def test_an_external_url_on_another_port_still_needs_that_port(web_harness):
    web_harness.config.external_url = "https://artwork.example.com:8443"

    assert handshake(web_harness, "https://artwork.example.com:8443").status_code == 200
    assert handshake(web_harness, "https://artwork.example.com").status_code == 400
