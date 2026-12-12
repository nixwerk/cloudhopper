import asyncio
import sys
from types import SimpleNamespace

import pytest

from cloudhopper.credentials import (
    CredentialResolutionError,
    CredentialResolver,
    CredentialStore,
)


def test_drime_account_test_reports_workspace_count(tmp_path):
    seen_tokens = []

    class FakeDrime:
        def __init__(self, token):
            seen_tokens.append(token)

        async def list_workspaces(self):
            return ["personal", "work"]

    store = CredentialStore(
        tmp_path / "vaultconfig",
        resolver=CredentialResolver(tmp_path / "vaultconfig"),
    )

    count = asyncio.run(store.test_drime_token("fake-token", service_factory=FakeDrime))

    assert count == 2
    assert seen_tokens == ["fake-token"]


def test_drime_account_test_redacts_provider_failure(tmp_path):
    class FakeDrime:
        def __init__(self, token):
            self.token = token

        async def list_workspaces(self):
            raise RuntimeError(f"request failed for {self.token}")

    store = CredentialStore(tmp_path / "vaultconfig")

    with pytest.raises(CredentialResolutionError) as error:
        asyncio.run(store.test_drime_token("fake-secret", service_factory=FakeDrime))

    assert str(error.value) == "Drime authentication failed"
    assert "fake-secret" not in str(error.value)


def test_resolver_redacts_vaultconfig_unlock_errors(tmp_path, monkeypatch):
    class FakeManager:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("unlock failed while handling fake-secret")

    monkeypatch.setitem(
        sys.modules, "vaultconfig", SimpleNamespace(ConfigManager=FakeManager)
    )
    resolver = CredentialResolver(tmp_path)

    with pytest.raises(CredentialResolutionError) as error:
        resolver.resolve("vaultconfig:profile:token", vault_password="wrong")

    assert "could not be unlocked" in str(error.value)
    assert "fake-secret" not in str(error.value)
