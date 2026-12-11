from cloudhopper.config import load_config


def test_load_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        (
            "[app]\n"
            'left = "/tmp/left"\n'
            'right = "/tmp/right"\n'
            "[rclone]\n"
            'executable = "my-rclone"\n'
        ),
        encoding="utf-8",
    )
    config = load_config(path, tmp_path / "data")
    assert config.left == "/tmp/left"
    assert config.right == "/tmp/right"
    assert config.rclone_executable == "my-rclone"
