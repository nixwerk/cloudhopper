import asyncio
from types import SimpleNamespace

import pytest

from cloudhopper.errors import (
    DestinationResolutionError,
    DrimeResponseError,
    DrimeServiceError,
)
from cloudhopper.errors import (
    DrimeAuthenticationError as CloudDrimeAuthenticationError,
)
from cloudhopper.providers.drime import DrimeService, RemoteIntegrityVerification


class FakeManager:
    def __init__(self, client, workspace_id):
        self.client = client
        self.workspace_id = workspace_id
        self.root_folder_id = None

    def get_all_in_folder(self, *, folder_id, use_cache):
        self.client.folder_calls.append((self.workspace_id, folder_id, use_cache))
        return self.client.folders.get(folder_id, [])

    def ensure_folder_path(self, path, *, create_if_missing):
        self.client.path_calls.append((self.workspace_id, path, create_if_missing))
        return self.client.paths.get(path)

    def iter_all_recursive(self, *, folder_id):
        self.client.recursive_calls.append((self.workspace_id, folder_id))
        return iter(self.client.recursive_batches)


class FakeClient:
    def __init__(self):
        self.workspaces = {"workspaces": []}
        self.folders = {}
        self.paths = {}
        self.recursive_batches = []
        self.folder_calls = []
        self.path_calls = []
        self.recursive_calls = []
        self.file_entry = None
        self.integrity_verification = None
        self.integrity_calls = []
        self.integrity_error = None
        self.metadata_calls = []
        self.trash_calls = []

    def get_workspaces(self):
        return self.workspaces

    def get_file_entry(self, entry_id, *, workspace_id):
        assert entry_id == 41
        assert workspace_id == 123
        return self.file_entry

    def set_file_metadata(self, entry_id, *, last_modified):
        self.metadata_calls.append((entry_id, last_modified))
        return {"status": "updated"}

    def delete_file_entries(self, entry_ids, *, delete_forever, workspace_id):
        self.trash_calls.append((entry_ids, delete_forever, workspace_id))
        return {"status": "trashed"}


class FakeIntegrityService:
    def __init__(self, client):
        self.client = client

    def verify_entry(self, entry_id, expected_sha256):
        self.client.integrity_calls.append((entry_id, expected_sha256))
        if self.client.integrity_error is not None:
            raise self.client.integrity_error
        return self.client.integrity_verification


def _entry(**values):
    defaults = {
        "id": 7,
        "name": "archive",
        "type": "folder",
        "file_size": 0,
        "hash": "opaque-provider-hash",
        "file_hash": None,
        "client_last_modified": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def _service(client, *, integrity_service_factory=None):
    return DrimeService(
        client=client,
        manager_factory=FakeManager,
        integrity_service_factory=integrity_service_factory,
    )


def test_workspace_list_normalizes_and_sorts_stable_ids():
    client = FakeClient()
    client.workspaces = {
        "workspaces": [
            {"id": 9, "name": "Archive"},
            {"id": 123, "name": "notebook"},
        ]
    }

    workspaces = asyncio.run(_service(client).list_workspaces())

    assert [(workspace.name, workspace.id) for workspace in workspaces] == [
        ("Archive", 9),
        ("notebook", 123),
    ]


def test_workspace_list_rejects_malformed_payload():
    client = FakeClient()
    client.workspaces = {"workspaces": "not-a-list"}

    with pytest.raises(DrimeResponseError, match="workspace list"):
        asyncio.run(_service(client).list_workspaces())


def test_list_folders_is_scoped_and_returns_relative_breadcrumbs():
    client = FakeClient()
    client.folders[25] = [
        _entry(id=31, name="child", type="folder"),
        _entry(id=32, name="notes.txt", type="file"),
    ]

    folders = asyncio.run(
        _service(client).list_folders(123, 25, parent_path="backup/my_pc")
    )

    assert [
        (folder.id, folder.name, folder.path, folder.workspace_id) for folder in folders
    ] == [(31, "child", "backup/my_pc/child", 123)]
    assert client.folder_calls == [(123, 25, False)]


def test_path_resolution_and_creation_use_public_manager_api():
    client = FakeClient()
    client.paths["backup/my_pc"] = 77
    client.paths["backup/new"] = 88
    service = _service(client)

    found = asyncio.run(service.resolve_folder(123, "/backup/my_pc/"))
    missing = asyncio.run(service.resolve_folder(123, "missing"))
    created = asyncio.run(service.ensure_folder(123, "backup/new"))

    assert found is not None and (found.id, found.path) == (77, "backup/my_pc")
    assert missing is None
    assert (created.id, created.path) == (88, "backup/new")
    assert client.path_calls == [
        (123, "backup/my_pc", False),
        (123, "missing", False),
        (123, "backup/new", True),
    ]


def test_recursive_files_use_content_hash_not_opaque_hash():
    client = FakeClient()
    file_entry = _entry(
        id=41,
        name="report.bin",
        type="file",
        file_size=4096,
        hash="opaque-download-id",
        file_hash="content-sha256",
        client_last_modified=1712345678000,
    )
    client.recursive_batches = [[(file_entry, "nested/report.bin")]]

    files = asyncio.run(_service(client).list_files_recursive(123, 77))

    assert len(files) == 1
    assert files[0].id == 41
    assert files[0].relative_path == "nested/report.bin"
    assert files[0].size == 4096
    assert files[0].file_hash == "content-sha256"
    assert files[0].file_hash != file_entry.hash
    assert files[0].client_last_modified == 1712345678000
    assert client.recursive_calls == [(123, 77)]


def test_recursive_inventory_includes_files_and_empty_folders():
    client = FakeClient()
    client.folders[77] = [
        _entry(id=80, name="nested", type="folder"),
        _entry(id=81, name="empty", type="folder"),
        _entry(id=82, name="root.txt", type="file", file_size=4),
    ]
    client.folders[80] = [_entry(id=83, name="child.txt", type="file", file_size=2)]
    client.folders[81] = []

    inventory = asyncio.run(_service(client).list_inventory_recursive(123, 77))

    assert set(inventory.folders) == {"empty", "nested"}
    assert {file.relative_path for file in inventory.files} == {
        "root.txt",
        "nested/child.txt",
    }
    assert client.folder_calls == [
        (123, 77, False),
        (123, 80, False),
        (123, 81, False),
    ]


def test_get_file_entry_unwraps_pydrime_response():
    client = FakeClient()
    client.file_entry = {
        "fileEntry": {
            "id": 41,
            "name": "report.bin",
            "file_size": 12,
            "file_hash": "sha256",
            "hash": "opaque",
        }
    }

    result = asyncio.run(_service(client).get_file_entry(41, 123))

    assert result.relative_path == "report.bin"
    assert result.size == 12
    assert result.file_hash == "sha256"


@pytest.mark.parametrize(
    ("status", "server_sha256", "reason"),
    [
        ("verified", "b" * 64, None),
        ("mismatch", "c" * 64, None),
        ("unverified", None, "server hash unavailable"),
    ],
)
def test_integrity_verification_preserves_pydrime_semantics(
    status, server_sha256, reason
):
    client = FakeClient()
    client.integrity_verification = SimpleNamespace(
        entry_id=41,
        expected_sha256="a" * 64,
        server_sha256=server_sha256,
        status=SimpleNamespace(value=status),
        reason=reason,
    )
    service = _service(client, integrity_service_factory=FakeIntegrityService)

    verification = asyncio.run(service.verify_integrity(41, "a" * 64))

    assert verification == RemoteIntegrityVerification(
        entry_id=41,
        expected_sha256="a" * 64,
        server_sha256=server_sha256,
        status=status,
        reason=reason,
    )
    assert verification.verified is (status == "verified")
    assert client.integrity_calls == [(41, "a" * 64)]


def test_integrity_verification_rejects_unsupported_status():
    client = FakeClient()
    client.integrity_verification = SimpleNamespace(
        status=SimpleNamespace(value="unknown")
    )
    service = _service(client, integrity_service_factory=FakeIntegrityService)

    with pytest.raises(DrimeResponseError, match="unsupported integrity status"):
        asyncio.run(service.verify_integrity(41, "a" * 64))


def test_integrity_verification_and_mtime_metadata_use_public_api():
    client = FakeClient()
    client.integrity_verification = SimpleNamespace(
        entry_id=41,
        expected_sha256="a" * 64,
        server_sha256="a" * 64,
        status=SimpleNamespace(value="verified"),
        reason=None,
    )
    service = _service(client, integrity_service_factory=FakeIntegrityService)

    assert asyncio.run(service.verify_integrity(41, "a" * 64)).verified
    asyncio.run(service.set_client_mtime(41, 1712345678000))

    assert client.integrity_calls == [(41, "a" * 64)]
    assert client.metadata_calls == [(41, 1712345678000)]


def test_trash_file_entries_requests_recoverable_trash_only():
    client = FakeClient()

    asyncio.run(_service(client).trash_file_entries(123, (41, 42)))

    assert client.trash_calls == [([41, 42], False, 123)]


def test_authentication_errors_are_typed_and_redacted():
    class DrimeAuthenticationError(Exception):
        pass

    class Client(FakeClient):
        def get_workspaces(self):
            raise DrimeAuthenticationError("token value leaked by provider")

    with pytest.raises(
        CloudDrimeAuthenticationError, match="authentication failed"
    ) as caught:
        asyncio.run(_service(Client()).list_workspaces())
    assert "token value" not in str(caught.value)


def test_unexpected_provider_errors_are_redacted():
    token = "resolved-secret-token"

    class Client(FakeClient):
        def get_workspaces(self):
            raise RuntimeError(f"provider echoed {token}")

    with pytest.raises(DrimeServiceError, match="Drime request failed") as caught:
        asyncio.run(_service(Client()).list_workspaces())

    assert token not in str(caught.value)


def test_integrity_service_errors_are_typed_and_redacted():
    class DrimeAuthenticationError(Exception):
        pass

    class DrimeNotFoundError(Exception):
        pass

    client = FakeClient()
    service = _service(client, integrity_service_factory=FakeIntegrityService)
    failures = [
        (DrimeAuthenticationError("token-secret"), CloudDrimeAuthenticationError),
        (DrimeNotFoundError("provider-private detail"), DestinationResolutionError),
        (RuntimeError("token-secret"), DrimeServiceError),
    ]

    for provider_error, expected_error in failures:
        client.integrity_error = provider_error
        with pytest.raises(expected_error) as caught:
            asyncio.run(service.verify_integrity(41, "a" * 64))
        assert "token-secret" not in str(caught.value)
        assert "provider-private detail" not in str(caught.value)
