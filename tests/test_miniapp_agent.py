from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from multidict import CIMultiDict
import pytest

from miniapp_agent import Boundary, Invalid, Limits, Principal
from miniapp_agent_actions import issue, verify


@pytest.mark.parametrize("origin", [
    "http://agent.example", "https://agent.example/miniapp", "https://agent.example?code=value",
    "https://user@agent.example", "https://agent.example#fragment", "https://agent.example:99999",
])
def test_agent_ingress_rejects_noncanonical_origins(monkeypatch, origin):
    monkeypatch.setenv("FUNPAY_AGENT_ORIGIN", origin)
    with pytest.raises(ValueError):
        Boundary.configured()


def test_insecure_proxy_ranges_do_not_enable_agent_routes(monkeypatch):
    monkeypatch.setenv("FUNPAY_AGENT_ORIGIN", "https://agent.example")
    monkeypatch.setenv("FUNPAY_AGENT_PROXY_CIDRS", "0.0.0.0/0")
    with pytest.raises(Invalid):
        Boundary.configured()
    monkeypatch.delenv("FUNPAY_AGENT_ORIGIN")
    assert Boundary.configured() is None


def test_only_the_configured_https_host_or_immediate_proxy_can_authenticate(monkeypatch):
    monkeypatch.setenv("FUNPAY_AGENT_ORIGIN", "https://agent.example")
    monkeypatch.setenv("FUNPAY_AGENT_PROXY_CIDRS", "10.1.0.4/32")
    ingress = Boundary.configured()

    def request(peer="10.1.0.4", host="agent.example", headers=None, secure=False):
        return SimpleNamespace(
            host=host, headers=CIMultiDict(headers or [("Host", host), ("X-Forwarded-Proto", "https")]),
            secure=secure, transport=SimpleNamespace(get_extra_info=lambda _name: (peer, 1)),
        )

    assert ingress.secure(request())
    assert ingress.secure(request(peer="10.1.0.5", headers=[("Host", "agent.example")], secure=True))
    assert not ingress.secure(request(peer="10.1.0.5"))
    assert not ingress.secure(request(host="other.example", secure=True))
    headers = [("Host", "agent.example")]
    assert not ingress.secure(request(headers=headers))
    assert not ingress.secure(request(headers=headers + [("Host", "agent.example")], secure=True))
    assert not ingress.secure(request(headers=headers + [("X-Forwarded-Proto", "https")] * 2))
    assert not ingress.secure(request(headers=headers + [("X-Forwarded-Proto", "https, http")]))


def test_rate_limit_scopes_per_peer_credential_and_service_then_recovers():
    limits = Limits()
    with patch("miniapp_agent.time.monotonic", return_value=200) as clock:
        assert all(limits.entry("peer-1", False) for _ in range(60))
        assert not limits.entry("peer-1", False)
        assert all(limits.entry("proxy", True) for _ in range(160))
        assert not limits.entry("proxy", True)
        assert all(limits.approved("agent-1") for _ in range(40))
        assert not limits.approved("agent-1")
        assert limits.approved("agent-2")
        assert all(limits.entry(f"peer-{i}", False) for i in range(2, 180))
        assert not limits.entry("new-ip", False)
        clock.return_value = 260
        assert limits.entry("peer-1", False)
        assert limits.approved("agent-1")


def test_sensitive_preview_expires_and_is_tied_to_credential_version_action_and_values():
    seed = b"unit-test-synthetic-server-secret"
    principal = Principal("synthetic-key", 1, 2, "3", "never-repr-verifier")
    assert principal.verifier not in repr(principal)
    with patch("miniapp_agent_actions.time.time", return_value=2_000_000_000) as clock:
        token = issue(seed, principal, "refund", ["order", "120.50"])
        verify(seed, principal, "refund", ["order", "120.50"], token)
        for different, action, values in [
            (replace(principal, ident="other"), "refund", ["order", "120.50"]),
            (replace(principal, verifier="rotated"), "refund", ["order", "120.50"]),
            (principal, "lot-create", ["order", "120.50"]),
            (principal, "refund", ["order", "120.51"]),
        ]:
            with pytest.raises(Invalid):
                verify(seed, different, action, values, token)
        clock.return_value += 121
        with pytest.raises(Invalid):
            verify(seed, principal, "refund", ["order", "120.50"], token)
