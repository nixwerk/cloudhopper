import pytest

from cloudhopper.credentials import (
    CredentialResolutionError,
    CredentialResolver,
    CredentialStore,
)


def test_env_credential(monkeypatch):
    monkeypatch.setenv("CLOUDHOPPER_TEST_TOKEN", "secret")
    resolver = CredentialResolver()
    assert resolver.resolve("env:CLOUDHOPPER_TEST_TOKEN") == "secret"


def test_missing_env_credential():
    resolver = CredentialResolver()
    with pytest.raises(CredentialResolutionError):
        resolver.resolve("env:CLOUDHOPPER_DOES_NOT_EXIST")


def test_credential_store_writes_sensitive_vaultconfig_entry(tmp_path):
    created = []

    class FakeSchema:
        def get_sensitive_fields(self):
            return {"token"}

    class FakeObscurer:
        def obscure(self, value):
            return f"obscured:{value}"

    class FakeManager:
        def __init__(self, path, *, schema, password, obscurer):
            self.path = path
            self.schema = schema
            self.password = password
            self.obscurer = obscurer
            self.configs = {}
            created.append(self)

        def get_config(self, name):
            return self.configs.get(name)

        def add_config(self, name, data, *, obscure_passwords):
            self.configs[name] = data
            self.obscure_passwords = obscure_passwords

    store = CredentialStore(
        tmp_path / "vaultconfig",
        manager_factory=FakeManager,
        schema_factory=FakeSchema,
        obscurer_factory=FakeObscurer,
    )

    reference = store.create_drime_vaultconfig("drime-personal", "fake-token")

    assert reference == "vaultconfig:cloudhopper-drime-personal:token"
    assert created[0].configs["cloudhopper-drime-personal"] == {
        "token": "obscured:fake-token"
    }
    assert created[0].schema.get_sensitive_fields() == {"token"}
    assert created[0].obscure_passwords is True
    assert created[0].password is None


def test_credential_store_uses_vaultconfig_password_for_encrypted_mode(tmp_path):
    created = []

    class FakeSchema:
        def get_sensitive_fields(self):
            return {"token"}

    class FakeObscurer:
        def obscure(self, value):
            return f"obscured:{value}"

    class FakeManager:
        def __init__(self, _path, *, schema, password, obscurer):
            self.schema = schema
            self.password = password
            self.obscurer = obscurer
            created.append(self)

        def get_config(self, _name):
            return None

        def add_config(self, _name, _data, *, obscure_passwords):
            self.obscure_passwords = obscure_passwords

    store = CredentialStore(
        tmp_path / "vaultconfig",
        manager_factory=FakeManager,
        schema_factory=FakeSchema,
        obscurer_factory=FakeObscurer,
    )

    store.create_drime_vaultconfig(
        "drime-work",
        "fake-token",
        password="correct horse",
        password_confirmation="correct horse",
    )

    assert created[0].password == "correct horse"
    assert created[0].obscure_passwords is True


def test_credential_store_rejects_mismatched_passphrases(tmp_path):
    store = CredentialStore(tmp_path / "vaultconfig")

    with pytest.raises(CredentialResolutionError, match="passphrases do not match"):
        store.create_drime_vaultconfig(
            "drime-work", "fake-token", password="first", password_confirmation="second"
        )


def test_credential_store_tests_environment_references_immediately(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CLOUDHOPPER_DRIME_TEST", "fake-token")
    store = CredentialStore(tmp_path / "vaultconfig")

    assert store.create_environment_reference("CLOUDHOPPER_DRIME_TEST") == (
        "env:CLOUDHOPPER_DRIME_TEST"
    )
    with pytest.raises(CredentialResolutionError, match="not set"):
        store.create_environment_reference("CLOUDHOPPER_MISSING")


def test_vaultconfig_sensitive_and_encrypted_round_trip(tmp_path):
    pytest.importorskip("vaultconfig")
    pytest.importorskip("pydantic")
    store = CredentialStore(tmp_path / "vaultconfig")
    resolver = CredentialResolver(tmp_path / "vaultconfig")
    token = "fake-integration-token"

    obfuscated_ref = store.create_drime_vaultconfig("drime-personal", token)
    assert resolver.resolve(obfuscated_ref) == token
    obfuscated_file = tmp_path / "vaultconfig" / "cloudhopper-drime-personal.toml"
    assert token not in obfuscated_file.read_text(encoding="utf-8")

    encrypted_ref = store.create_drime_vaultconfig(
        "drime-work",
        token,
        password="test-passphrase",
        password_confirmation="test-passphrase",
    )
    assert resolver.resolve(encrypted_ref, vault_password="test-passphrase") == token
    encrypted_file = tmp_path / "vaultconfig" / "cloudhopper-drime-work.toml"
    assert token not in encrypted_file.read_text(encoding="utf-8")

    with pytest.raises(CredentialResolutionError):
        resolver.resolve(encrypted_ref, vault_password="wrong-passphrase")
