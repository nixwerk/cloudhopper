import pytest

from cloudhopper.remotes.models import RemoteAccount, RemoteAccountValidationError


def test_remote_account_accepts_vaultconfig_and_normalizes_label():
    account = RemoteAccount(
        id="drime-personal",
        label="  Drime Personal  ",
        provider="drime",
        credential_ref="vaultconfig:cloudhopper-drime-personal:token",
        rclone_name="cloudhopper_drime_personal",
        provision="ephemeral",
    )

    assert account.label == "Drime Personal"
    assert account.credential_ref == "vaultconfig:cloudhopper-drime-personal:token"
    assert account.provision == "ephemeral"


def test_remote_account_accepts_environment_reference():
    account = RemoteAccount(
        id="drime-work",
        label="Drime Work",
        provider="drime",
        credential_ref="env:DRIME_WORK_TOKEN",
    )

    assert account.provision is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"id": "Drime Personal"}, "ID"),
        ({"label": " "}, "label"),
        ({"provider": "filen"}, "provider"),
        ({"credential_ref": "plaintext-token"}, "credential"),
        ({"rclone_name": "not-valid"}, "rclone remote name"),
        ({"provision": "unexpected"}, "provisioning mode"),
    ],
)
def test_remote_account_rejects_invalid_values(kwargs, message):
    values = {
        "id": "drime-personal",
        "label": "Drime Personal",
        "provider": "drime",
        "credential_ref": "env:DRIME_TOKEN",
    }
    values.update(kwargs)

    with pytest.raises(RemoteAccountValidationError, match=message):
        RemoteAccount(**values)
