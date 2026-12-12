import asyncio
import configparser
import os
import re

import pytest

from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.backends.rclone_config import RcloneRemoteProvisioner
from cloudhopper.errors import RcloneProvisioningError
from cloudhopper.jobs.models import (
    BackupProfile,
    DrimeDestination,
    DrimeEndpoint,
    LocalSource,
    RcloneSpec,
)


def _profile(tmp_path, provision="ephemeral"):
    return BackupProfile(
        schema_version=1,
        profile_id="profile with spaces/and symbols",
        name="nightly",
        source=LocalSource(tmp_path),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "workspace", "backup/my_pc"
        ),
        rclone=RcloneSpec(provision=provision),
    )


def test_ephemeral_remote_uses_portable_name_and_env_only_token(tmp_path):
    token = "highly-sensitive-token"
    provisioner = RcloneRemoteProvisioner(RcloneRunner("not-installed"))

    remote = asyncio.run(provisioner.provision(_profile(tmp_path), token))

    assert re.fullmatch(r"cloudhopper_drime_[a-f0-9]{16}", remote.name)
    assert remote.destination == f"{remote.name}:backup/my_pc"
    prefix = f"RCLONE_CONFIG_{remote.name.upper()}_"
    assert dict(remote.extra_env) == {
        f"{prefix}TYPE": "drime",
        f"{prefix}ACCESS_TOKEN": token,
        f"{prefix}WORKSPACE_ID": "123",
    }
    assert token not in remote.name
    assert token not in remote.destination
    assert token not in remote.diagnostic_description
    assert token not in repr(remote)
    assert remote.config_path is None
    assert remote.warning is None




def test_endpoint_provisioning_uses_account_identity_and_workspace(tmp_path):
    provisioner = RcloneRemoteProvisioner(RcloneRunner("not-installed"))
    first_endpoint = DrimeEndpoint("drime-personal", 123, "home", "backup")
    second_endpoint = DrimeEndpoint("drime-personal", 456, "work", "archive")

    home = asyncio.run(provisioner.provision_endpoint(first_endpoint, "token"))
    work = asyncio.run(provisioner.provision_endpoint(second_endpoint, "token"))

    assert home.name == work.name == provisioner.remote_name("drime-personal")
    assert home.destination == f"{home.name}:backup"
    assert work.destination == f"{work.name}:archive"
    workspace_key = f"RCLONE_CONFIG_{home.name.upper()}_WORKSPACE_ID"
    assert home.extra_env[workspace_key] == "123"
    assert work.extra_env[workspace_key] == "456"

def test_managed_config_preserves_other_remotes_and_warns_about_token(tmp_path):
    config_path = tmp_path / "rclone.conf"
    config_path.write_text(
        "[archive]\ntype = s3\nendpoint = example.test\n\n", encoding="utf-8"
    )
    token = "persisted-secret-token"
    provisioner = RcloneRemoteProvisioner(
        RcloneRunner("not-installed", config_path=config_path)
    )

    remote = asyncio.run(
        provisioner.provision(_profile(tmp_path, "managed-config"), token)
    )

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_path, encoding="utf-8")
    assert parser["archive"]["type"] == "s3"
    assert parser["archive"]["endpoint"] == "example.test"
    assert parser[remote.name]["cloudhopper_managed"] == "true"
    assert parser[remote.name]["type"] == "drime"
    assert parser[remote.name]["access_token"] == token
    assert parser[remote.name]["workspace_id"] == "123"
    assert remote.config_path == config_path
    assert "stores the Drime access token" in remote.warning
    assert token not in remote.diagnostic_description
    assert (
        remote.extra_env[f"RCLONE_CONFIG_{remote.name.upper()}_ACCESS_TOKEN"] == token
    )
    if os.name == "posix":
        assert config_path.stat().st_mode & 0o777 == 0o600


def test_managed_config_refuses_unowned_remote_with_generated_name(tmp_path):
    profile = _profile(tmp_path, "managed-config")
    remote_name = RcloneRemoteProvisioner.remote_name(profile.profile_id)
    config_path = tmp_path / "rclone.conf"
    original = f"[{remote_name}]\ntype = s3\naccess_key_id = keep-me\n"
    config_path.write_text(original, encoding="utf-8")
    provisioner = RcloneRemoteProvisioner(
        RcloneRunner("not-installed", config_path=config_path)
    )

    with pytest.raises(RcloneProvisioningError, match="not owned by CloudHopper"):
        asyncio.run(provisioner.provision(profile, "secret"))

    assert config_path.read_text(encoding="utf-8") == original


def test_managed_config_updates_only_cloudhopper_owned_fields(tmp_path):
    profile = _profile(tmp_path, "managed-config")
    remote_name = RcloneRemoteProvisioner.remote_name(profile.profile_id)
    config_path = tmp_path / "rclone.conf"
    config_path.write_text(
        f"[{remote_name}]\n"
        "cloudhopper_managed = true\n"
        "type = drime\n"
        "access_token = old-token\n"
        "workspace_id = 1\n"
        "user_option = preserve\n",
        encoding="utf-8",
    )
    provisioner = RcloneRemoteProvisioner(
        RcloneRunner("not-installed", config_path=config_path)
    )

    asyncio.run(provisioner.provision(profile, "new-token"))

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config_path, encoding="utf-8")
    assert parser[remote_name]["access_token"] == "new-token"
    assert parser[remote_name]["workspace_id"] == "123"
    assert parser[remote_name]["user_option"] == "preserve"
