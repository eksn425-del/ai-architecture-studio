"""Hard-exit only our disposable children. No SketchUp process or real connector.

This exercises the on-disk handoff across fresh interpreters, including an
activation split between the script state and the user-visible session files.
The native adapter and instance roster are fixtures, not native recovery proof.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from types import SimpleNamespace

from app import connector_instances as pins, native_checkpoint_recovery as recovery
from app.project_ruby import ProjectRubyExecutor
from app.public_connector import atomic_write
from app.sketchup_mcp import MCPCallError


SCRIPT = "harness_building"
ATTEMPT = {"script_id": SCRIPT, "update_mode": "edit", "allowed_mutation_paths": [["Entry"]],
           "ruby_source": "# inert restart marker\nnil"}


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def child(stage):
    root = Path.cwd()
    assert (root / "restart-fixture.json").is_file()
    fixture = read(root / "restart-fixture.json")
    project = root / "projects" / fixture["project"]
    connector = root / "connector"
    os.environ["KSTUDIO_PUBLIC_CONNECTOR_ROOT"] = str(connector)
    os.environ["ARCHFLOW_GENERATED_SCRIPT_DIR"] = str(root / "isolated-transport")
    runtime = project / "runtime"
    state = runtime / "project_ruby_state.json"
    session = SimpleNamespace(**read(project / "state/agent_session.json"))
    original = project / "outputs/model/blank-disposable-original.skp"
    candidate = root / "fixture-instance.json"
    revision = fixture["revision"]

    def selection():
        return read(candidate) if candidate.exists() else pins.read_selection(connector, project)

    class OfflineAdapter:
        client = None

        def get_active_model_identity(self):
            row = selection()
            return {k: row[k] for k in ("instance_id", "model_path", "model_guid")} | {
                "main_thread": True, "active_context": False}

        def capture_native_deep_fingerprint(self, **kwargs):
            assert digest(kwargs["expected_model_path"].read_bytes()) == fixture["checkpoint"]
            atomic_write(kwargs["output_path"], {"fixture": True})
            return {"root_pid": fixture["readback"]["persistent_id"], "model_modified": False,
                    "owned_identity": {"project_id": project.name, "revision": revision},
                    "root_geometry_material_sha256": "fixture-root",
                    "document_geometry_material_sha256": "fixture-document"}

        def call(self, name, args):
            # There is no actual endpoint. Stop precisely after durable intent.
            assert stage == "intent" and name == "sketchup_eval_project_file"
            assert Path(args["script_path"]).parent == root / "isolated-transport"
            assert read(state)["scripts"][SCRIPT]["write_in_flight"] is True
            (root / "attempted").touch(exist_ok=False)
            os._exit(71)

    adapter = OfflineAdapter()
    adapter.client = adapter

    def executor(path):
        return ProjectRubyExecutor(root, project.name, expected_model_path=path,
                                   expected_model_guid=selection()["model_guid"], mcp=adapter, adapter=adapter)

    if stage == "intent":
        executor(original).run(ATTEMPT)
        raise AssertionError("missing intent stop")

    def blocked(path, reason):
        try:
            executor(path).run(ATTEMPT)
        except MCPCallError as exc:
            assert reason in str(exc), str(exc)
            return
        raise AssertionError("unsafe dispatch")

    assert pins.unresolved(project, session)
    assert (root / "attempted").exists()
    if stage == "split":
        blocked(original, "unconfirmed")
        (root / "pending-before-recovery").write_bytes(state.read_bytes())
    else:
        assert stage == "resume"
        blocked(Path(read(state)["model_path"]), "unfinished")
        assert Path(read(state)["model_path"]) != project / session.model_path

    def launch(_, __, target):
        assert stage == "split" and not candidate.exists()
        atomic_write(candidate, {"instance_id": "5678-" + "b"*24, "status": "live",
                                 "model_path": str(target), "model_guid": "fixture-new"})

    recovery.process_exited = lambda pid: pid == 1234
    pins.instances = lambda _: [read(candidate)] if candidate.exists() else []

    def inspect(ex, args):
        assert ex.ruby_state[SCRIPT]["revision"] == revision
        return {"contentItems": [{"text": json.dumps(fixture["readback"])}]}

    ProjectRubyExecutor.inspect_owned = inspect
    real_write = recovery._atomic_bytes

    def split(path, data):
        real_write(path, data)
        if stage == "split" and path == state:
            os._exit(72)

    recovery._atomic_bytes = split
    target, receipt = recovery.recover_saved_checkpoint(project, session, adapter, launch, root=connector)
    assert stage == "resume"
    assert not pins.unresolved(project, session)
    assert receipt["uncertain_operation_replayed"] is False
    assert receipt["original_uncertain_outcome"] == "PRESERVED_UNKNOWN"
    assert receipt["restored_revision"] == revision
    assert pins.read_selection(connector, project)["model_path"] == str(target)
    assert target != original and digest(target.read_bytes()) == fixture["checkpoint"]
    assert digest(original.read_bytes()) == fixture["original"]
    for name in ("agent_session", "model_state"):
        assert project / read(project / f"state/{name}.json")["model_path"] == target
    archived, = (runtime / "native-recovery").glob("*/uncertain-state.private.json")
    assert archived.read_bytes() == (root / "pending-before-recovery").read_bytes()
    assert read(archived.with_name("uncertain-report.private.json"))["status"] == "not_recorded"
    assert digest((runtime / "scripts/harness_building.rb").read_bytes()) == fixture["source"]
    blocked(target, "quarantined")
    atomic_write(root / "checks.json", {
        "stage_exit_codes": [71, 72, 0], "restored_revision": revision, "original_preserved": True,
        "checkpoint_sha256": fixture["checkpoint"], "unknown_state_archived_byte_exact": True,
        "blocked": ["unconfirmed", "unfinished", "quarantined"], "session_paths_reconciled": True,
        "scope": "Isolated host processes. Stub instance, readback and transport. No native writes, power loss or live model."
    })


def exercise(root, name, accepted, report, source, checkpoint, original):
    """Seed only an isolated copy. Refuse to replace an existing test project."""
    project = root / "projects" / name
    project.mkdir(parents=True, exist_ok=False)
    working = project / "outputs/model/blank-disposable-original.skp"
    saved = project / accepted["durable_checkpoint"]["path"]
    assert saved.resolve().is_relative_to(project / "outputs/model/committed-revisions")
    assert digest(checkpoint) == accepted["durable_checkpoint"]["sha256"]
    assert digest(source) == accepted["source_sha256"]
    saved.parent.mkdir(parents=True)
    saved.write_bytes(checkpoint)
    working.write_bytes(original)
    history = project / accepted["last_report"]
    assert history.resolve().is_relative_to(project / "runtime/scripts/reports")
    history.parent.mkdir(parents=True)
    history.write_bytes(report)
    history.with_suffix(".committed.rb").write_bytes(source)
    (project / "runtime/scripts/harness_building.rb").write_bytes(source)
    atomic_write(project / "runtime/project_ruby_state.json",
                 {"model_path": str(working), "scripts": {SCRIPT: accepted}})
    (project / "state").mkdir()
    for f in ("agent_session", "model_state"):
        atomic_write(project / f"state/{f}.json", {"model_path": working.relative_to(project).as_posix(),
                                                "ruby_state": {}})
    connector = root / "connector"
    connector.mkdir()
    atomic_write(connector / "pairing.json", {"enabled": True, "token": secrets.token_hex(32)})
    pins.write_selection(connector, project, {"instance_id": "1234-" + "a"*24, "model_path": str(working),
                                             "model_guid": accepted["model_guid"]})
    checks = {c["check"]: c["actual"] for c in accepted["last_verification"]["checks"]}
    atomic_write(root / "restart-fixture.json", {
        "project": name, "revision": accepted["revision"], "source": digest(source),
        "checkpoint": digest(checkpoint), "original": digest(original),
        "readback": {"read_only": True, "revision": accepted["revision"], "persistent_id": accepted["root_pid"],
                     "bounds_mm": checks["bounds_mm"], "objects_total": checks["objects_total"]}
    })
    here = Path(__file__).resolve()
    for stage, expected in [("intent", 71), ("split", 72), ("resume", 0)]:
        proc = subprocess.run([sys.executable, "-B", str(here), stage], cwd=root, timeout=45,
                              env={**os.environ, "PYTHONPATH": str(here.parents[1])})
        assert proc.returncode == expected, (stage, proc.returncode)
    return read(root / "checks.json")


def test_restart_between_write_intent_and_activation(tmp_path):
    source, checkpoint = b"nil", b"opaque checkpoint bytes"
    report = dict(project_id="case", status="committed", revision=1, root_pid=19)
    saved = dict(status="saved_unverified_reopen", revision=1, root_pid=19, sha256=digest(checkpoint),
                 path="outputs/model/committed-revisions/r1.skp")
    accepted = dict(revision=1, root_pid=19, model_guid="fixture-old", durable_checkpoint=saved,
                    durability_status=saved["status"], source_sha256=digest(source),
                    last_report="runtime/scripts/reports/r1.json",
                    last_verification={"verified": True, "checks": [
                        {"check": "objects_total", "actual": 8},
                        {"check": "bounds_mm", "actual": {"size": [1, 2, 3]}}]})
    result = exercise(tmp_path, "case", accepted, json.dumps(report).encode(), source, checkpoint, b"old")
    assert result["restored_revision"] == 1


if __name__ == "__main__":
    child(sys.argv[1])
