"""An external_url that is not a string falls back to the callback URL Flask builds.

The settings page writes a string, but a hand edited config can hold a number or a list there,
and the OIDC login, callback and logout all build their redirect URI from it.
"""

import pytest

import web_routes
from web_routes import get_oidc_redirect_uri

NOT_A_STRING = [443, ["https://artwork.example.com"]]


@pytest.mark.unit
@pytest.mark.parametrize("external_url", NOT_A_STRING)
def test_an_external_url_that_is_not_a_string_falls_back_to_the_flask_callback_url(web_harness, external_url):
    web_harness.config.external_url = external_url

    with web_harness.app.test_request_context():
        assert get_oidc_redirect_uri(web_harness.config) == "http://localhost/login/oidc/callback"


DISCOVERY = {
    "authorization_endpoint": "https://idp.example/authorize",
    "token_endpoint": "https://idp.example/token",
    "userinfo_endpoint": "https://idp.example/userinfo",
    "end_session_endpoint": "https://idp.example/logout",
}


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _StubOAuthSession:
    """Stands in for OAuth2Session with a provider that accepts every login."""

    def __init__(self, **kwargs):
        self.token = {"id_token": "an-id-token"}

    def get(self, url, **kwargs):
        return _Response({"preferred_username": "tester"} if url.endswith("/userinfo") else DISCOVERY)

    def authorization_url(self, endpoint):
        return f"{endpoint}?client_id=test", "a-state"

    def fetch_token(self, **kwargs):
        return self.token


@pytest.fixture(params=NOT_A_STRING)
def oidc_harness_with_external_url_not_a_string(request, web_harness, monkeypatch):
    web_harness.config.oidc_enabled = True
    web_harness.config.oidc_issuer = "https://idp.example"
    web_harness.config.oidc_scopes = ["openid", "profile"]
    web_harness.config.oidc_client_id = "artwork-uploader"
    web_harness.config.oidc_client_secret = "a-secret"
    web_harness.config.external_url = request.param
    monkeypatch.setattr(web_routes, "OAuth2Session", _StubOAuthSession)
    monkeypatch.setattr(web_routes.requests, "get", lambda url, **kwargs: _Response(DISCOVERY))
    return web_harness


@pytest.mark.unit
def test_the_oidc_login_still_redirects_to_the_provider(oidc_harness_with_external_url_not_a_string):
    response = oidc_harness_with_external_url_not_a_string.http_client().post("/login", data={"oidc-login": "1"})

    assert response.status_code == 302
    assert response.location.startswith("https://idp.example/authorize")


@pytest.mark.unit
def test_the_oidc_callback_still_logs_the_user_in(oidc_harness_with_external_url_not_a_string):
    client = oidc_harness_with_external_url_not_a_string.http_client()
    with client.session_transaction() as flask_session:
        flask_session["oauth_state"] = "a-state"

    response = client.get("/login/oidc/callback?state=a-state&code=an-auth-code")

    assert response.status_code == 302
    assert response.location == "/"


@pytest.mark.unit
def test_an_oidc_logout_still_returns_to_the_login_page_through_the_provider(oidc_harness_with_external_url_not_a_string):
    client = oidc_harness_with_external_url_not_a_string.http_client()
    with client.session_transaction() as flask_session:
        flask_session["authenticated"] = True
        flask_session["auth_type"] = "oidc"

    response = client.get("/logout")

    assert response.status_code == 302
    assert response.location.startswith("https://idp.example/logout?")
    assert "post_logout_redirect_uri=http://localhost/login&" in response.location
