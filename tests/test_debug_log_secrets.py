"""The log holds no secret when an event sends the config, tests a notification channel or asks for
the login status, nor when an OIDC provider sends the browser back to the callback.

With debug on, get_auth_status still logs its payload.
"""

import copy

import pytest

import core.globals as app_globals
import web_routes

SECRETS = {
    "token": "plex-tok",
    "oidc_client_secret": "oidc-sec",
    "webhook_token": "hook-tok",
    "auth_password_hash": "pass-hash",
}
CHANNEL_URL = "discord://chan-key"
CALLBACK_URL = "https://artwork.example/login/oidc/callback"
ID_TOKEN_PARTS = ["id-header", "id-claims", "id-sign"]


@pytest.fixture
def debug_on(monkeypatch):
    monkeypatch.setattr(app_globals, "debug", True)


@pytest.mark.unit
def test_load_config_logs_the_event_without_any_secret(web_harness, debug_on, capsys):
    for setting, value in SECRETS.items():
        setattr(web_harness.config, setting, value)
    web_harness.config.apprise_urls = [{"url": CHANNEL_URL, "events": []}]
    client = web_harness.socket_client()

    client.emit("load_config", {"instance_id": "abc"})

    logged = capsys.readouterr().out
    assert "[load_config]" in logged, "debug logging printed nothing for the event"
    assert [value for value in [*SECRETS.values(), CHANNEL_URL] if value in logged] == []

    replies = [message for message in client.get_received() if message["name"] == "load_config"]
    sent = replies[0]["args"][0]["config"]
    assert {setting: sent[setting] for setting in SECRETS} == SECRETS
    assert sent["apprise_urls"][0]["url"] == CHANNEL_URL


class StubPlex:
    def reconnect(self, config):
        """The real one reconnects to the Plex server named in the saved config."""


@pytest.mark.unit
def test_save_config_logs_both_replies_without_any_secret(web_harness, debug_on, capsys, monkeypatch):
    for setting, value in SECRETS.items():
        setattr(web_harness.config, setting, value)
    web_harness.config.apprise_urls = [{"url": CHANNEL_URL, "events": []}]
    monkeypatch.setattr(type(web_harness.config), "save", lambda self: None, raising=False)
    monkeypatch.setattr(web_routes, "Config", lambda: copy.deepcopy(web_harness.config))
    monkeypatch.setattr(app_globals, "plex", StubPlex())
    # A save with the login off clears the stored password hash, so this one is logged in
    web_harness.config.auth_enabled = True
    http_client = web_harness.http_client()
    with http_client.session_transaction() as flask_session:
        flask_session.update(authenticated=True, auth_type="basic")
    client = web_harness.socket_client(http_client)

    client.emit("save_config", {"instance_id": "abc", "config": {"auth_password": "", "oidc_label": "Quokka"}})

    logged = capsys.readouterr().out
    assert [event for event in ("save_config", "update_ui") if f"[{event}]" not in logged] == []
    assert [value for value in [*SECRETS.values(), CHANNEL_URL] if value in logged] == []

    sent = {message["name"]: message["args"][0] for message in client.get_received()}
    for event in ("save_config", "update_ui"):
        config = sent[event]["config"]
        assert {setting: config[setting] for setting in SECRETS} == SECRETS
        assert config["apprise_urls"][0]["url"] == CHANNEL_URL


@pytest.mark.unit
def test_another_event_still_logs_its_payload(web_harness, debug_on, capsys):
    http_client = web_harness.http_client()
    with http_client.session_transaction() as flask_session:
        flask_session["username"] = "invented-user"
    client = web_harness.socket_client(http_client)

    client.emit("get_auth_status", {"instance_id": "abc"})

    logged = [line for line in capsys.readouterr().out.splitlines() if "[get_auth_status]" in line]
    assert any("'username': 'invented-user'" in line for line in logged)


@pytest.mark.unit
@pytest.mark.parametrize("debug", [False, True], ids=["debug-off", "debug-on"])
@pytest.mark.parametrize("sent, wording", [(True, "sent successfully"), (False, "failed to send")])
def test_testing_a_channel_logs_the_scheme_and_no_credential(web_harness, sent, wording, debug, capsys, monkeypatch):
    monkeypatch.setattr(app_globals, "debug", debug)
    monkeypatch.setattr("apprise.Apprise.notify", lambda self, **kwargs: sent)
    client = web_harness.socket_client()

    client.emit("test_notifications", {"instance_id": "abc", "urls": ["discord://1234/chan-key"]})

    printed = capsys.readouterr().out
    lines = [message["args"][0]["message"] for message in client.get_received() if message["name"] == "log_update"]
    for output in (printed, "\n".join(lines)):
        assert "chan-key" not in output
        assert f"{wording} to 'discord://***'" in output


@pytest.mark.unit
def test_asking_for_the_login_status_logs_who_is_logged_in_and_no_id_token(web_harness, debug_on, capsys):
    http_client = web_harness.http_client()
    with http_client.session_transaction() as flask_session:
        flask_session.update(
            authenticated=True, auth_type="oidc", username="invented-user", id_token=".".join(ID_TOKEN_PARTS)
        )
    client = web_harness.socket_client(http_client)

    client.emit("get_auth_status", {"instance_id": "abc"})

    logged = capsys.readouterr().out
    assert [part for part in ID_TOKEN_PARTS if part in logged] == []
    handler_lines = [line for line in logged.splitlines() if "[web_routes/get_auth_status]" in line]
    assert any("invented-user" in line and "oidc" in line for line in handler_lines)


class StubResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class StubOAuthSession:
    """Stands in for OAuth2Session with a provider that accepts only the full callback URL."""

    def __init__(self, **kwargs):
        self.token = {}

    def get(self, url, **kwargs):
        if url.endswith("/userinfo"):
            return StubResponse({"preferred_username": "invented-user"})
        return StubResponse({
            "token_endpoint": "https://idp.example/token",
            "userinfo_endpoint": "https://idp.example/userinfo",
        })

    def fetch_token(self, authorization_response, **kwargs):
        assert authorization_response == f"{CALLBACK_URL}?state=my-state&code=my-code"
        self.token = {"id_token": ".".join(ID_TOKEN_PARTS)}


@pytest.mark.unit
def test_an_oidc_callback_logs_the_redirect_uri_and_no_code_state_or_id_token(
    web_harness, debug_on, capsys, monkeypatch
):
    monkeypatch.setattr(web_routes, "OAuth2Session", StubOAuthSession)
    web_harness.config.oidc_enabled = True
    web_harness.config.oidc_issuer = "https://idp.example"
    web_harness.config.external_url = "https://artwork.example"
    http_client = web_harness.http_client()
    with http_client.session_transaction() as flask_session:
        flask_session["oauth_state"] = "my-state"

    response = http_client.get("/login/oidc/callback?state=my-state&code=my-code")

    assert response.location == "/", "the login did not complete"
    logged = capsys.readouterr().out
    assert [value for value in ["my-code", "my-state", *ID_TOKEN_PARTS] if value in logged] == []
    response_url_lines = [line for line in logged.splitlines() if "auth response URL" in line]
    assert [CALLBACK_URL in line for line in response_url_lines] == [True]
