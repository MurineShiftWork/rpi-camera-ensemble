"""The deploy's defaults stay role defaults, so a rig's inventory can override them.

Playbook ``group_vars/all.yaml`` outranks the inventory's ``[rpis:vars]`` in Ansible's
precedence: a rig's ``rce_version`` or ``ttl_library`` set there was silently ignored.
"""

from __future__ import annotations

from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"


def test_no_playbook_group_vars():
    assert not (DEPLOY / "group_vars").exists()
    assert not (DEPLOY / "host_vars").exists()


def test_the_play_loads_the_defaults_role():
    play = yaml.safe_load((DEPLOY / "deploy.yaml").read_text())[0]
    assert "rce_defaults" in play["roles"]
    defaults = yaml.safe_load(
        (DEPLOY / "roles/rce_defaults/defaults/main.yaml").read_text()
    )
    for key in ("rce_version", "ttl_library", "rce_download", "data_dir", "app_user"):
        assert key in defaults
    # play vars outrank the inventory too, so none of these may move there
    assert not set(defaults) & set(play["vars"])
