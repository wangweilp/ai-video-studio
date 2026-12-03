"""Execution replay, sanitization, evidence and durable history checks."""

import asyncio
import json

from httpx import Response


def _run(api, pid, worker, kind="test_execution"):
    from studio import jobs

    job = jobs.submit(kind, pid, worker, label="Isolated execution")
    return api.wait(Response(status_code=202, json={"job": job}))


def test_trace_is_redacted_and_replays_project_and_tool_attempts(client, api):
    from studio import execution

    pid = api.create()

    def worker(ctx):
        execution.emit("tool_started", "参考 https://host.invalid/result?signature=secret-signed-url",
                       tool="claude_code", stage="story", shot_id="S01", task_id="manual_task",
                       attempt_id="att_a", api_key="private-key", reasoning="internal chain of thought")
        execution.draft("visible first", attempt_id="att_a", tool="claude_code")
        execution.draft("visible final", attempt_id="att_a", tool="claude_code")
        execution.emit("tool_finished", "Bearer secret-token-with-hyphens", attempt_id="att_a",
                       model="claude-example", status="ok")
        ctx.set_ref(type="seedance", task_id="external_34", signed_url="https://private.invalid/token=secret")
        ctx.set_ref(type="seedance", task_id="external_34", signed_url="https://private.invalid/token=newsecret")
        return {"ok": True, "output_url": "https://private.invalid/?secret=not-exportable"}

    job = _run(api, pid, worker)
    base = f"/api/jobs/{job['id']}/execution"
    response = client.get(base)
    payload = response.json()
    assert response.status_code == 200
    assert payload["job"]["stage"] == "story" and payload["job"]["shot_id"] == "S01"
    assert payload["job"]["upstream_task_id"] == "external_34"
    assert payload["job"]["attempt_no"] == 1
    assert [event["step"] for event in payload["events"]][0:2] == ["queued", "started"]
    assert payload["events"][-1]["step"] == "done"
    assert len([event for event in payload["events"] if event["step"] == "upstream_linked"]) == 1
    assert "visible final" in [event["message"] for event in payload["events"] if event["step"] == "draft"]
    assert any(a.get("attempt_id") == "att_a" and a["model"] == "claude-example" for a in payload["attempts"])
    assert "secret-signed-url" not in response.text and "internal chain" not in response.text
    exported = client.get(base + "/export")
    assert exported.headers.get("content-disposition", "").startswith("attachment")
    assert "private.invalid" not in exported.text and "private-key" not in exported.text
    assert "provider_ref" not in exported.text and "output_url" not in exported.text

    first = client.get(base, params={"limit": 2}).json()
    rest = client.get(base, params={"since": first["last_id"]}).json()
    assert first["has_more"] and not rest["has_more"]
    assert first["events"] + rest["events"] == payload["events"]
    trail = api.get(pid, "execution", params={"stage": "story", "shot_id": "S01", "task_id": "external_34"}).json()
    assert [row["id"] for row in trail["jobs"]] == [job["id"]]
    assert trail["events"] == payload["events"]
    assert not api.get(pid, "execution", params={"stage": "video_prompts"}).json()["jobs"]

    async def request_stream():
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": base + "/stream", "raw_path": (base + "/stream").encode(),
            "query_string": b"", "root_path": "", "client": ("127.0.0.1", 10000), "server": ("127.0.0.1", 8789),
            "headers": [(b"host", b"127.0.0.1:8789"), (b"last-event-id", str(first["last_id"]).encode())],
        }
        disconnected = asyncio.Event()
        chunks = []

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message.get("body"):
                chunks.append(message["body"].decode())
                disconnected.set()

        await asyncio.wait_for(client.app(scope, receive, send), 3)
        return chunks[0]

    wire = asyncio.run(request_stream())
    assert f"id: {payload['last_id']}" in wire
    replay = json.loads(next(line[6:] for line in wire.splitlines() if line.startswith("data: ")))
    assert replay["events"] == rest["events"]


def test_render_evidence_is_scoped_and_historical_output_never_silently_changes(client, api):
    from studio import execution, store
    from studio.tools import artifact_io, media

    pid = api.create()

    def worker(ctx):
        project = store.get(pid)
        work = store.work_dir(project, ctx.id)
        src = work / "verified_frame.jpg"
        result = media.run(["-f", "lavfi", "-i", "color=blue:s=64x64", "-frames:v", "1", str(src)])
        assert result["ok"], result
        assert execution.frame(src, 101, 3, first_frame=101, frame_time=0, fps=24, shot_id="S01", tool="blender")
        blend = work / "diagnostic.blend"
        blend.write_bytes(b"BLENDER-v503")
        assert execution.scene(blend, shot_id="S01", tool="blender")
        path = store.write_text(project, "06_脚本/执行产物.md", "original")
        execution.emit("artifact", "结果已保存", output_path=store.rel_of(project, path),
                       artifact_hash=artifact_io.sha256_file(path), artifact_kind="markdown")
        return {"ok": True}

    job = _run(api, pid, worker)
    base = f"/api/jobs/{job['id']}/execution"
    items = {item["kind"]: item for item in client.get(base).json()["artifacts"]}
    assert items["frame"]["frame"] == 101 and items["frame"]["total"] == 3
    response = client.get(items["frame"]["url"])
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert response.content.startswith(b"\xff\xd8")
    assert client.get(items["scene"]["url"]).headers["content-disposition"].startswith("attachment")
    assert client.get(items["frame"]["url"].replace(job["id"], "job_wrong")).status_code == 404
    assert api.get(pid, "file", params={"path": f".studio/execution/{job['id']}/{items['frame']['id']}.jpg"}).status_code == 403
    assert items["output"]["available"] and client.get(items["output"]["url"]).text == "original"
    store.write_text(store.get(pid), "06_脚本/执行产物.md", "changed")
    assert client.get(items["output"]["url"]).status_code == 404
    output = next(item for item in client.get(base).json()["artifacts"] if item["kind"] == "output")
    assert not output["available"] and output["url"] is None


def test_execution_attempt_lineage_restores_job_history(client, api, monkeypatch):
    from studio import execution, jobs, store

    pid = api.create()
    original = "job_restart_trace"
    with store.tx() as tx:
        tx.execute("INSERT INTO jobs(id,project_id,kind,status,created_at,provider_ref) VALUES(?,?,?,?,?,?)",
                   (original, pid, "video", "interrupted", store.now_iso(), '{"type":"mock_resume","task_id":"existing"}'))
    execution.emit_for(original, "interrupted", "Interrupted", stage="videos", task_id="existing")
    monkeypatch.setitem(jobs.RESUMERS, "mock_resume", lambda ctx, ref: {"ok": True})
    resumed = api.wait(client.post(f"/api/jobs/{original}/resume"))
    payload = client.get(f"/api/jobs/{resumed['id']}/execution").json()
    assert payload["job"]["root_job_id"] == original
    assert payload["job"]["previous_job_id"] == original and payload["job"]["attempt_no"] == 2
    assert [attempt["job_id"] for attempt in payload["attempts"]] == [original, resumed["id"]]
    history = api.get(pid, "execution", params={"limit": 1}).json()
    assert history["next_before"] is not None
    prior = api.get(pid, "execution", params={"limit": 1, "before": history["next_before"]}).json()
    assert prior["jobs"][0]["id"] == original and prior["next_before"] is None

