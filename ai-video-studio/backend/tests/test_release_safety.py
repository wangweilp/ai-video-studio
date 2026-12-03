import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


def test_other_process_lock_precedes_lifespan_changes(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app import main
    from studio import config
    from studio.workspace_lock import WorkspaceBusy, WorkspaceLock

    code = ("from pathlib import Path; from sys import argv\n"
            "from studio.workspace_lock import WorkspaceLock\n"
            "with WorkspaceLock(Path(argv[1])):\n print('READY', flush=True); input()\n")
    token = config.RUNTIME_DIR / "token"
    token.parent.mkdir(parents=True)
    token.write_bytes(b"first instance token")
    first = subprocess.Popen([sys.executable, "-c", code, str(config.WORKSPACE)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, cwd=Path(__file__).resolve().parents[2])
    effects = []
    monkeypatch.setattr(main, "create_token", lambda *_: effects.append("token"))
    monkeypatch.setattr(main.store, "migrate_legacy", lambda: effects.append("migration"))
    monkeypatch.setattr(main.jobs, "mark_interrupted", lambda: effects.append("job-recovery"))
    monkeypatch.setattr(main.cleanup, "run", lambda **_: effects.append("cleanup"))
    monkeypatch.setattr(main.comfyui_video, "ensure_started", lambda: effects.append("comfyui"))
    try:
        assert first.stdout.readline().strip() == "READY"
        with pytest.raises(WorkspaceBusy):
            with TestClient(main.create_app(), base_url="http://127.0.0.1:8789"):
                pytest.fail("A second server started in the same workspace")
        assert effects == [] and token.read_bytes() == b"first instance token"
        with WorkspaceLock(isolated / "unrelated"):
            pass
    finally:
        first.communicate("\n", timeout=5)
    with WorkspaceLock(config.WORKSPACE):
        pass


def test_both_windows_launchers_share_entrypoint_and_duplicate_opens_existing(isolated, monkeypatch):
    from backend import launcher
    from studio import config
    from studio.workspace_lock import WorkspaceLock, workspace_id

    assert "ai-video-studio\\launch.cmd" in (config.BASE_DIR.parent / "启动工作台.cmd").read_text(encoding="utf-8")
    assert "%~dp0launch.cmd" in (config.BASE_DIR / "启动工作台.bat").read_text(encoding="utf-8")
    assert "--dev" in (config.BASE_DIR.parent / "开发模式.cmd").read_text(encoding="utf-8")
    seen = []
    checked = []
    monkeypatch.setattr(launcher, "_already_running", lambda signature, _url: checked.append(signature) or True)
    monkeypatch.setattr(launcher.webbrowser, "open", seen.append)
    monkeypatch.setattr(launcher, "_run", lambda *_: pytest.fail("Attempted duplicate launch"))
    with WorkspaceLock(config.WORKSPACE):
        assert launcher.main([]) == 0
    assert seen == [launcher.URL]
    assert checked == [workspace_id(config.WORKSPACE)]


def test_health_identifies_the_current_workspace(client):
    from studio import config
    from studio.workspace_lock import workspace_id

    assert client.get("/api/health").json()["workspace_id"] == workspace_id(config.WORKSPACE)


def test_secret_migration_preserves_rotated_stores_and_explicit_env(isolated, monkeypatch):
    from studio import secrets

    names = secrets.NAMES
    for name in names:
        monkeypatch.delenv(name, raising=False)
    file = isolated / "legacy.env"
    source = (f"export {names[0]}='legacy-fake-value'\r\n"
              f"{names[1]}=another-legacy-fake-value\r\n"
              f"{names[2]}=previously-unused-fake-value\r\n"
              f"{names[3]}=outdated-fake-value\r\n"
              "KEEP_SETTING=true\r\n")
    file.write_bytes(source.encode())
    secrets.set(names[0], "rotated-fake-value")
    monkeypatch.setenv(names[3], "process-rotated-fake-value")

    class DummyKeyring:
        def get_password(self, _service, key):
            return "keyring-rotated-fake-value" if key == names[1] else None

        def set_password(self, _service, key, _value):
            assert key != names[1], "Legacy key must never overwrite the keyring"
            raise OSError("Use the isolated APPDATA store")

    monkeypatch.setattr(secrets, "_keyring", lambda: DummyKeyring())
    assert secrets.migrate_env_file(file) == list(names)
    assert [secrets.get(name) for name in names] == ["rotated-fake-value", "keyring-rotated-fake-value",
                                                      "previously-unused-fake-value", "process-rotated-fake-value"]
    cleaned = file.read_text(encoding="utf-8")
    assert "KEEP_SETTING=true" in cleaned and "fake-value" not in cleaned
    assert secrets.migrate_env_file(file) == []


def test_release_excludes_private_state_and_offline_restore_copies_only_material(isolated):
    from studio import release

    archive = isolated / "release.zip"
    release.package(archive)
    with ZipFile(archive) as zip_file:
        paths = zip_file.namelist()
        app = release.APP.name
        assert f"{app}/frontend/public/sop.html" in paths
        assert f"{app}/studio/secrets.py" in paths
        assert f"{app}/backend/launcher.py" in paths
        assert any(path.endswith("requirements.lock") for path in paths)
        assert not any(any(part in (".env", "local_settings.json", ".runtime", "workspace", "logs", ".venv", "static")
                           or part.startswith("_backup_") for part in Path(path).parts) for path in paths)
        assert [path for path in paths if path.endswith("sop.html")] == [f"{app}/frontend/public/sop.html"]

    source, target = isolated / "restore-source", isolated / "restore-target"
    material = Path("示例/03_视频/视频.mp4")
    files = {
        material: b"video asset", Path("示例/03_视频/second.mp4"): b"second asset",
        Path(".env"): b"untrusted fake secret", Path("示例/.studio/project.json"): b"migration metadata",
        Path("示例/03_视频/secrets.env"): b"untrusted fake secret",
        Path("示例/06_脚本/credentials.txt"): b"untrusted fake secret",
    }
    for relative, data in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (target / material).parent.mkdir(parents=True)
    (target / material).write_bytes(b"current asset")
    assert release.restore_materials(source, target) == 1
    assert (target / material).read_bytes() == b"current asset"
    assert (target / "示例/03_视频/second.mp4").read_bytes() == b"second asset"
    assert not any((target / rel).exists() for rel in list(files)[2:])
    assert all((source / rel).read_bytes() == data for rel, data in files.items())
