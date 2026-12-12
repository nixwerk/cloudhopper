import os

import pytest

from cloudhopper.remotes.models import RemoteAccount
from cloudhopper.remotes.store import RemoteAccountStore, RemoteRegistryError


def _account(label="Drime Personal"):
    return RemoteAccount(
        id="drime-personal",
        label=label,
        provider="drime",
        credential_ref="vaultconfig:cloudhopper-drime-personal:token",
    )


def test_remote_store_lists_empty_and_saves_account(tmp_path):
    store = RemoteAccountStore(tmp_path / "config" / "remotes.toml")

    assert store.list() == []
    store.save(_account())

    assert store.get("drime-personal") == _account()
    assert store.list() == [_account()]




def test_remote_store_finds_accounts_by_credential_reference(tmp_path):
    store = RemoteAccountStore(tmp_path / "remotes.toml")
    account = _account()
    store.save(account)

    assert store.find_by_credential_ref(account.credential_ref) == account
    assert store.find_by_credential_ref("env:DRIME_TOKEN") is None

    second = RemoteAccount(
        id="drime-work",
        label="Work",
        provider="drime",
        credential_ref=account.credential_ref,
    )
    store.save(second)
    with pytest.raises(RemoteRegistryError, match="multiple remote accounts"):
        store.find_by_credential_ref(account.credential_ref)

def test_remote_store_rejects_duplicate_ids_and_updates(tmp_path):
    store = RemoteAccountStore(tmp_path / "remotes.toml")
    store.save(_account())

    with pytest.raises(FileExistsError, match="ID already exists"):
        store.save(_account("Other label"))

    store.update(_account("Personal Drime"))
    assert store.get("drime-personal").label == "Personal Drime"
    with pytest.raises(KeyError, match="does not exist"):
        store.update(
            RemoteAccount(
                id="drime-work",
                label="Drime Work",
                provider="drime",
                credential_ref="env:DRIME_WORK_TOKEN",
            )
        )


def test_remote_store_removes_only_local_registry_entry(tmp_path):
    store = RemoteAccountStore(tmp_path / "remotes.toml")
    store.save(_account())

    assert store.remove("drime-personal") is True
    assert store.remove("drime-personal") is False
    assert store.list() == []


def test_remote_store_never_serializes_secret_values_and_uses_private_mode(tmp_path):
    store = RemoteAccountStore(tmp_path / "private" / "remotes.toml")
    store.save(_account())

    content = store.path.read_text(encoding="utf-8")
    assert 'credential = "vaultconfig:cloudhopper-drime-personal:token"' in content
    assert "fake-secret-value" not in content
    if os.name != "nt":
        assert store.path.stat().st_mode & 0o777 == 0o600
        assert store.path.parent.stat().st_mode & 0o777 == 0o700


def test_remote_store_rejects_invalid_registry_references_without_echoing_them(
    tmp_path,
):
    path = tmp_path / "remotes.toml"
    path.write_text(
        'schema_version = 1\n[[remote]]\nid = "drime-personal"\n'
        'label = "Personal"\nprovider = "drime"\n'
        'credential = "fake-secret-value"\n',
        encoding="utf-8",
    )

    with pytest.raises(RemoteRegistryError) as error:
        RemoteAccountStore(path).list()

    assert "fake-secret-value" not in str(error.value)


def test_remote_store_failed_replace_keeps_previous_registry(tmp_path, monkeypatch):
    from cloudhopper import persistence

    store = RemoteAccountStore(tmp_path / "remotes.toml")
    store.save(_account())
    before = store.path.read_text(encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("replace failed")

    monkeypatch.setattr(persistence.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        store.update(_account("Changed"))

    assert store.path.read_text(encoding="utf-8") == before
    assert list(tmp_path.glob("*.tmp")) == []
