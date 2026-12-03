import json
import os
import time
import uuid
from types import SimpleNamespace


def _generate_png(path, color):
    from studio.tools import media

    info = media.run(["-f", "lavfi", "-i", f"color=c={color}:s=16x16", "-frames:v", "1", str(path)])
    assert info["ok"], info


def test_codex_copies_proven_result_and_never_deletes_shared_images(api, isolated, monkeypatch, png_bytes):
    from studio import cleanup, config, proc, store
    from studio.tools import artifact_io, image_codex

    shared = isolated / "codex-images"
    shared.mkdir()
    other_old = shared / "other-session-old.png"
    other_old.write_bytes(png_bytes)
    eight_days_ago = time.time() - 8 * 86400
    os.utime(other_old, (eight_days_ago, eight_days_ago))
    own = shared / "this-invocation.png"
    other_new = shared / "concurrent-session.png"
    monkeypatch.setattr(config, "IMAGE_PROVIDER", "codex")
    monkeypatch.setattr(config, "CODEX_BIN", "mock-codex")

    def run(command, on_line, **_kwargs):
        assert command[0] == "mock-codex"
        _generate_png(own, "red")
        _generate_png(other_new, "blue")
        event = {"type": "item.completed", "item": {"type": "image_generation", "output_path": str(own)}}
        on_line(json.dumps(event))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(proc, "run_stream", run)
    baseline = artifact_io.sha256_file(other_old)
    cleanup.run(startup=True)
    pid = api.create()
    project = store.get(pid)
    task = image_codex.create_task(project, "02_图片/实测.png", "用于归属验证", shot_id="S03")
    job = api.wait(api.post(pid, "image-tasks/run", {"task_id": task["id"]}))
    originals = {p.name: artifact_io.sha256_file(p) for p in (other_old, other_new, own)}
    cleanup.run()
    assert {p.name: artifact_io.sha256_file(p) for p in shared.iterdir()} == originals
    assert originals[other_old.name] == baseline
    result = store.get_image_task(project, task["id"])
    assert image_codex.task_ready(project, result)
    assert artifact_io.sha256_file(store.safe_path(project, task["target"])) == originals[own.name]
    assert artifact_io.read_meta(store.safe_path(project, task["target"]))["job_id"] == job["id"]
    event = next(event for event in store.read_events(project) if event["event"] == "image_generation_started")
    assert event["data"]["project_id"] == pid
    assert event["data"]["shot_id"] == "S03"
    assert event["data"]["task_id"] == task["id"]
    assert event["data"]["execution_id"] == result["execution_id"]


def test_agents_text_does_not_auto_claim_a_shared_result(api, isolated, monkeypatch):
    from studio import config, proc, store
    from studio.tools import artifact_io, image_codex

    shared = isolated / "codex-images"
    shared.mkdir()
    monkeypatch.setattr(config, "IMAGE_PROVIDER", "codex")
    monkeypatch.setattr(config, "CODEX_BIN", "mock-codex")

    thread_id = str(uuid.uuid4())

    def run(command, on_line, **_kwargs):
        assert command[0] == "mock-codex"
        on_line(json.dumps({"type": "thread.started", "thread_id": thread_id}))
        _generate_png(shared / "alpha.png", "red")
        _generate_png(shared / "beta.png", "blue")
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": str(shared / "alpha.png")}}
        on_line(json.dumps(event))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(proc, "run_stream", run)
    pid = api.create()
    project = store.get(pid)
    first = image_codex.create_task(project, "02_图片/首帧.png", "首帧")
    second = image_codex.create_task(project, "02_图片/尾帧.png", "尾帧")
    job = api.wait(api.post(pid, "image-tasks/run", {"task_id": first["id"]}))
    task = next(task for task in api.get(pid, "image-tasks").json()["tasks"] if task["id"] == first["id"])
    assert not task["ready"] and {c["name"] for c in task["candidates"]} == {"alpha.png", "beta.png"}
    chosen = next(c for c in task["candidates"] if c["name"] == "beta.png")
    assert api.post(pid, f"image-tasks/{second['id']}/bind", {"candidate_id": chosen["candidate_id"]}).status_code == 404
    response = api.post(pid, f"image-tasks/{first['id']}/bind", {"candidate_id": chosen["candidate_id"]})
    assert response.status_code == 200, response.text
    assert artifact_io.sha256_file(shared / "beta.png") == artifact_io.sha256_file(store.safe_path(project, first["target"]))
    assert chosen["job_id"] == job["id"] and chosen["codex_thread_id"] == thread_id
    meta = artifact_io.read_meta(store.safe_path(project, first["target"]))
    assert (meta["job_id"], meta["codex_thread_id"]) == (job["id"], thread_id)


def test_stream_thread_and_same_named_shots_are_kept_per_job_and_project(api, monkeypatch):
    from pathlib import Path

    from studio import config, execution, jobs, proc, store
    from studio.tools import artifact_io, image_codex

    monkeypatch.setattr(config, "IMAGE_PROVIDER", "codex")
    monkeypatch.setattr(config, "CODEX_BIN", "mock-codex")
    observed = []
    emit = execution.emit

    def record(step, message, **fields):
        if step == "codex.thread_started":
            observed.append((jobs.current().project_id, jobs.current().id, fields["task_id"], fields["thread_id"]))
        return emit(step, message, **fields)

    monkeypatch.setattr(execution, "emit", record)
    plans = []
    for name, color in (("甲", "red"), ("乙", "blue")):
        pid = api.create(title=name)
        project = store.get(pid)
        task = image_codex.create_task(project, "03_视频/S01_同名/参考图/首帧.png", color, shot_id="S01")
        plans.append((project, task, str(uuid.uuid4()), color))
    by_project = {project["id"]: (task, thread_id, color) for project, task, thread_id, color in plans}
    false_id = str(uuid.uuid4())

    def run(_command, *, on_line, cwd, **_kwargs):
        active = jobs.current()
        project = store.get(active.project_id)
        task, thread_id, color = by_project[active.project_id]
        on_line(json.dumps({"type": "agent_message", "thread_id": false_id, "text": "synthetic private output"}))
        on_line(json.dumps({"type": "thread.started", "thread_id": "invalid-id"}))
        on_line(json.dumps({"type": "thread.started", "thread_id": thread_id}))
        # The ID must be published before the mocked stream returns its image.
        assert observed[-1] == (active.project_id, active.id, task["id"], thread_id)
        assert store.get_image_task(project, task["id"])["codex_thread_id"] == thread_id
        image = Path(cwd) / "image.png"
        _generate_png(image, color)
        on_line(json.dumps({"type": "item.completed", "item": {"type": "image_generation", "path": "image.png"}}))
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(proc, "run_stream", run)
    results = [api.post(project["id"], "image-tasks/run", {"task_id": task["id"]})
               for project, task, _, _ in plans]
    finished = [api.wait(response) for response in results]
    hashes = set()
    for (project, task, thread_id, _), job in zip(plans, finished):
        output = store.safe_path(project, task["target"])
        data = artifact_io.read_meta(output)
        assert (data["job_id"], data["task_id"], data["codex_thread_id"]) == (job["id"], task["id"], thread_id)
        hashes.add(data["sha256"])
    assert len(hashes) == 2
    assert false_id not in [thread_id for _, _, _, thread_id in observed]


def test_manual_scan_exposes_ambiguous_choices_without_touching_inputs(api):
    from studio import store
    from studio.tools import artifact_io, image_codex

    pid = api.create()
    project = store.get(pid)
    task = image_codex.create_task(project, "02_图片/首帧.png", "首帧")
    folder = store.safe_path(project, f"{image_codex.PENDING_DIR}/{task['id']}")
    _generate_png(folder / "blue.png", "blue")
    _generate_png(folder / "red.png", "red")
    user_note = folder / "请勿删除.txt"
    user_note.write_text("用户备注", encoding="utf-8")
    baseline = {f.name: artifact_io.sha256_file(f) for f in folder.iterdir()}
    reply = api.post(pid, "scan-images")
    assert reply.json()["completed"] == [] and reply.json()["warnings"]
    choices = api.get(pid, "image-tasks").json()["tasks"][0]["candidates"]
    assert len(choices) == 2
    assert api.post(pid, f"image-tasks/{task['id']}/bind", {"candidate_id": choices[0]["candidate_id"]}).status_code == 200
    assert {f.name: artifact_io.sha256_file(f) for f in folder.iterdir()} == baseline
