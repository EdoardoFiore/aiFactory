import json

from factory import deploy as D


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def test_the_target_is_detected_from_the_repository(tmp_path):
    assert D.detect(_repo(tmp_path / "a", {"Dockerfile": "FROM x\n"}))["type"] == "docker"
    assert D.detect(_repo(tmp_path / "b", {"composer.json": "{}", "public/index.php": "<?php"}))["type"] == "web-hosting"
    assert D.detect(_repo(tmp_path / "c", {"deploy/app.service": "[Unit]"}))["type"] == "vm"
    assert D.detect(_repo(tmp_path / "d", {"deploy/target.json": json.dumps({"type": "static"})}))["source"] == D.MANIFEST
    assert D.detect(_repo(tmp_path / "e", {"README.md": "x"}))["type"] == ""


def test_a_manifest_says_what_is_missing(tmp_path):
    root = _repo(tmp_path, {"deploy/app.service": "[Service]\nExecStart=node server.js\n"})
    probs = D.check_manifest({"type": "vm", "os_image": "ubuntu:24.04", "install": "sh deploy/install.sh",
                              "units": ["deploy/app.service"]}, root)
    text = " ".join(probs)
    assert "start mancante" in text and "port mancante" in text and "INSTALL.md" in text
    assert "percorso assoluto" in text and "WantedBy" in text
    assert D.check_manifest(None, root)[0].startswith("manca deploy/target.json")


def test_a_complete_manifest_passes(tmp_path):
    root = _repo(tmp_path, {"Dockerfile": "FROM x\n", "INSTALL.md": "# x\n"})
    assert D.check_manifest({"type": "docker", "dockerfile": "Dockerfile", "port": 8080}, root) == []


def test_a_good_unit_has_no_problems():
    assert D.unit_problems("[Unit]\nDescription=a\n[Service]\nExecStart=/usr/bin/node /srv/app/server.js\n"
                           "[Install]\nWantedBy=multi-user.target\n") == []
