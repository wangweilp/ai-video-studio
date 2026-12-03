"""Simulated Seedance billing failures and isolated shot regeneration."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def seedance(client, api, isolated, monkeypatch):
    from studio import billing, config
    from studio.tools import media, video_providers, video_seedance

    sample = isolated / "seedance-result.mp4"
    result = media.run(["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-t", "1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample)])
    assert result["ok"], result
    caps = video_providers.Capabilities(False, False, True, (1, 15), cost_per_sec=2)
    provider = video_providers.Provider("seedance", "Fake Cloud", "Fake", "offline", "cloud", caps,
                                       video_seedance.generate)
    registry = video_providers._registry
    status = video_providers.status
    monkeypatch.setattr(video_providers, "_registry", lambda: {**registry(), "seedance": provider})
    monkeypatch.setattr(video_providers, "status", lambda pid: {"available": True, "message": "offline"}
                        if pid == "seedance" else status(pid))
    monkeypatch.setattr(config, "SEEDANCE_PRICE", 2)
    monkeypatch.setattr(config, "ark_key", lambda: "")
    monkeypatch.setattr(config, "video_key", lambda: "fake-key")
    monkeypatch.setattr(config, "KEDAYA_BASE", "https://seedance.invalid")
    monkeypatch.setenv("SEEDANCE_IDEMPOTENCY_HEADER", "Idempotency-Key")
    state = {"pid": None, "lost_receipt": False, "fail_download": False,
             "creates": [], "queries": [], "downloads": [], "sample": sample}
    issued_ids = {}

    def respond(request):
        if request.method == "POST":
            orders = billing.list_orders(state["pid"])
            sending = [o for o in orders if o["delivery_state"] == "submitting"]
            assert len(sending) == 1
            assert sending[0]["reserved"] == 2
            expected_header = sending[0]["ref"]["connection"]["idempotency_header"]
            assert request.headers.get("Idempotency-Key") == (sending[0]["id"] if expected_header else None)
            task_id = issued_ids.setdefault(sending[0]["id"], f"task-{len(issued_ids) + 1}")
            state["creates"].append((task_id, json.loads(request.content), sending[0]["id"]))
            if state["lost_receipt"]:
                state["lost_receipt"] = False
                raise httpx.ReadError("mock provider accepted but receipt was lost", request=request)
            return httpx.Response(201, json={"id": task_id})
        task_id = request.url.path.rsplit("/", 1)[-1]
        if request.url.host == "seedance.invalid":
            state["queries"].append(task_id)
            return httpx.Response(200, json={"status": "succeeded", "content": {"video_url": f"https://cdn.invalid/{task_id}"}})
        state["downloads"].append(task_id)
        if state["fail_download"]:
            state["fail_download"] = False
            raise httpx.ReadError("mock interrupted download", request=request)
        return httpx.Response(200, content=sample.read_bytes(), headers={"Content-Type": "video/mp4"})

    client_class = httpx.Client
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(video_seedance.httpx, "Client", lambda **kw: client_class(transport=transport, **kw))

    def project(**fields):
        pid = api.create(video_provider="seedance", **fields)
        state["pid"] = pid
        api.advance(pid, "videos")
        return pid

    state["project"] = project
    return state


def _quote(api, pid, shot="S01"):
    response = api.post(pid, f"shots/{shot}/regenerate", {"confirm": False})
    assert response.status_code == 200, response.text
    return response.json()["quote"]


def _confirm(api, pid, quote, shot="S01", **kw):
    return api.post(pid, f"shots/{shot}/regenerate", {"confirm": True, "quote_id": quote["quote_id"], **kw})


def test_lost_receipt_holds_budget_and_requires_separate_approval(client, api, seedance):
    pid = seedance["project"](budget=3)
    seedance["lost_receipt"] = True
    api.wait(_confirm(api, pid, _quote(api, pid)), expected="failed")
    book = api.get(pid, "billing").json()
    order = book["orders"][0]
    assert order["delivery_state"] == "unknown_submission"
    assert order["reserved"] == 2
    assert book["pending_reconciliation"] == 2
    assert book["spent"] == 0
    assert book["available"] == 1
    assert order["remote_id"] is None
    assert _confirm(api, pid, _quote(api, pid), accept_unresolved=True).status_code == 409
    assert len(seedance["creates"]) == 1

    rev = api.summary(pid)["rev"]
    assert client.patch(f"/api/projects/{pid}", json={"rev": rev, "budget": 5}).status_code == 200
    quote = _quote(api, pid)
    assert quote["unresolved_order_ids"] == [order["id"]]
    assert _confirm(api, pid, quote).status_code == 409
    assert len(seedance["creates"]) == 1
    api.wait(_confirm(api, pid, quote, accept_unresolved=True))
    book = api.get(pid, "billing").json()
    assert len({create[2] for create in seedance["creates"]}) == 2
    assert book["spent"] == 2 and book["reserved"] == 2 and book["available"] == 1
    assert api.post(pid, f"billing/{order['id']}/reconcile",
                    {"confirm": True, "disposition": "not_charged"}).status_code == 200
    assert api.get(pid, "billing").json()["available"] == 3


def test_download_failure_resumes_original_remote_once(api, seedance):
    pid = seedance["project"](budget=3)
    seedance["fail_download"] = True
    api.wait(_confirm(api, pid, _quote(api, pid)), expected="failed")
    book = api.get(pid, "billing").json()
    order = book["orders"][0]
    assert order["remote_id"] == "task-1"
    assert order["delivery_state"] == "remote_completed"
    assert book["estimated_incurred"] == 2 and book["spent"] == 0 and book["available"] == 1
    blocked = _confirm(api, pid, _quote(api, pid))
    assert blocked.status_code == 409
    assert blocked.json()["quote"]["recovery_order_ids"] == [order["id"]]
    uri = f"billing/{order['id']}/resume"
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: api.post(pid, uri), range(2)))
    assert sorted(r.status_code for r in responses) == [202, 409]
    api.wait(next(r for r in responses if r.status_code == 202))
    book = api.get(pid, "billing").json()
    assert book["orders"][0]["delivery_state"] == "delivered"
    assert book["orders"][0]["settled"] == 2
    assert book["spent"] == 2 and book["reserved"] == 0
    assert len(seedance["creates"]) == 1
    assert seedance["downloads"] == ["task-1", "task-1"]


def test_unknown_order_can_recover_with_same_supported_key(api, seedance):
    pid = seedance["project"](budget=2)
    seedance["lost_receipt"] = True
    api.wait(_confirm(api, pid, _quote(api, pid)), expected="failed")
    order = api.get(pid, "billing").json()["orders"][0]
    assert order["can_resume"]
    api.wait(api.post(pid, f"billing/{order['id']}/resume"))
    assert len(seedance["creates"]) == 2
    assert seedance["creates"][0] == seedance["creates"][1]
    book = api.get(pid, "billing").json()
    assert book["spent"] == 2 and book["reserved"] == 0 and len(book["orders"]) == 1


def test_unknown_order_without_idempotency_requires_portal_reconciliation(api, seedance, monkeypatch):
    monkeypatch.delenv("SEEDANCE_IDEMPOTENCY_HEADER")
    pid = seedance["project"](budget=2)
    seedance["lost_receipt"] = True
    api.wait(_confirm(api, pid, _quote(api, pid)), expected="failed")
    order = api.get(pid, "billing").json()["orders"][0]
    assert not order["can_resume"] and order["can_reconcile"]
    uri = f"billing/{order['id']}"
    assert api.post(pid, f"{uri}/resume").status_code == 409
    response = api.post(pid, f"{uri}/reconcile", {
        "confirm": True, "disposition": "attach", "remote_id": "task-1",
    })
    assert response.status_code == 200, response.text
    api.wait(api.post(pid, f"{uri}/resume"))
    assert len(seedance["creates"]) == 1 and seedance["downloads"] == ["task-1"]
    assert api.get(pid, "billing").json()["spent"] == 2


def test_published_order_is_reconciled_offline_once(api, seedance, monkeypatch):
    from studio import billing, store
    from studio.tools import artifact_io

    pid = seedance["project"](budget=3)
    original = billing.delivered

    def interrupt_after_publish(_order_id):
        raise RuntimeError("mock process exit after publishing file and sidecar")

    monkeypatch.setattr(billing, "delivered", interrupt_after_publish)
    api.wait(_confirm(api, pid, _quote(api, pid)), expected="failed")
    book = api.get(pid, "billing").json()
    order = book["orders"][0]
    project = store.get(pid)
    path = store.safe_path(project, order["ref"]["output"])
    assert path.is_file() and artifact_io.read_meta(path)["order_id"] == order["id"]
    assert book["spent"] == 0 and book["reserved"] == 2
    counts = (len(seedance["creates"]), len(seedance["queries"]), len(seedance["downloads"]))
    monkeypatch.setattr(billing, "delivered", original)
    assert billing.recover_published() == 1
    assert billing.recover_published() == 0
    assert api.get(pid, "billing").json()["spent"] == 2
    assert counts == (len(seedance["creates"]), len(seedance["queries"]), len(seedance["downloads"]))


@pytest.mark.parametrize("valid_payload", [True, False])
def test_restart_between_replacing_video_and_sidecar_repairs_it_offline(api, seedance, monkeypatch, valid_payload):
    from studio import billing, jobs, pipeline, store
    from studio.tools import artifact_io

    class SimulatedPowerLoss(BaseException):
        pass

    pid = seedance["project"](budget=3)
    project = store.get(pid)
    item = pipeline._video_items(project)[0]
    target = pipeline._clip_path(project, item)
    source = pipeline._video_source(project, item)
    job_id = "job_crash_before_sidecar"
    with store.tx() as db:
        db.execute("INSERT INTO jobs(id,project_id,kind,status,created_at) VALUES (?,?,?,?,?)",
                   (job_id, pid, "video", "running", store.now_iso()))
    order_id = billing.reserve(pid, job_id, [{
        "id": item["id"], "provider": "seedance", "source": source, "cost": 2,
        "ref": {"type": "seedance", "output": store.rel_of(project, target)},
    }])[item["id"]]
    billing.sending(order_id)
    billing.accepted(order_id, "paid-original-task")
    billing.remote_completed(order_id)
    source_temp = store.work_dir(project, job_id) / "valid-source.mp4.part"
    shutil.copyfile(seedance["sample"], source_temp)
    sidecar = artifact_io.meta_path(target)
    original_replace = artifact_io.os.replace

    def replace(from_path, to_path):
        if Path(to_path) == sidecar:
            raise SimulatedPowerLoss()
        return original_replace(from_path, to_path)

    with monkeypatch.context() as crash:
        crash.setattr(artifact_io.os, "replace", replace)
        with pytest.raises(SimulatedPowerLoss):
            artifact_io.finalize(source_temp, target, "video", 1, order_id=order_id, source_hash=source)
    assert target.is_file() and not sidecar.exists()
    assert artifact_io.staged_meta_path(target).is_file()
    if not valid_payload:
        payload = target.read_bytes()
        target.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    assert jobs.mark_interrupted() == 1
    assert billing.recover_published() == int(valid_payload)
    assert billing.recover_published() == 0
    if valid_payload:
        assert artifact_io.read_meta(target)["order_id"] == order_id
        assert artifact_io.verify_sha(target)
        assert not artifact_io.staged_meta_path(target).is_file()
        assert billing.balance(store.get(pid))["spent"] == 2
    else:
        assert not sidecar.exists()
        assert billing.get(order_id)["reserved"] == 2
        assert billing.get(order_id)["remote_id"] == "paid-original-task"
    assert not seedance["creates"] and not seedance["queries"] and not seedance["downloads"]


def test_new_zero_budget_is_free_only_and_legacy_zero_keeps_old_policy(api, seedance):
    from studio import store

    pid = seedance["project"]()
    quote = _quote(api, pid)
    assert quote["budget_mode"] == "free_only"
    assert _confirm(api, pid, quote).status_code == 409
    assert not seedance["creates"]
    store.mutate(pid, lambda p: p.pop("budget_mode"))
    assert _quote(api, pid)["budget_mode"] == "legacy_unlimited"
    assert api.summary(pid)["billing"]["available"] is None
    newer = api.create(budget_mode="unlimited")
    assert api.summary(newer)["billing"]["mode"] == "unlimited"


def test_single_shot_regeneration_leaves_other_shots_and_stales_final(api, models):
    pid = api.create()
    api.advance(pid, "review")
    initial = list(models["generated"])
    quote = _quote(api, pid, "S02")
    assert len(quote["items"]) == 1 and quote["items"][0]["id"] == "S02"
    api.wait(_confirm(api, pid, quote, "S02"))
    summary = api.summary(pid)
    assert models["generated"] == [*initial, "S02"]
    assert summary["project"]["stage"] == "post"
    assert summary["checks"]["post"]["stale"]
    assert _confirm(api, pid, quote, "S02").status_code == 409

