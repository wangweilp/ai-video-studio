"""Exercise the streamed director protocol without accessing any Claude or gateway account."""
import json
import subprocess
import sys
import threading
import time

import pytest


def _child(script):
    return [sys.executable, "-u", "-c", script]


def test_claude_cli_only_exposes_public_draft_and_uses_terminal_result(isolated, monkeypatch):
    from studio import execution, llm

    public = "正式剧情草稿"
    session = "83a09099-67b6-4418-81d0-367923c13c13"
    lines = [
        {"type": "system", "subtype": "init", "session_id": session, "model": "configuration-alias", "claude_code_version": "simulated"},
        {"type": "stream_event", "event": {"type": "message_start", "message": {"model": "response-model"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "exclude internal reasoning"}}},
        {"type": "stream_event", "parent_tool_use_id": "child-run", "event": {"type": "content_block_delta",
          "delta": {"type": "text_delta", "text": "exclude child trace"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": public}}},
        {"type": "result", "session_id": session, "result": '{"story":"validated"}', "is_error": False},
        {"type": "system", "subtype": "notification"},
    ]
    source = ("import json, sys\nassert 'private prompt' not in sys.argv\n"
              "assert sys.stdin.read() == 'private prompt'\n"
              "assert '--include-partial-messages' in sys.argv\n"
              f"for line in {lines!r}: print(json.dumps(line), flush=True)")
    events, drafts = [], []
    monkeypatch.setattr(llm, "_base_command", lambda: _child(source))
    monkeypatch.setattr(llm, "_claude_env", lambda: {"ANTHROPIC_BASE_URL": "https://user:pass@example.test/messages?signature=private"})
    monkeypatch.setattr(execution, "emit", lambda kind, message, **fields: events.append((kind, message, fields)))
    monkeypatch.setattr(execution, "draft", lambda text, **fields: drafts.append((text, fields)))
    result = llm._run_cli("private prompt", None, 5)
    assert json.loads(result["result"]) == {"story": "validated"}
    assert result["session_id"] == session
    assert [row[0] for row in drafts] == [public]
    assert {row[2].get("model_source") for row in events} >= {"configuration", "response"}
    assert any(row[2].get("upstream") == "example.test" for row in events)
    assert "private prompt" not in str(events)
    assert "signature" not in str(events)


def test_auto_reports_fallback_and_explicit_claude_never_switches(isolated, monkeypatch):
    from studio import execution, llm, store

    project = store.create_project("导演通道测试")
    events, fallback = [], []
    monkeypatch.setattr(execution, "emit", lambda kind, message, **fields: events.append(kind))
    monkeypatch.setattr(llm, "claude_preflight", lambda: {"ok": True})
    monkeypatch.setattr(llm, "_call_claude_json", lambda *a, **kw: {"ok": False, "error": "临时故障", "provider": "claude"})
    def kedaya(prompt):
        fallback.append(prompt)
        return {"ok": True, "data": {"story": "ok"}, "provider": "kedaya"}
    monkeypatch.setattr(llm, "_call_kedaya_json", kedaya)
    assert llm.call_json({**project, "director_provider": "claude"}, "one")["provider"] == "claude"
    assert fallback == [] and "provider_fallback" not in events
    assert llm.call_json({**project, "director_provider": "auto"}, "two")["provider"] == "kedaya"
    assert fallback == ["two"] and events.count("provider_fallback") == 1


def test_process_stdout_is_delivered_before_exit_and_stderr_cannot_block(isolated):
    from studio import proc
    first_line = threading.Event()
    allow_exit = isolated / "exit"
    source = ("from pathlib import Path\nimport sys,time\n"
              "sys.stderr.write('x'*80000+'\\n'); sys.stderr.flush()\n"
              "print('waiting',flush=True)\n"
              f"while not Path({str(allow_exit)!r}).exists(): time.sleep(.02)\n"
              "print('done',flush=True)\n")
    def release():
        if first_line.wait(3):
            allow_exit.touch()
    helper = threading.Thread(target=release, daemon=True)
    helper.start()
    def receive(line):
        if line == "waiting":
            first_line.set()
    result = proc.run_stream(_child(source), on_line=receive, timeout=5)
    helper.join(timeout=2)
    assert result.returncode == 0 and result.stdout.splitlines() == ["waiting", "done"]
    assert result.stderr


def test_stream_timeout_kills_live_child(isolated):
    from studio import proc
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_stream(_child("import time; time.sleep(30)"), timeout=.2)


def test_final_lineage_repoints_to_the_current_regenerated_shot(api):
    from studio import pipeline
    pid = api.create()
    api.advance(pid, "done")
    first = api.get(pid, "delivery").json()
    first_shot = first["shots"][0]
    assert first_shot["lineage"]["storyboard_hash"] and first_shot["lineage"]["prompt_hash"]
    assert first["final"]["post_job_id"] and first["final"]["review_job_id"]
    for _ in range(2):
        endpoint = f"shots/{first_shot['id']}/regenerate"
        quote = api.post(pid, endpoint, {}).json()["quote"]
        api.wait(api.post(pid, endpoint, {"confirm": True, "quote_id": quote["quote_id"]}))
    api.wait(api.post(pid, "stages/post/rerun", {"confirm": True}))
    current = api.get(pid, "delivery").json()
    new_id = current["shots"][0]["job_id"]
    assert new_id and new_id != first_shot["job_id"]
    assert current["final"]["lineage"]["clips"][0]["job_id"] == new_id
    assert current["final"]["lineage"]["clips"][1]["job_id"] == first["shots"][1]["job_id"]
    assert current["history"][0]["post_job_id"] == first["final"]["post_job_id"]
    assert current["history"][0]["review_job_id"] == first["final"]["review_job_id"]


def test_story_exec_exposes_draft_before_commit_and_replays_by_cursor(client, api, isolated, monkeypatch):
    from studio import llm, store

    session = "8833f022-124e-4511-93ad-a71e1dd2e438"
    gate = isolated / "finish-director"
    story = {"one_line": "夜空", "story": "观察星空", "shots": [
        {"id": "S01", "scene": "星空", "summary": "观察", "duration": 2, "movement": "固定"},
    ]}
    starting = [
        {"type": "system", "subtype": "init", "session_id": session, "model": "configured-model"},
        {"type": "stream_event", "event": {"type": "content_block_delta",
          "delta": {"type": "text_delta", "text": "公开草稿"}}},
    ]
    source = ("import json,sys,time\nfrom pathlib import Path\nsys.stdin.read()\n"
              f"for item in {starting!r}: print(json.dumps(item),flush=True)\n"
              f"while not Path({str(gate)!r}).is_file(): time.sleep(.02)\n"
              f"print(json.dumps({{'type':'result','session_id':{session!r},'result':json.dumps({story!r})}}),flush=True)\n")
    monkeypatch.setattr(llm, "_base_command", lambda: _child(source))
    monkeypatch.setattr(llm, "call_json", lambda project, prompt, *_a, **_kw: llm._call_claude_json(project, prompt))
    pid = api.create(director_provider="claude")
    response = api.post(pid, "run", {})
    job_id = response.json()["job"]["id"]
    path = f"/api/jobs/{job_id}/execution"
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            live = client.get(path)
            assert live.status_code == 200, live.text
            snapshot = live.json()
            if any(e["step"] == "draft" and "公开草稿" in e["message"] for e in snapshot["events"]):
                break
            time.sleep(.05)
        else:
            pytest.fail("No public draft arrived before CLI exit")
        assert snapshot["job"]["status"] == "running"
        assert store.get_artifact(store.get(pid), "story") is None
    finally:
        gate.touch()
    api.wait(response)
    tail = client.get(path, params={"since": snapshot["last_id"]}).json()
    assert all(e["id"] > snapshot["last_id"] for e in tail["events"])
    assert any(e["step"] == "artifact_committed" and e["artifact_kind"] == "story" for e in tail["events"])
    assert store.get(pid)["session_id"] == session
    assert store.get_artifact(store.get(pid), "story")["one_line"] == "夜空"

