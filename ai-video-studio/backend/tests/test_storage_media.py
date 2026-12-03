import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest


def test_concurrent_increment_and_wal(isolated):
    from studio import store

    first = store.create_project("并发记账")
    second = store.create_project("同时写入")

    def increment(worker):
        for _ in range(20):
            store.increment(first["id"], "video_spent", 0.25)
            store.increment(second["id"], "video_spent", 0.5)

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(increment, range(20)))
    assert store.conn().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store.get(first["id"])["video_spent"] == 100
    assert store.get(second["id"])["video_spent"] == 200


def test_legacy_migration_is_atomic_idempotent_and_adopts_media(isolated):
    from studio import config, pipeline, store
    from studio.tools import artifact_io, media

    root = config.WORKSPACE / "旧项目"
    old = root / ".studio"
    old.mkdir(parents=True)
    shot = {"id": "S01", "shot": "1", "scene": "土 星", "duration": 1, "summary": "土星"}
    data = {
        "project.json": {"id": "legacy", "title": "旧项目", "video_provider": "blender", "stage": "videos"},
        "artifacts.json": {"story": {"story": "土星", "shots": [shot]}, "storyboard": {"shots": [shot]},
                           "video_prompts": {"shots": [{"id": "S01", "prompt": "土星"}]}},
        "shots.json": [shot],
    }
    for name, value in data.items():
        (old / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    (old / "chat.jsonl").write_text('{"role":"user","content":"legacy"}\n[]\n', encoding="utf-8")
    movie = root / "03_视频" / "土星_1" / "视频_S01.mp4"
    movie.parent.mkdir(parents=True)
    result = media.run(["-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24", "-t", "1", str(movie)])
    assert result["ok"], result

    assert store.migrate_legacy() == ["旧项目"]
    assert store.migrate_legacy() == []
    project = store.get("legacy")
    assert len(store.read_chat(project)) == 1
    assert len(store.artifact_versions(project, "storyboard")) == 1
    assert store.get_artifact(project, "shots")[0]["folder"] == "土星_1"
    assert all((old / f"{name}.bak").is_file() and not (old / name).exists() for name in data)
    assert artifact_io.read_meta(movie)["source_hash"] == "legacy"
    assert pipeline.stage_checks(project)["videos"]["ok"]
    updated = store.get_artifact(project, "shots")
    updated[0]["duration"] = 2
    pipeline.update_shots(project["id"], updated, project["rev"])
    assert "videos" in pipeline.stale_stages(store.get(project["id"]))


def test_legacy_import_can_retry_after_database_failure(isolated, monkeypatch):
    from studio import config, store

    old = config.WORKSPACE / "legacy-retry" / ".studio"
    old.mkdir(parents=True)
    (old / "project.json").write_text('{"id":"retry","title":"legacy-retry"}', encoding="utf-8")
    (old / "artifacts.json").write_text('{"story":{"story":"test"}}', encoding="utf-8")
    real = store.put_artifact

    def fail(*_args):
        raise RuntimeError("test-induced rollback")

    with monkeypatch.context() as patch:
        patch.setattr(store, "put_artifact", fail)
        with pytest.raises(RuntimeError, match="test-induced rollback"):
            store.migrate_legacy()
    assert store.get("retry") is None
    assert (old / "project.json").exists()
    assert store.put_artifact is real
    assert store.migrate_legacy() == ["legacy-retry"]


def test_legacy_resume_after_interrupted_sidecar_adoption(isolated, monkeypatch):
    from studio import config, pipeline, store

    old = config.WORKSPACE / "legacy-sidecar" / ".studio"
    old.mkdir(parents=True)
    (old / "project.json").write_text('{"id":"legacy-sidecar","title":"sidecar"}', encoding="utf-8")
    (old / "chat.jsonl").write_text('{"role":"user","content":"only one"}\n', encoding="utf-8")
    (old / "chat.jsonl.bak").write_text("preexisting backup", encoding="utf-8")

    def fail(_project):
        raise OSError("test-induced media interruption")

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "adopt_legacy_media", fail)
        with pytest.raises(OSError, match="media interruption"):
            store.migrate_legacy()
    assert store.get("legacy-sidecar")["_legacy_media_pending"]
    assert (old / "project.json").exists()
    store.migrate_legacy()
    project = store.get("legacy-sidecar")
    assert not project["_legacy_media_pending"]
    assert len(store.read_chat(project)) == 1
    assert (old / "project.json.bak").is_file()
    assert (old / "chat.jsonl.bak").read_text(encoding="utf-8") == "preexisting backup"
    assert len(list(old.glob("chat.jsonl.*.bak"))) == 1


def test_video_rejects_html_and_truncated_faststart_mp4(isolated):
    from studio.tools import artifact_io, media

    html = isolated / "error.mp4"
    html.write_text("<html>provider error</html>", encoding="utf-8")
    with pytest.raises(artifact_io.InvalidArtifact):
        artifact_io.validate_video(html)

    source = isolated / "healthy.mp4"
    result = media.run(["-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24", "-t", "2",
                        "-movflags", "+faststart", str(source)])
    assert result["ok"], result
    assert artifact_io.validate_video(source, 2)["ok"]
    cut = isolated / "truncated.mp4.part"
    video = source.read_bytes()
    cut.write_bytes(video[: len(video) * 2 // 3])
    out = isolated / "truncated.mp4"
    with pytest.raises(artifact_io.InvalidArtifact):
        artifact_io.finalize(cut, out, "video", expect_duration=2)
    assert not cut.exists() and not out.exists()


def test_cleanup_preserves_selected_audio_and_then_purges_expired_trash(isolated, monkeypatch):
    from studio import cleanup, defaults, store
    from studio.tools import artifact_io

    monkeypatch.setattr(defaults, "CANDIDATE_KEEP", 1)
    p = store.create_project("回收测试")
    old_part = artifact_io.part_path(store.safe_path(p, "03_视频/cancelled"))
    old_part.write_bytes(b"broken")
    work = artifact_io.part_path(store.work_dir(p, "job_leftovers") / "tmp")
    work.write_bytes(b"temporary")
    unmanaged_part = store.safe_path(p, "03_视频/user-created.part")
    unmanaged_part.write_bytes(b"unowned")
    replaced = artifact_io.part_path(store.safe_path(p, "03_视频/replaced"))
    replacement = replaced.with_name("user-replacement")
    replacement.write_bytes(b"file from another process")
    os.replace(replacement, replaced)
    unmanaged_work = store.safe_path(p, ".studio/work/foreign")
    unmanaged_work.mkdir()
    (unmanaged_work / "other.part").write_bytes(b"foreign process")
    codex_file = isolated / "codex-images" / "old.png"
    codex_file.parent.mkdir()
    codex_file.write_bytes(b"old cache")
    stale = time.time() - 8 * 86400
    os.utime(codex_file, (stale, stale))

    def candidate(name, old=False, suffix=".mp3", owned=True):
        rel = f"04_声音/配乐/{name}{suffix}"
        path = store.safe_path(p, rel)
        path.write_bytes(name.encode())
        item = {"path": rel}
        if old:
            item["created_at"] = "2000-01-01T00:00:00Z"
        store.add_candidate(p, "music", item, owned=owned)
        return path, rel

    picked_path, picked = candidate("selected", old=True)
    expired, _ = candidate("expired", old=True, suffix=".aac")
    overflow, _ = candidate("overflow")
    fresh, _ = candidate("fresh")
    external, _ = candidate("external", old=True, owned=False)
    store.patch(p["id"], music=picked)
    result = cleanup.run(startup=True)
    assert not result["warnings"], result
    assert (result["parts"], result["work_dirs"], result["codex_files"], result["candidates"]) == (2, 1, 0, 2)
    assert result["reclaimed_bytes"] == len(b"brokentemporary")
    assert codex_file.read_bytes() == b"old cache"
    assert unmanaged_part.read_bytes() == b"unowned"
    assert replaced.read_bytes() == b"file from another process"
    assert (unmanaged_work / "other.part").read_bytes() == b"foreign process"
    assert external.read_bytes() == b"external"
    assert picked_path.exists() and fresh.exists() and not expired.exists() and not overflow.exists()
    assert len(store.list_candidates(p, ["music"])) == 3
    trash = list(store.safe_path(p, ".studio/trash").iterdir())
    assert len(trash) == 2
    earlier = time.time() - 31 * 86400
    for path in trash:
        os.utime(path, (earlier, earlier))
    assert cleanup.run()["trash_files"] == 2


def test_cleanup_skips_a_projects_active_job_work_files(isolated):
    from studio import cleanup, jobs, store
    from studio.tools import artifact_io

    jobs.mark_interrupted()
    project = store.create_project("工作文件保护")
    active = threading.Event()
    released = threading.Event()
    path = artifact_io.part_path(store.work_dir(project, "codex_active") / "render")
    path.write_bytes(b"in progress")

    def run_job(ctx):
        active.set()
        while not released.wait(timeout=0.05):
            ctx.check_cancel()

    job = jobs.submit("test", project["id"], run_job, exclusive=True)
    try:
        assert active.wait(timeout=3)
        result = cleanup.run(startup=True)
        assert result["parts"] == 0 and path.read_bytes() == b"in progress"
    finally:
        released.set()
        jobs.shutdown(3)
    assert jobs.get(job["id"])["status"] in {"done", "cancelled"}
    assert cleanup.run(startup=True)["work_dirs"] == 1


def test_schema_normalizes_duplicate_ids_duration_and_negative_movement():
    from studio import schema

    shots, notes = schema.normalize_shots([{"id": "S01", "duration": "4 秒", "movement": "不要推近"},
                                           {"id": "S01", "duration": "4.5s"}])
    assert [s["id"] for s in shots] == ["S01", "S02"]
    assert [s["duration"] for s in shots] == [4, 4.5]
    assert shots[0]["movement_type"] == "static"
    assert notes
