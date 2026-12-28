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


def test_smoke_requests_are_checked_and_sent_without_following_redirects():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from factory import deploy as D
    assert D.smoke_problems({"smoke": [{"path": "notes"}, {"path": "/x", "method": "BREW"}]}) == [
        "smoke[0]: path deve iniziare con /", "smoke[1]: metodo non valido"]
    assert D.smoke_problems({"smoke": [{"method": "POST", "path": "/notes", "json": {"t": 1}, "status": 302}]}) == []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.server.got = self.rfile.read(n)
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code, _ = D._request(f"http://127.0.0.1:{srv.server_address[1]}/notes", "POST", {"title": "x"})
        assert code == 302 and srv.got == b'{"title": "x"}'
    finally:
        srv.shutdown()


def test_the_dev_box_follows_the_detected_runtime():
    from factory.overseer.devbox import image_for
    assert image_for("python:3.12-slim") == "python:3.12"
    assert image_for("node:22-alpine3.20") == "node:22"
    assert image_for("golang:1.23-alpine") == "golang:1.23"
    assert image_for("php:8.3-cli") is None and image_for(None) is None


def test_the_trial_runs_the_install_script_the_instructions_give(tmp_path):
    from factory import deploy as D
    (tmp_path / "deploy").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "deploy" / "install.sh").write_text("echo")
    (tmp_path / "tests" / "reinstall.sh").write_text("echo")
    (tmp_path / "INSTALL.md").write_text("Run `sudo sh deploy/install.sh`.")
    m = {"type": "vm", "os_image": "ubuntu:24.04", "install": "sh deploy/install.sh", "start": "sh x", "port": 8000}
    assert D.check_manifest(m, tmp_path) == []
    assert "non compare" in D.check_manifest({**m, "install": "sh tests/reinstall.sh"}, tmp_path)[0]
