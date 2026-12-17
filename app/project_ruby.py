from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from .entry_door import INSPECT as INSPECT_DOOR
from . import stair_edges
from .sketchup_mcp import (
    ConfiguredSketchUpMCP,
    MCPCallError,
    SketchUpAdapter,
    _generated_script_dir,
)
from .store import safe_project_id
from .modeling_quality import require_post_write_verification, recover_empty_container_verification
from .adai_components import geometry_helper
from .construction_strategy import load_construction_strategy
from .strategy_progress import persist_verified_strategy_progress
from .component_assembly import native_component_diagnostics
from .oss_method_catalog import assess_method_adoption
from .native_commit_checkpoint import persist_committed_revision


SCRIPT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
MAX_RUBY_SOURCE_BYTES = 120_000
_FORBIDDEN_SOURCE = re.compile(
    # Reject host/process/reflection namespaces and dispatch primitives even when
    # the source tries to reference them indirectly (for example Object::File,
    # :system, or receiver.public_send(...)). This is a guardrail, not a Ruby VM
    # sandbox; the only trusted execution boundary remains the disposable model.
    r"\b(?:File|Dir|IO|Process|Kernel|Object|BasicObject|Module|RubyVM|ObjectSpace|KStudioProfessionalHelpers|KStudioSAIE|KStudioStultusBounds|Marshal|ENV|ARGV|Socket|BasicSocket|TCPSocket|UDPSocket|IPSocket|Thread|Gem|URI|Net|OpenURI|UI)\b"
    r"|\b(?:class|require|load|eval|class_eval|module_eval|instance_eval|system|exec|spawn|fork|exit|abort|at_exit|trap|send|public_send|__send__|method_missing|method|const_get|const_set|autoload|define_method|binding|instance_variable_get|instance_variable_set|instance_variables|singleton_class)\b"
    r"|\bKStudioOSSMethodRuntime\b"
    r"|\b(?:KStudioEditScopeGuard|KStudioPathScopeGuard|KStudioPathScopeGraphGuard|KStudioSharedDefinitionScope|KStudioSurfaceEditGuard|KStudioNativeDeepFingerprint|KStudioNativeDefinitionGraph|edit_scope_before|edit_scope_receipt)\b"
    r"|\b(?:ADAIConstructionGeometry|KStudioWindowBay|oss_method_events|oss_method_ledger)\b"
    r"|Sketchup\s*\.\s*(?:active_model|open_models|open_file|exit|send)"
    # Scripts receive the full model for materials/camera, but may only mutate
    # geometry in the injected owned root. Block root-to-model traversal and
    # whole-document edit/save operations from agent-provided source.
    r"|\bmodel\s*\.\s*(?:entities|save|save_copy|close|start_operation|commit_operation|abort_operation)\b"
    r"|\.\s*(?:parent|erase!|erase_entities|clear!|explode|save|save_copy|save_as|close|start_operation|commit_operation|abort_operation|write_image|write_to_file|export|import|open_file|popen|download)(?![A-Za-z0-9_])"
    r"|(?<![A-Za-z0-9_])\$[A-Za-z_][A-Za-z0-9_]*"
    r"|`|%x\s*[({]",
)


def validate_project_ruby_source(script_id: str, ruby_source: str) -> str:
    if not SCRIPT_ID_RE.fullmatch(script_id):
        raise ValueError("script_id must start with a lowercase letter and contain only lowercase letters, numbers, _ or -.")
    if not isinstance(ruby_source, str) or not ruby_source.strip():
        raise ValueError("ruby_source must contain SketchUp Ruby code.")
    if len(ruby_source.encode("utf-8")) > MAX_RUBY_SOURCE_BYTES:
        raise ValueError("ruby_source exceeds the 120 KB project-script limit.")
    match = _FORBIDDEN_SOURCE.search(ruby_source)
    if match:
        raise ValueError(
            f"Ruby source contains a blocked host, reflection, whole-model, or process operation: {match.group(0)!r} "
            f"at line {ruby_source.count(chr(10), 0, match.start()) + 1}. No geometry was attempted. "
            "The host already injects model and root (Sketchup::Group) and owns the transaction/save. "
            "Remove all active_model and start/commit/abort_operation calls, including conditional ones. "
            "Use root.entities for geometry; keep the injected root. Helpers must receive model/root explicitly "
            "or be lambdas capturing them, because Ruby def does not capture local variables."
        )
    # Catch the exact meter/inch origin defect observed in the Windows run.
    # This intentionally checks only literal Point3d calls, not inferred units
    # of variables or arbitrary Ruby expressions. Explicit .inch remains valid.
    code = "\n".join(line.split("#", 1)[0] for line in ruby_source.splitlines())
    if re.search(r"\.\s*add_group\s*\(\s*[^\s)]", code):
        raise ValueError(
            "SketchUp nested regrouping with add_group(existing_entities) can create a model-level "
            "container and change child coordinates on SketchUp 2024. Create an empty named assembly "
            "first with add_group(), then build its children directly in assembly.entities. "
            "This script was not executed; no geometry was changed."
        )
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
    if re.search(r"\.\s*(?:m|mm|cm)\b", code):
        for point in re.finditer(
            rf"Geom::Point3d\s*\.\s*new\s*\(\s*({number})\s*,\s*({number})\s*,\s*({number})\s*\)", code
        ):
            if any(float(value) != 0 for value in point.groups()):
                raise ValueError(
                    "Mixed-unit Point3d origin: raw numeric coordinates are inches while this script uses metric lengths. "
                    f"Check {point.group(0)}. Convert each metric coordinate with .m/.mm/.cm, or mark intentional inch "
                    "coordinates with .inch. The script was not executed; no geometry was changed."
                )
    return ruby_source


class ProjectRubyExecutor:
    """Executes project-owned modeling source through the already configured Kongxing MCP."""

    def __init__(self, runtime_root: Path, project_id: str, *, expected_model_path: Path,
                 expected_model_guid: str, mcp: ConfiguredSketchUpMCP,
                 ruby_state: dict[str, dict[str, Any]] | None = None,
                 adapter: SketchUpAdapter | None = None):
        self.runtime_root = runtime_root.resolve()
        self.project_id = safe_project_id(project_id)
        self.project_dir = (self.runtime_root / "projects" / self.project_id).resolve()
        self.expected_model_path = expected_model_path.resolve()
        self.expected_model_guid = expected_model_guid
        self.adapter = adapter or SketchUpAdapter(mcp)
        self.mcp = mcp
        self.ruby_state = ruby_state if ruby_state is not None else {}
        allowed_model_root = (self.project_dir / "outputs" / "model").resolve()
        if not self.expected_model_path.is_relative_to(allowed_model_root):
            raise ValueError("Ruby tools require this project's own disposable SketchUp model copy.")
        if self.expected_model_path.suffix.lower() != ".skp" or not self.expected_model_path.name.lower().startswith("blank-disposable-"):
            raise ValueError("Ruby tools require a blank-disposable .skp model copy.")
        if not self.expected_model_guid:
            raise ValueError("Ruby tools require a verified active model GUID.")
        self.state_path = self.project_dir / "runtime" / "project_ruby_state.json"
        if self.state_path.is_symlink():
            raise ValueError("Project Ruby state may not be a symbolic link.")
        if self.state_path.is_file():
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
            if saved.get("model_path") == str(self.expected_model_path):
                for script_id, state in saved.get("scripts", {}).items():
                    saved_revision = int(state.get("revision", 0))
                    current_revision = int(self.ruby_state.get(script_id, {}).get("revision", 0))
                    # A session revision is not evidence that a disk checkpoint succeeded.
                    # Preserve an unresolved durable intent even if memory claims a newer
                    # revision; only explicit native recovery may clear this quarantine.
                    if (state.get("durability_status") == "unconfirmed" or saved_revision > current_revision):
                        self.ruby_state[script_id] = state

    def _assert_active_model(self) -> dict[str, Any]:
        identity = self.adapter.get_active_model_identity()
        path = identity.get("model_path")
        guid = identity.get("model_guid")
        if not isinstance(path, str) or Path(path).resolve() != self.expected_model_path:
            raise MCPCallError("The active SketchUp document no longer matches this project's disposable model copy.")
        if not isinstance(guid, str) or guid != self.expected_model_guid:
            if not isinstance(guid, str) or not guid or identity.get("active_context") or identity.get("main_thread") is False:
                raise MCPCallError("The active SketchUp model GUID changed; inspect the current document before modeling.")
            # SketchUp autosave changes GUID without changing the owned document.
            # Rebind only after a native read-only path/root/project/revision proof.
            roots = [(state.get("root_pid"), int(state.get("revision", 0)))
                     for state in self.ruby_state.values() if state.get("root_pid")]
            if not roots:
                raise MCPCallError("The active SketchUp model GUID changed; inspect the current document before modeling.")
            transport = _generated_script_dir().expanduser().resolve()
            transport.mkdir(parents=True, exist_ok=True)
            script = transport / f"studio-guid-readback-{uuid.uuid4().hex}.rb"
            lines = ["# ARCHFLOW_GENERATED_SCRIPT", "model = Sketchup.active_model",
                     f"raise 'Active model path changed' unless File.expand_path(model.path) == File.expand_path({self._ruby_string(str(self.expected_model_path))})",
                     f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(guid)}"]
            for pid, revision in roots:
                lines.extend([f"root = model.find_entity_by_persistent_id({int(pid)})",
                              "raise 'Owned root missing' unless root.is_a?(Sketchup::Group)",
                              f"raise 'Project identity mismatch' unless root.get_attribute('sketchup_architect', 'project_id') == {self._ruby_string(self.project_id)}",
                              f"raise 'Revision mismatch' unless root.get_attribute('sketchup_architect', 'revision') == {revision}"])
            lines.append("{guid_rebind_verified: true}")
            script.write_text("\n".join(lines) + "\n", encoding="utf-8")
            try:
                result = self.mcp.call("sketchup_eval_project_file", {"script_path": str(script), "operation_name": "Verify owned identity after autosave; read only"})
            finally:
                script.unlink(missing_ok=True)
            proof = result.get("result") if isinstance(result, dict) else None
            if not isinstance(proof, dict) or proof.get("guid_rebind_verified") is not True:
                raise MCPCallError("Could not verify owned model identity after GUID change.")
            self.expected_model_guid = guid
        if identity.get("active_context"):
            raise MCPCallError("Exit the active SketchUp group/component edit context before running project Ruby.")
        return identity

    def verify_active_model(self) -> dict[str, Any]:
        """Establish the owned identity before a read-only audit's race fence.

        Unlike a blind GUID refresh this verifies native path, project, root and
        revision when an autosave changed the token. Audits still reject changes
        occurring after this baseline was established.
        """
        return self._assert_active_model()

    def refresh_active_model_snapshot(self, *, connector_checkpoint=None) -> dict[str, Any]:
        """Refresh the per-turn GUID token after an existing MCP tool edits the model."""
        identity = self.adapter.get_active_model_identity()
        if Path(str(identity.get("model_path") or "")).resolve() != self.expected_model_path:
            raise MCPCallError("A SketchUp tool changed the active document; project Ruby remains disabled.")
        if identity.get("active_context") or identity.get("main_thread") is False:
            raise MCPCallError("The active model is not at the verified SketchUp main-thread root context.")
        guid = identity.get("model_guid")
        if not isinstance(guid, str) or not guid:
            raise MCPCallError("SketchUp did not return a fresh model GUID after the previous tool call.")
        from .connector_instances import advance_document_pin
        advance_document_pin(self.project_dir, self.expected_model_path, self.expected_model_guid, guid, checkpoint=connector_checkpoint)
        self.expected_model_guid = guid
        return identity

    def _project_runtime_path(self) -> Path:
        project_runtime = self.project_dir / "runtime"
        scripts = project_runtime / "scripts"
        reports = scripts / "reports"
        for directory in (project_runtime, scripts, reports):
            directory.mkdir(parents=True, exist_ok=True)
            if directory.is_symlink():
                raise ValueError("Project runtime script directories may not be symbolic links.")
            if not directory.resolve().is_relative_to(project_runtime.resolve()):
                raise ValueError("Project Ruby path resolved outside the project runtime.")
        return scripts.resolve()

    @staticmethod
    def _ruby_string(value: str) -> str:
        return json.dumps(value, ensure_ascii=False).replace("#", "\\#")

    def _build_transport_script(self, script_path: Path, report_path: Path,
                                expected_revision: int, root_pid: int | None, update_mode: str = "replace",
                                keep_expectations: list[dict[str, Any]] | None = None,
                                source_sha256: str = "",
                                allowed_mutation_names: list[str] | None = None,
                                allowed_mutation_paths: list[list[str]] | None = None,
                                linked_windows: bool = False) -> str:
        helper_path = Path(__file__).resolve().parent / "vendor" / "sketchup_architect" / "scripts" / "model_session.rb"
        # Optional CPAL-1.0 ADAI method library is verified and loaded only in
        # explicitly opted-in local sessions. The official Managed MCP never
        # replaces the existing Kongxing connection or ProjectRuby transaction.
        adai_path = geometry_helper(Path(__file__).resolve().parents[1])
        ruby_lines = [
            "# ARCHFLOW_GENERATED_SCRIPT",
            # A read-only audit may already have defined the same module without
            # loading the transaction methods; always load the small helper file.
            f"load {self._ruby_string(str(helper_path.resolve()))}",
            f"load {self._ruby_string(str((Path(__file__).parent / 'adopted_sketchup_helpers.rb').resolve()))}",
            f"load {self._ruby_string(str((Path(__file__).parent / 'window_bay_geometry.rb').resolve()))}",
            f"load {self._ruby_string(str((Path(__file__).parent / 'oss_method_runtime.rb').resolve()))}",
            f"load {self._ruby_string(str((Path(__file__).parent / 'edit_scope_guard.rb').resolve()))}",
            f"load {self._ruby_string(str((Path(__file__).parent / 'path_scope_guard.rb').resolve()))}",
            "model = CodexSketchupArchitect.runtime_model",
            f"raise 'Active model path changed' unless File.expand_path(model.path) == File.expand_path({self._ruby_string(str(self.expected_model_path))})",
            f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(self.expected_model_guid)}",
            *(
                [
                    # SketchUp 2018..2026 use Ruby API major versions 18..26.
                    # Passing this guard does NOT certify a version: run a local
                    # compatibility smoke for each year before claiming support.
                    "raise 'ADAI geometry SU version outside target range' unless (18..26).cover?(Sketchup.version.to_i)",
                    f"load {self._ruby_string(str(adai_path))}",
                ] if adai_path is not None else []
            ),
            f"source_path = {self._ruby_string(str(script_path))}",
            f"source = File.read(source_path, encoding: 'UTF-8')",
            f"CodexSketchupArchitect.run(project_id: {self._ruby_string(self.project_id)}, expected_guid: {self._ruby_string(self.expected_model_guid)}, expected_revision: {expected_revision}, report_path: {self._ruby_string(str(report_path))}, root_pid: {root_pid!r}) do |model, root|",
            *(["  root.entities.to_a.each { |entity| entity.erase! }"] if update_mode == "replace" else []),
            # Scoped lifecycle glue: source still cannot call erase!/clear! or
            # traverse outside its root. Remove one unambiguous direct child
            # instance so small patches can retain all unrelated object IDs.
            "  remove_owned_group = lambda do |name|",
            "    KStudioProfessionalHelpers.remove_named_owned_group(root, name)",
            "  end",
            "  clear_owned_contents = lambda do |path|",
            "    KStudioProfessionalHelpers.clear_named_owned_contents(root, path, JSON.parse(" +
            self._ruby_string(json.dumps(allowed_mutation_paths or [], ensure_ascii=False)) + "))",
            "  end",
            "  erase_owned_faces = lambda do |path, face_pids|",
            "    KStudioProfessionalHelpers.erase_named_owned_faces(root, path, face_pids, JSON.parse(" +
            self._ruby_string(json.dumps(allowed_mutation_paths or [], ensure_ascii=False)) + "))",
            "  end",
            *(
                ["  edit_scope_before = KStudioPathScopeGuard.capture(root, JSON.parse(" +
                 self._ruby_string(json.dumps(allowed_mutation_paths, ensure_ascii=False)) +
                 ("), linked_windows: true)" if linked_windows else "))")]
                if update_mode == "edit" and allowed_mutation_paths else
                ["  edit_scope_before = KStudioEditScopeGuard.fingerprints(root)"]
                if update_mode == "edit" and allowed_mutation_names else []
            ),
            "  oss_method_events = []",
            "  resize_window_bay = lambda do |spec|",
            "    window_paths = [spec.fetch('path')] + spec.fetch('linked', []).map { |entry| entry.fetch('path') }",
            "    raise 'Linked window proof required' unless (window_paths.length > 1) == " +
            ("true" if linked_windows else "false"),
            "    raise 'Exact approved window paths required' unless window_paths == JSON.parse(" +
            self._ruby_string(json.dumps(allowed_mutation_paths or [], ensure_ascii=False)) + ")",
            "    KStudioWindowBay.resize_width(root, spec)",
            "  end",
            "  saie_wall = lambda { |params| KStudioOSSMethodRuntime.record(oss_method_events, 'saie.wall') { KStudioProfessionalHelpers.wall(root, params) } }",
            "  saie_wall_with_openings = lambda { |params| KStudioOSSMethodRuntime.record(oss_method_events, 'saie.wall_with_openings') { KStudioProfessionalHelpers.wall_with_openings(root, params) } }",
            "  build_window_bay = lambda do |part, piece, name|",
            "    raise 'Expected an owned direct part group' unless part.is_a?(Sketchup::Group) && root.entities.include?(part)",
            "    KStudioOSSMethodRuntime.record(oss_method_events, 'local_mcp.window_bay') { KStudioWindowBay.build(model, part, piece, name) }",
            "  end",
            *(
                ["  adai_geometry = KStudioOSSMethodRuntime::ADAIProxy.new(ADAIConstructionGeometry, oss_method_events)"]
                if adai_path is not None else []
            ),
            "  eval(source, binding, File.basename(source_path), 1)",
            *(
                [
                    f"  keep_expectations = JSON.parse({self._ruby_string(json.dumps(keep_expectations, ensure_ascii=False, separators=(',', ':')))})",
                    "  KStudioProfessionalHelpers.verify_owned_fingerprints!(root, keep_expectations)",
                ]
                if keep_expectations else []
            ),
            *(
                [
                    "  edit_scope_receipt = KStudioPathScopeGuard.verify!(root, edit_scope_before, JSON.parse("
                    + self._ruby_string(json.dumps(allowed_mutation_paths, ensure_ascii=False)) + "))",
                    "  root.set_attribute(CodexSketchupArchitect::DICT, 'edit_scope_receipt', JSON.generate(edit_scope_receipt))",
                ] if update_mode == "edit" and allowed_mutation_paths else [
                    "  edit_scope_receipt = KStudioEditScopeGuard.verify!(root, edit_scope_before, JSON.parse("
                    + self._ruby_string(json.dumps(allowed_mutation_names, ensure_ascii=False))
                    + "))",
                    "  root.set_attribute(CodexSketchupArchitect::DICT, 'edit_scope_receipt', JSON.generate(edit_scope_receipt))",
                ]
                if update_mode == "edit" and allowed_mutation_names
                else ["  root.set_attribute(CodexSketchupArchitect::DICT, 'edit_scope_receipt', 'null')"]
            ),
            # The method-use ledger is bound to this guarded model write.
            "  oss_method_ledger = {'schema_version' => 1, 'source_sha256' => "
            + self._ruby_string(source_sha256)
            + ", 'events' => oss_method_events}",
            "  root.set_attribute(CodexSketchupArchitect::DICT, 'oss_method_ledger', JSON.generate(oss_method_ledger))",
            f"  root.set_attribute(CodexSketchupArchitect::DICT, 'project_id', {self._ruby_string(self.project_id)})",
            "  root.set_attribute(CodexSketchupArchitect::DICT, 'role', 'project_root')",
            "end",
        ]
        # Ruby uses nil rather than Python's None spelling.
        return "\n".join(ruby_lines).replace("root_pid: None)", "root_pid: nil)") + "\n"

    def inspect_owned(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Read named nested groups using the adopted Stultus bounds helper."""
        script_id = str(arguments.get("script_id") or "")
        path = arguments.get("path", [])
        offset, limit = arguments.get("offset", 0), arguments.get("limit", 50)
        batch_paths = arguments.get("_batch_paths")
        window_bay = arguments.get("window_bay", False)
        joint = "joint_with" in arguments
        if joint:
            from .window_joint import paths
            if set(arguments) != {"script_id", "path", "joint_with", "limit"}:
                raise ValueError("Inspect one window joint at a time.")
            joint_paths = paths(path, arguments["joint_with"])
        door = arguments.get("door_set", False)
        stair = "stair_rails" in arguments
        if stair:
            if window_bay or door or batch_paths is not None or "paths" in arguments or "offset" in arguments:
                raise ValueError("Select one exact open flight and separate guard paths.")
            stair_edges.validate_paths(path, arguments["stair_rails"])
        if type(door) is not bool or (door and (window_bay or not path or batch_paths is not None or "paths" in arguments or offset)):
            raise ValueError("Door inspection needs one exact path without window or pagination options.")
        if type(window_bay) is not bool or (window_bay and (not path or batch_paths is not None or "paths" in arguments)):
            raise ValueError("Window bay inspection needs one exact, nonempty owned path.")
        if "paths" in arguments:
            if batch_paths is not None or "path" in arguments:
                raise ValueError("Use either path or paths, not both.")
            batch_paths = arguments["paths"]
            if not isinstance(batch_paths, list) or not 1 <= len(batch_paths) <= 48:
                raise ValueError("Read-only paths batch requires 1..48 exact paths.")
        if batch_paths is not None:
            if (not isinstance(batch_paths, list) or not 1 <= len(batch_paths) <= 256
                    or any(not isinstance(p, list) or not 1 <= len(p) <= 8
                           or any(not isinstance(n, str) or not n or len(n) > 200 for n in p)
                           for p in batch_paths)):
                raise ValueError("KEEP batch requires 1..256 exact owned paths.")
            if len({tuple(p) for p in batch_paths}) != len(batch_paths):
                raise ValueError("Duplicate KEEP batch path.")
        if not isinstance(path, list) or len(path) > 8 or any(not isinstance(n, str) or not n or len(n) > 200 for n in path):
            raise ValueError("path must contain at most eight exact owned child names.")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("offset must be nonnegative; limit must be 1..100.")
        state = self.ruby_state.get(script_id, {})
        root_pid = state.get("root_pid")
        if type(root_pid) is not int or root_pid <= 0:
            available = ", ".join(f"{key} (revision {value.get('revision', 0)})"
                                  for key, value in self.ruby_state.items() if value.get("root_pid"))
            raise MCPCallError("No existing owned root for this script_id; use the persisted identity, not a guessed ID. "
                               + f"Available script_ids: {available or 'none; build first'}.")
        self._assert_active_model()
        helper = (Path(__file__).parent / "adopted_sketchup_helpers.rb").resolve()
        lifecycle = (Path(__file__).parent / "vendor/sketchup_architect/scripts/model_session.rb").resolve()
        transport = _generated_script_dir().expanduser().resolve()
        transport.mkdir(parents=True, exist_ok=True)
        script = transport / f"studio-owned-inspection-{uuid.uuid4().hex}.rb"
        source = "\n".join([
            "# ARCHFLOW_GENERATED_SCRIPT",
            f"load {self._ruby_string(str(lifecycle))}",
            f"load {self._ruby_string(str(helper))}",
            *([f"load {self._ruby_string(str(helper.with_name('window_bay_geometry.rb')))}"] if window_bay or joint else []),
            "model = CodexSketchupArchitect.runtime_model",
            f"raise 'Active model path changed' unless File.expand_path(model.path) == File.expand_path({self._ruby_string(str(self.expected_model_path))})",
            f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(self.expected_model_guid)}",
            f"root = model.find_entity_by_persistent_id({root_pid})",
            "raise 'Owned root missing' unless root.is_a?(Sketchup::Group)",
            f"raise 'Project identity mismatch' unless root.get_attribute(CodexSketchupArchitect::DICT, 'project_id') == {self._ruby_string(self.project_id)}",
            f"raise 'Revision mismatch' unless root.get_attribute(CodexSketchupArchitect::DICT, 'revision') == {int(state.get('revision', 0))}",
            (f"snapshot = {{snapshots: JSON.parse({self._ruby_string(json.dumps(batch_paths))}).map {{ |p| KStudioProfessionalHelpers.inspect_named_owned_group(root, p, 0, 1, true) }} }}"
             if batch_paths is not None else
             f"snapshot = KStudioProfessionalHelpers.inspect_named_owned_group(root, [{', '.join(self._ruby_string(n) for n in path)}], {offset}, {limit})"),
            *([
                f"bay_path = JSON.parse({self._ruby_string(json.dumps(path, ensure_ascii=False))})",
                "world = Geom::Transformation.new",
                "(0..bay_path.length).each { |depth| world *= KStudioProfessionalHelpers.named_owned_group(root, bay_path.take(depth)).transformation }",
                "bay = KStudioProfessionalHelpers.named_owned_group(root, bay_path)",
                "snapshot[:window_bay] = KStudioWindowBay.inspect_bay(bay, world)",
            ] if window_bay else []),
            *([
                f"joint_paths = JSON.parse({self._ruby_string(json.dumps(joint_paths, ensure_ascii=False))})",
                "snapshot[:joint_samples] = joint_paths.map { |p| KStudioWindowBay.joint_sample(root, p) }",
            ] if joint else []),
            *([
                f"stair_paths = JSON.parse({self._ruby_string(json.dumps([path, *arguments['stair_rails']]))})",
                stair_edges.INSPECT,
            ] if stair else []),
            *([
                f"door_path = JSON.parse({self._ruby_string(json.dumps(path, ensure_ascii=False))})",
                "world = Geom::Transformation.new",
                "(0..door_path.length).each do |n|",
                "  group = KStudioProfessionalHelpers.named_owned_group(root, door_path.take(n))",
                "  raise 'Hidden door or ancestor' if group.hidden? || !group.layer.visible?",
                "  world *= group.transformation",
                "end",
                "door = KStudioProfessionalHelpers.named_owned_group(root, door_path)",
                INSPECT_DOOR,
            ] if door else []),
            *([
                f"focus_path = JSON.parse({self._ruby_string(json.dumps(path, ensure_ascii=False))})",
                "local_box = KStudioProfessionalHelpers.named_owned_group(root, focus_path).definition.bounds",
                "raise 'Empty detail bounds' if local_box.empty?",
                "world = Geom::Transformation.new",
                "(0..focus_path.length).each { |i| world *= KStudioProfessionalHelpers.named_owned_group(root, focus_path.take(i)).transformation }",
                "model_box = Geom::BoundingBox.new",
                "8.times { |i| model_box.add(local_box.corner(i).transform(world)) }",
                "snapshot[:model_bounds_mm] = KStudioStultusBounds.bounds_mm(model_box)",
            ] if arguments.get('_camera_bounds') is True and path and batch_paths is None else []),
            "snapshot[:revision] = root.get_attribute(CodexSketchupArchitect::DICT, 'revision')",
            "snapshot[:oss_method_ledger] = JSON.parse(root.get_attribute(CodexSketchupArchitect::DICT, 'oss_method_ledger') || 'null')",
            "snapshot[:edit_scope_receipt] = JSON.parse(root.get_attribute(CodexSketchupArchitect::DICT, 'edit_scope_receipt') || 'null')",
            "snapshot",
        ]) + "\n"
        script.write_text(source, encoding="utf-8")
        try:
            try:
                result = self.mcp.call("sketchup_eval_project_file", {"script_path": str(script), "operation_name": "Read owned groups; no geometry edit"})
            except MCPCallError as error:
                if "Active model GUID changed" not in str(error):
                    raise
                # Autosave can race the identity check and this queued native
                # read. Retry ONLY the read, once, after the existing native
                # path/root/project/revision proof. Never replay a writer.
                old_guard = f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(self.expected_model_guid)}"
                self._assert_active_model()
                new_guard = f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(self.expected_model_guid)}"
                source = source.replace(old_guard, new_guard, 1)
                script.write_text(source, encoding="utf-8")
                result = self.mcp.call("sketchup_eval_project_file", {"script_path": str(script), "operation_name": "Retry read after verified owned GUID refresh; no geometry edit"})
        finally:
            script.unlink(missing_ok=True)
        self._assert_active_model()
        payload = result.get("result") if isinstance(result, dict) else None
        if not isinstance(payload, dict) or ("snapshots" if batch_paths is not None else "objects") not in payload:
            raise MCPCallError("SketchUp did not return a usable owned-group inspection.")
        if (batch_paths is None and not path and offset == 0 and payload.get("next_offset") is None
                and not state.get("last_verification") and state.get("last_report")):
            report_path = (self.project_dir / state["last_report"]).resolve()
            if report_path.is_relative_to(self.project_dir / "runtime" / "scripts" / "reports") and report_path.is_file():
                try:
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    receipt = recover_empty_container_verification(report, payload, root_pid=root_pid, revision=int(state["revision"]))
                except (ValueError, KeyError, TypeError):
                    pass  # Unverified geometry remains blocked; never invent a pass.
                else:
                    receipt_path = report_path.with_suffix(".recovery-verification.json")
                    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
                    state["last_verification"] = receipt
                    state["last_verification_report"] = receipt_path.relative_to(self.project_dir).as_posix()
                    temporary = self.state_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                    temporary.write_text(json.dumps({"model_path": str(self.expected_model_path), "scripts": self.ruby_state}), encoding="utf-8")
                    temporary.replace(self.state_path)
                    payload["recovered_write_verification"] = receipt
        return {"success": True, "contentItems": [{"type": "inputText", "text": json.dumps({"script_id": script_id, "revision": state.get("revision"), "read_only": True, **payload}, ensure_ascii=False)}]}

    def inspect_owned_batch(self, script_id: str, paths: list[list[str]]) -> list[dict[str, Any]]:
        """Fingerprint all KEEP paths in one guarded read-only bridge query."""
        result = self.inspect_owned({"script_id": script_id, "_batch_paths": paths})
        snapshots = json.loads(result["contentItems"][0]["text"]).get("snapshots")
        if not isinstance(snapshots, list) or len(snapshots) != len(paths):
            raise MCPCallError("Incomplete KEEP batch inspection.")
        return snapshots

    def measure_level_joint(self, script_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from .level_joint import TOLERANCE_MM, measure_joint, validate_joint

        validate_joint(arguments)
        state = self.ruby_state.get(script_id, {})
        root_pid, revision = state.get("root_pid"), state.get("revision")
        if type(root_pid) is not int or root_pid <= 0 or type(revision) is not int or revision <= 0:
            raise MCPCallError("Build and verify an owned revision before measuring the joint.")
        self._assert_active_model()
        guid = self.expected_model_guid
        folder = Path(__file__).parent.resolve()
        transport = _generated_script_dir().expanduser().resolve()
        transport.mkdir(parents=True, exist_ok=True)
        script = transport / f"studio-level-joint-{uuid.uuid4().hex}.rb"
        script.write_text("\n".join([
            "# ARCHFLOW_GENERATED_SCRIPT",
            f"load {self._ruby_string(str(folder / 'vendor/sketchup_architect/scripts/model_session.rb'))}",
            f"load {self._ruby_string(str(folder / 'native_architecture_features.rb'))}",
            "model = CodexSketchupArchitect.runtime_model",
            f"raise 'Active model path changed' unless File.expand_path(model.path) == File.expand_path({self._ruby_string(str(self.expected_model_path))})",
            f"raise 'Active model GUID changed' unless model.guid == {self._ruby_string(guid)}",
            f"root = model.find_entity_by_persistent_id({root_pid})",
            "raise 'Owned root missing' unless root.is_a?(Sketchup::Group)",
            f"raise 'Project identity mismatch' unless root.get_attribute(CodexSketchupArchitect::DICT, 'project_id') == {self._ruby_string(self.project_id)}",
            f"raise 'Revision mismatch' unless root.get_attribute(CodexSketchupArchitect::DICT, 'revision') == {revision}",
            f"joint = JSON.parse({self._ruby_string(json.dumps(arguments))})",
            "axis = joint.fetch('axis') == 'x' ? 0 : 1",
            f"params = [axis, joint.fetch('position_mm'), joint.fetch('span_mm'), {TOLERANCE_MM}]",
            "joint_faces = %w[negative_path positive_path].map { |key| KStudioNativeArchitectureFeatures.joint_triangles(root, joint.fetch(key), *params) }",
            "{joint_faces: joint_faces}",
        ]) + "\n", encoding="utf-8")
        try:
            response = self.mcp.call("sketchup_eval_project_file", {
                "script_path": str(script), "operation_name": "Measure level joint; read only",
            })
        finally:
            script.unlink(missing_ok=True)
        if self._assert_active_model()["model_guid"] != guid:
            raise MCPCallError("Model identity changed during joint measurement; measure the current revision.")
        payload = response.get("result") if isinstance(response, dict) else None
        faces = payload.get("joint_faces") if isinstance(payload, dict) else None
        if not isinstance(faces, list) or len(faces) != 2 or any(not isinstance(side, list) for side in faces):
            raise MCPCallError("SketchUp returned no usable joint information.")
        measurement = measure_joint(*faces, **{key: arguments[key] for key in (
            "axis", "position_mm", "elevation_mm", "span_mm",
        )})
        return {"success": True, "read_only": True, "root_pid": root_pid, "revision": revision,
                **arguments, **measurement}

    def run(self, arguments: dict[str, Any], *, linked_windows: bool = False) -> dict[str, Any]:
        if (self.project_dir / 'runtime/native-recovery/pending.json').exists():
            raise MCPCallError('Checkpoint recovery is unfinished. Complete recovery before any geometry write; no source was executed.')
        if any(state.get("durability_status") == "unconfirmed" for state in self.ruby_state.values()):
            raise MCPCallError("A previous native revision committed but its disk checkpoint is unconfirmed. Keep SketchUp open and recover before further writes; do not automatically repeat the previous write.")
        script_id = str(arguments.get("script_id") or "")
        ruby_source = validate_project_ruby_source(script_id, arguments.get("ruby_source"))
        source_digest = hashlib.sha256(ruby_source.encode('utf-8')).hexdigest()
        if source_digest in self.ruby_state.get(script_id,{}).get('quarantined_source_sha256',[]):
            raise MCPCallError('This exact source previously left an uncertain native write and is quarantined. Read the current architecture skills and prepare a revised bounded script; no native operation was attempted.')
        update_mode = str(arguments.get("update_mode") or "replace")
        if update_mode not in {"replace", "edit"}:
            raise ValueError("update_mode must be replace or edit.")
        if update_mode == "edit" and not arguments.get("allowed_mutation_paths"):
            raise ValueError("edit requires explicit allowed_mutation_paths; no model operation was attempted.")
        if (update_mode == "replace" and self.ruby_state.get(script_id, {}).get("root_pid") is not None
                and arguments.get("allow_full_rebuild") is not True):
            raise ValueError(
                "replace would delete all existing owned geometry and change unrelated object IDs. "
                "For a local correction use update_mode=edit and remove_owned_group on the affected child. "
                "Only an intentional complete rebuild may set allow_full_rebuild=true. No model operation was attempted."
            )
        load_construction_strategy(self.project_dir, strict=True)
        identity_before = self._assert_active_model()
        scripts_dir = self._project_runtime_path()
        script_path = scripts_dir / f"{script_id}.rb"
        if script_path.is_symlink():
            raise MCPCallError("A project script cannot replace a symbolic link.")
        if not script_path.resolve().is_relative_to(scripts_dir):
            raise MCPCallError("Project Ruby path resolved outside this project's runtime scripts directory.")
        previous_state_present = script_id in self.ruby_state
        old = dict(self.ruby_state.get(script_id, {}))
        revision = int(old.get("revision", 0))
        root_pid = old.get("root_pid")
        if update_mode == "edit" and root_pid is None:
            raise ValueError("edit requires an existing script_id and owned root; create it with replace first.")
        if root_pid is not None:
            root_pid = int(root_pid)
        raw_keep_expectations = arguments.get("_keep_expectations") or []
        if raw_keep_expectations:
            if update_mode != "edit":
                raise ValueError("Pre-commit KEEP expectations are only valid for targeted edit mode.")
            if not isinstance(raw_keep_expectations, list) or len(raw_keep_expectations) > 256:
                raise ValueError("Internal KEEP expectations must be a list of at most 256 items.")
            keep_expectations: list[dict[str, Any]] = []
            for index, item in enumerate(raw_keep_expectations):
                if not isinstance(item, dict):
                    raise ValueError(f"Internal KEEP expectation {index} must be an object.")
                path = item.get("path")
                if (
                    not isinstance(path, list) or not 1 <= len(path) <= 8
                    or any(not isinstance(part, str) or not part or len(part) > 200 for part in path)
                ):
                    raise ValueError(f"Internal KEEP expectation {index} path is invalid.")
                fingerprint = {
                    "path": list(path),
                    "persistent_id": item.get("persistent_id"),
                    "objects_total": item.get("objects_total"),
                    "bounds_mm": item.get("bounds_mm"),
                }
                if type(fingerprint["persistent_id"]) is not int or fingerprint["persistent_id"] <= 0:
                    raise ValueError(f"Internal KEEP expectation {index} persistent_id is invalid.")
                if type(fingerprint["objects_total"]) is not int or fingerprint["objects_total"] < 0:
                    raise ValueError(f"Internal KEEP expectation {index} objects_total is invalid.")
                if not isinstance(fingerprint["bounds_mm"], dict):
                    raise ValueError(f"Internal KEEP expectation {index} bounds_mm is invalid.")
                if "deep_geometry_material_sha256" in item:
                    deep_sha = item["deep_geometry_material_sha256"]
                    if not isinstance(deep_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", deep_sha):
                        raise ValueError(f"Internal KEEP expectation {index} deep SHA is invalid.")
                    fingerprint["deep_geometry_material_sha256"] = deep_sha
                    collector = item.get("deep_fingerprint_collector", "KStudioNativeDeepFingerprint/1")
                    if collector not in {"KStudioNativeDeepFingerprint/1", "KStudioNativeDefinitionGraph/1"}:
                        raise ValueError(f"Internal KEEP expectation {index} fingerprint contract is invalid.")
                    fingerprint["deep_fingerprint_collector"] = collector
                keep_expectations.append(fingerprint)
        else:
            keep_expectations = []

        precommit_keep_guard = {
            "armed": bool(keep_expectations),
            "passed": True if keep_expectations else None,
            "paths": ["/".join(item["path"]) for item in keep_expectations],
        }
        mutation_paths = arguments.get("allowed_mutation_paths")
        allowed_mutation_names: list[str] = []
        if mutation_paths is not None:
            if update_mode != "edit" or not isinstance(mutation_paths, list) or not 1 <= len(mutation_paths) <= 48:
                count = len(mutation_paths) if isinstance(mutation_paths, list) else "not a list"
                raise ValueError(
                    "allowed_mutation_paths requires targeted edit mode and 1..48 explicit owned group paths; "
                    f"received mode={update_mode!r}, count={count}. No geometry was attempted. "
                    "Use verified coherent scopes and preserve all unrelated geometry; do not broaden the "
                    "scope or discard protected paths simply to fit the list."
                )
            for index, parts in enumerate(mutation_paths):
                if (not isinstance(parts, list) or not 1 <= len(parts) <= 8 or
                        any(not isinstance(part, str) or not part.strip() or len(part) > 200 for part in parts)):
                    raise ValueError(f"allowed_mutation_paths[{index}] is invalid.")
                allowed_mutation_names.append(parts[0])
            allowed_mutation_names = list(dict.fromkeys(allowed_mutation_names))
        # This switch is internal to the typed window planner. A raw tool
        # argument cannot grant a shared-definition edit.
        if linked_windows and (not mutation_paths or len(mutation_paths) < 2 or len(allowed_mutation_names) != 1
                               or any(len(p) != 2 for p in mutation_paths)
                               or not ruby_source.startswith("resize_window_bay.call(JSON.parse(")):
            raise ValueError("Linked windows require exact measured leaves under one approved part.")
        source_hash = hashlib.sha256(ruby_source.encode("utf-8")).hexdigest()
        new_revision = revision + 1
        previous_source = script_path.read_text(encoding="utf-8") if script_path.is_file() else None
        temporary_source = script_path.with_suffix(f".rb.{uuid.uuid4().hex}.tmp")
        temporary_source.write_text(ruby_source, encoding="utf-8", newline="\n")
        temporary_source.replace(script_path)

        reports_dir = scripts_dir / "reports"
        report_path = reports_dir / f"{script_id}-r{new_revision}-{uuid.uuid4().hex[:8]}.json"
        transport_dir = _generated_script_dir().expanduser().resolve()
        transport_dir.mkdir(parents=True, exist_ok=True)
        transport_path = transport_dir / f"studio-project-ruby-{uuid.uuid4().hex}.rb"
        if transport_path.exists() or transport_path.is_symlink():
            raise MCPCallError("Could not allocate a fresh Kongxing transport shim.")
        transport_script = self._build_transport_script(
            script_path,
            report_path,
            revision,
            root_pid,
            update_mode=update_mode,
            keep_expectations=keep_expectations,
            source_sha256=source_hash,
            allowed_mutation_names=allowed_mutation_names,
            allowed_mutation_paths=mutation_paths,
            linked_windows=linked_windows,
        )
        transport_path.write_text(transport_script, encoding="utf-8", newline="\n")

        def restore_failed_candidate() -> None:
            failed_path = reports_dir / f"{script_id}-r{new_revision}-{uuid.uuid4().hex[:8]}.failed.rb"
            try:
                if script_path.is_file():
                    failed_path.write_text(script_path.read_text(encoding="utf-8"), encoding="utf-8")
                if previous_source is None:
                    script_path.unlink(missing_ok=True)
                else:
                    script_path.write_text(previous_source, encoding="utf-8", newline="\n")
            except OSError:
                # Geometry rollback remains authoritative. A source-archive failure
                # must not mask the original SketchUp transaction failure.
                pass

        def persist_guard_state() -> None:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            pending_state = self.state_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            pending_state.write_text(json.dumps({"model_path": str(self.expected_model_path), "scripts": self.ruby_state}), encoding="utf-8")
            pending_state.replace(self.state_path)

        def restore_known_rollback() -> None:
            restore_failed_candidate()
            if previous_state_present:
                self.ruby_state[script_id] = old
            else:
                self.ruby_state.pop(script_id, None)
            persist_guard_state()

        def read_write_report() -> dict[str, Any]:
            try:
                value = json.loads(report_path.read_text(encoding="utf-8"))
                return value if isinstance(value, dict) else {}
            except (OSError, json.JSONDecodeError):
                return {}

        def record_uncertain_outcome(report: dict[str, Any]) -> None:
            pending = dict(self.ruby_state[script_id])
            if (report.get("status") in {"committed", "post_commit_error"} and
                    report.get("project_id") == self.project_id and
                    report.get("revision") == new_revision and
                    type(report.get("root_pid")) is int and report["root_pid"] > 0):
                pending.update(revision=new_revision, root_pid=report["root_pid"])
            pending.update(durability_status="unconfirmed", write_in_flight=True,
                           attempted_revision=new_revision, source_sha256=source_hash,
                           last_report=report_path.relative_to(self.project_dir).as_posix(),
                           outcome=report.get("status", "unknown"))
            self.ruby_state[script_id] = pending
            persist_guard_state()

        # Carry the last verified checkpoint for this write, including when a
        # previous write in the same turn already advanced past the turn's snapshot.
        if old.get("last_verification", {}).get("verified") is True and old.get("durable_checkpoint"):
            recovery_base = old
        else:
            recovery_base = None
        # Durable intent precedes native dispatch. If the process itself dies or
        # the RPC times out, a later turn cannot replay an unknown geometry write.
        self.ruby_state[script_id] = {**old, "durability_status": "unconfirmed", "write_in_flight": True,
                                     "attempted_revision": new_revision, "source_sha256": source_hash,
                                     "last_report": report_path.relative_to(self.project_dir).as_posix()}
        if recovery_base is not None:
            self.ruby_state[script_id]["recovery_base"] = recovery_base
        persist_guard_state()
        preserve_transport = False
        try:
            result = self.mcp.call("sketchup_eval_project_file", {
                "script_path": str(transport_path.resolve()),
                "operation_name": f"AI Architecture Studio project Ruby {script_id} r{new_revision}",
            })
        except Exception as error:
            report = read_write_report()
            if report.get("status") in {"aborted", "not_started"}:
                restore_known_rollback()
                raise
            preserve_transport = True
            record_uncertain_outcome(report)
            raise MCPCallError("The native write may have committed, but its outcome or disk checkpoint is unconfirmed. Keep SketchUp open and inspect recovery; do not repeat the write.") from error
        finally:
            if not preserve_transport:
                transport_path.unlink(missing_ok=True)

        report: dict[str, Any] = {}
        if report_path.is_file():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                report = {"status": "unreadable", "report_path": str(report_path)}
        if report.get("status") != "committed":
            detail = report.get("error") or (result.get("text") if isinstance(result, dict) else None) or "The transaction did not report a committed revision."
            if report.get("status") in {"aborted", "not_started"}:
                restore_known_rollback()
            else:
                record_uncertain_outcome(report)
                detail = "Native write outcome or disk checkpoint is unconfirmed; keep SketchUp open and do not repeat the write. " + str(detail)
            raise MCPCallError(str(detail))

        root_pid = report.get("root_pid")
        if not isinstance(root_pid, int):
            raise MCPCallError("The SketchUp transaction committed without returning its owned project root id.")
        identity_after = self.adapter.get_active_model_identity()
        if Path(str(identity_after.get("model_path") or "")).resolve() != self.expected_model_path:
            raise MCPCallError("The active SketchUp document changed during the project Ruby transaction.")
        if not isinstance(identity_after.get("model_guid"), str) or not identity_after.get("model_guid"):
            raise MCPCallError("SketchUp did not return the post-transaction model GUID.")
        # SketchUp can refresh a document GUID after a successful edit/save; the path
        # and upstream-owned root/revision are the persistent project identity.
        from .connector_instances import advance_document_pin
        advance_document_pin(self.project_dir, self.expected_model_path,
                             self.expected_model_guid, str(identity_after["model_guid"]))
        self.expected_model_guid = str(identity_after["model_guid"])
        # Persist at the transaction boundary, before screenshot/model readback
        # or the model's next inference can fail or the web request is interrupted.
        self.ruby_state[script_id].update(model_guid=self.expected_model_guid, revision=new_revision,
                                         root_pid=root_pid, last_precommit_keep_guard=precommit_keep_guard)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_state = self.state_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        temporary_state.write_text(json.dumps({"model_path": str(self.expected_model_path), "scripts": self.ruby_state}), encoding="utf-8")
        temporary_state.replace(self.state_path)

        # Archive the exact committed input before any later capture/readback can
        # fail. The mutable script file alone cannot replay a chain of patches.
        committed_source = report_path.with_suffix(".committed.rb")
        source_record = {
            "script_id": script_id, "revision": new_revision, "root_pid": root_pid,
            "update_mode": update_mode, "source_sha256": source_hash,
            "source_path": committed_source.relative_to(self.project_dir).as_posix(),
            "native_report": report_path.relative_to(self.project_dir).as_posix(),
            "allowed_mutation_paths": mutation_paths,
            "status": "NATIVE_COMMITTED_READBACK_PENDING",
        }
        try:
            with committed_source.open("xb") as stream:
                stream.write(ruby_source.encode("utf-8"))
            with (scripts_dir / "source_history.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(source_record, ensure_ascii=False) + "\n")
        except OSError as error:
            raise MCPCallError("Native geometry committed, but source archiving failed; stop further edits and recover the recorded revision.") from error

        # The native transaction is already committed; do not wait for the
        # model's next reply, review screenshots, or the end of the turn to
        # make it durable. If this fails, never retry the geometry silently.
        self._assert_active_model()
        durable_checkpoint = persist_committed_revision(
            project_dir=self.project_dir, project_id=self.project_id,
            model_path=self.expected_model_path, model_guid=self.expected_model_guid,
            script_id=script_id, revision=new_revision, root_pid=root_pid, mcp=self.mcp,
        )
        transition = durable_checkpoint.get('connector_transition')
        identity_after = self.refresh_active_model_snapshot(**({'connector_checkpoint': transition} if transition else {}))
        self.ruby_state[script_id]["model_guid"] = self.expected_model_guid
        # The file is durable, but its geometry is still awaiting native readback.
        self.ruby_state[script_id]["unverified_candidate_checkpoint"] = durable_checkpoint
        checkpoint_state = self.state_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        checkpoint_state.write_text(json.dumps({"model_path": str(self.expected_model_path), "scripts": self.ruby_state}), encoding="utf-8")
        checkpoint_state.replace(self.state_path)

        verification_result = self.inspect_owned({
            "script_id": script_id,
            "path": [],
            "offset": 0,
            "limit": 64,
        })
        try:
            owned_readback = json.loads(verification_result["contentItems"][0]["text"])
            write_verification = require_post_write_verification(
                report,
                owned_readback,
                expected_root_pid=root_pid,
                expected_revision=new_revision,
            )
            write_verification["direct_part_readback"] = [
                {"name": obj.get("name"), "bounds_mm": obj.get("bounds_mm")}
                for obj in owned_readback.get("objects", [])
            ]
            total = owned_readback.get("objects_total")
            write_verification["direct_part_count"] = total
            write_verification["direct_parts_complete"] = (
                type(total) is int and total == len(write_verification["direct_part_readback"])
                and owned_readback.get("offset") == 0 and owned_readback.get("next_offset") is None
                and not owned_readback.get("truncated"))
        except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValueError) as error:
            raise MCPCallError(f"Post-write read-back verification failed: {error}") from error

        # Read actual committed SKP root metadata; never infer calls from Ruby text.
        edit_scope_receipt = owned_readback.get("edit_scope_receipt")
        if allowed_mutation_names:
            if (not isinstance(edit_scope_receipt, dict) or
                    edit_scope_receipt.get("status") != "passed" or
                    edit_scope_receipt.get("allowed_top_level") != allowed_mutation_names or
                    edit_scope_receipt.get("allowed_paths") != mutation_paths or
                    edit_scope_receipt.get("guard") not in {"deep_exact_paths_v2", "deep_exact_paths_graph_v1"}):
                raise MCPCallError("SketchUp edit scope guard did not confirm unchanged unrelated geometry.")
            if linked_windows:
                proofs = edit_scope_receipt.get("shared_definition_proofs", [])
                if (edit_scope_receipt["guard"] != "deep_exact_paths_graph_v1" or len(proofs) != 1
                        or proofs[0].get("contract") != "all_document_definition_occurrences_v1"
                        or sorted(row["path"] for row in proofs[0]["occurrences"]) != sorted(mutation_paths)
                        or any(row["root_pid"] != root_pid or row["locked"] for row in proofs[0]["occurrences"])):
                    raise MCPCallError("Shared window occurrence proof missing or inconsistent. Reconcile before retry.")
        method_ledger = owned_readback.get("oss_method_ledger")
        if (not isinstance(method_ledger, dict)
                or method_ledger.get("schema_version") != 1
                or method_ledger.get("source_sha256") != source_hash
                or not isinstance(method_ledger.get("events"), list)):
            method_ledger = {
                "schema_version": 1, "status": "missing_or_unverified",
                "source_sha256": source_hash, "events": [],
            }
        else:
            method_ledger = {**method_ledger, "status": "committed_readback"}
        method_ledger["script_id"] = script_id
        method_ledger["revision"] = new_revision
        method_ledger["root_pid"] = root_pid
        method_adoption = assess_method_adoption(
            load_construction_strategy(self.project_dir), method_ledger,
        )

        # Verify planned nested targets as well as root pagination. A root-only
        # list cannot prove a nested floor/roof disappeared after a safe edit.
        strategy_progress = None
        strategy = load_construction_strategy(self.project_dir)
        if strategy is not None:
            try:
                names: list[list[str]] = []
                seen: set[str] = set()
                first_count: int | None = None
                offset = 0
                full_page = True
                while full_page and offset < 600:
                    page_result = self.inspect_owned({
                        "script_id": script_id, "path": [], "offset": offset, "limit": 100,
                    })
                    page = json.loads(page_result["contentItems"][0]["text"])
                    total = page.get("objects_total")
                    objects = page.get("objects")
                    if (type(total) is not int or total < 0 or total > 600
                            or not isinstance(objects, list)):
                        raise ValueError("Owned readback pagination is invalid or exceeds cap.")
                    if first_count is None:
                        first_count = total
                    elif total != first_count:
                        raise ValueError("Owned readback total changed during pagination.")
                    for item in objects:
                        name = item.get("name") if isinstance(item, dict) else None
                        if not isinstance(name, str) or not name or name in seen:
                            raise ValueError("Unnamed or duplicated owned geometry prevents progress certification.")
                        names.append([name])
                        seen.add(name)
                    offset += len(objects)
                    if not objects or offset >= total:
                        full_page = False
                complete = first_count is not None and offset == first_count
                if complete:
                    from .strategy_progress import collect_verified_strategy_paths
                    names = collect_verified_strategy_paths(
                        strategy, names,
                        lambda paths: self.inspect_owned_batch(script_id, paths),
                    )
                strategy_progress = persist_verified_strategy_progress(
                    self.project_dir, script_id=script_id, revision=new_revision,
                    root_pid=root_pid, named_paths=names, full_readback=complete,
                )
            except (ValueError, MCPCallError, KeyError, IndexError, TypeError,
                    json.JSONDecodeError, OSError) as error:
                strategy_progress = {
                    "status": "NOT_VERIFIED", "reason": str(error)[:240],
                    "revision": new_revision,
                }

        # Keep the deterministic receipt even if later viewport capture fails.
        # The report/receipt pair is immutable evidence for this revision.
        receipt_path = report_path.with_suffix(".verification.json")
        receipt_path.write_text(json.dumps(write_verification, ensure_ascii=False, indent=2), encoding="utf-8")
        verified = {
            "model_guid": self.expected_model_guid,
            "revision": new_revision,
            "root_pid": root_pid,
            "source_sha256": source_hash,
            "last_report": report_path.relative_to(self.project_dir).as_posix(),
            "last_screenshot": None,
            "last_verification": write_verification,
            "last_verification_report": receipt_path.relative_to(self.project_dir).as_posix(),
            "last_precommit_keep_guard": precommit_keep_guard,
            "last_oss_method_ledger": method_ledger,
            "last_edit_scope_receipt": edit_scope_receipt,
            "last_strategy_progress": strategy_progress,
            "last_oss_method_adoption": method_adoption,
            "durable_checkpoint": durable_checkpoint,
            "durability_status": "saved_unverified_reopen",
            "quarantined_source_sha256": old.get('quarantined_source_sha256',[]),
        }
        self.ruby_state[script_id] = verified
        persist_guard_state()

        model_info = self.adapter.get_model_info()
        image_path = self.project_dir / "outputs" / "renders" / f"ruby-{script_id}-r{new_revision}.png"
        image_bytes = None
        capture_error = None
        try:
            if image_path.is_symlink() or not image_path.parent.resolve().is_relative_to(self.project_dir):
                raise MCPCallError("Screenshot output escaped the project render directory.")
            image_path.parent.mkdir(parents=True, exist_ok=True)
            self.adapter.capture_view(image_path)
            if not image_path.is_file() or not 0 < image_path.stat().st_size <= 8 * 1024 * 1024:
                raise MCPCallError("SketchUp did not write a usable review screenshot (limit 8 MB).")
            image_bytes = image_path.read_bytes()
        except (MCPCallError, OSError) as error:
            # A failed preview is separate from the already verified native commit.
            capture_error = str(error)
        # View export can change the GUID. A lost identity still blocks writes.
        identity_after = self.refresh_active_model_snapshot()
        screenshot = image_path.relative_to(self.project_dir).as_posix() if image_bytes else None

        verified.update(model_guid=self.expected_model_guid, last_screenshot=screenshot)
        persist_guard_state()
        summary = {
            "script_id": script_id,
            "script_revision": new_revision,
            "source_sha256": source_hash,
            "transaction": report,
            "model_identity": {
                "guid": identity_after.get("model_guid"),
                "model_name": Path(str(identity_before.get("model_path") or "")).name,
            },
            "model_readback": _safe_model_readback(model_info),
            "write_verification": write_verification,
            "durable_checkpoint": durable_checkpoint,
            "precommit_keep_guard": precommit_keep_guard,
            "oss_method_ledger": method_ledger,
            "edit_scope_receipt": edit_scope_receipt,
            "strategy_progress": strategy_progress,
            "oss_method_adoption": method_adoption,
            "component_assembly_diagnostics": native_component_diagnostics(report.get("owned_after") or {}),
            "screenshot": screenshot,
            "capture_status": "SAVED" if screenshot else "PENDING",
            "transport": ("K Studio public paired sketchup_eval_project_file"
                          if getattr(self.mcp, 'requires_document_binding', False)
                          else "configured sketchup_eval_project_file"),
        }
        if capture_error:
            summary["capture_error"] = capture_error
        content = [{"type": "inputText", "text": json.dumps(summary, ensure_ascii=False, indent=2)}]
        if image_bytes:
            content.append({"type": "inputImage", "imageUrl": "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")})
        return {"success": True, "contentItems": content}


def _safe_model_readback(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"value": value}
    allowed = {"entity_count", "units", "selection_count", "bounds", "bounds_m", "model_bounds_m", "model_name", "active_entities", "status", "ok", "success"}
    result: dict[str, Any] = {}
    for key, item in value.items():
        if any(term in key.lower() for term in ("token", "secret", "auth")):
            continue
        if "path" in key.lower() and isinstance(item, str):
            result[key] = Path(item).name
        elif key in allowed:
            result[key] = item
    return result
