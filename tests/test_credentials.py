import pytest

from cloudhopper.credentials import CredentialResolutionError, CredentialResolver


def test_env_credential(monkeypatch):
    monkeypatch.setenv("CLOUDHOPPER_TEST_TOKEN", "secret")
    resolver = CredentialResolver()
    assert resolver.resolve("env:CLOUDHOPPER_TEST_TOKEN") == "secret"


def test_missing_env_credential():
    resolver = CredentialResolver()
    with pytest.raises(CredentialResolutionError):
        resolver.resolve("env:CLOUDHOPPER_DOES_NOT_EXIST")
