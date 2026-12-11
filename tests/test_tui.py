from cloudhopper.config import load_config
from cloudhopper.tui.app import CloudHopperTUI


def test_tui_renders_without_running(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    rendered = app._render()
    text = "".join(fragment[1] for fragment in rendered)
    assert "CloudHopper" in text
    assert "LEFT:" in text or "RIGHT:" in text
