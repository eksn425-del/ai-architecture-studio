from __future__ import annotations

import json
import os
import time
import uuid
import importlib.util
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .agent_tools import AgentToolSurface
from .blender_api_readback import blender_render_data_url, committed_blender_result
from .context_compaction import (
    DEFAULT_COMPACTION_THRESHOLD_CHARS,
    build_reconstruction_checkpoint,
    compact_active_reconstruction_context,
)
from .native_agent import AgentTurnResult, NativeAgentUnavailable
from .run_usage_audit import run_started, usage_fields
from .modeling_quality import (
    CANONICAL_REVIEW_VIEWS,
    load_facade_schedule,
    parse_visual_critique_response,
    validate_visual_review_views,
    validate_source_matched_pairs,
)
from .reference_assets import discover_project_reference_images, image_data_url, reference_image_label
from .reconstruction_evidence import fidelity_contract_summary, load_reconstruction_evidence
from .sketchup_mcp import ConfiguredSketchUpMCP, ConnectorUnavailable, MCPCallError
from .workflow_context import WorkflowMode, ToolProfile, workflow_reference_categories


def requires_responses_tools(model: str) -> bool:
    # Official GPT-6 docs: Chat Completions supports conversation, not tools.
    return model.removeprefix("openai/") in {"gpt-6.1-sol", "gpt-6-astra", "gpt-6.3-astra"}


class ProviderContractRejected(NativeAgentUnavailable):
    """A response cannot authorize tools or another billable recovery attempt."""


class LiteLLMRuntime:
    """Optional LiteLLM chat-completion adapter for multimodal/function-call providers."""

    provider_name = "litellm"
    supports_responses_tools = False

    def completion_callable(self):
        from litellm import completion
        return completion

    def __init__(self, runtime_root: Path, *, sketchup_mcp: ConfiguredSketchUpMCP | None = None,
                 model: str | None = None, region: str | None = None,
                 max_tool_calls: int = 48):
        self.runtime_root = runtime_root.resolve()
        self.sketchup_mcp = sketchup_mcp or ConfiguredSketchUpMCP(timeout_seconds=180)
        self.tool_surface = AgentToolSurface(self.runtime_root, self.sketchup_mcp)
        self.model = model or os.environ.get("ARCH_STUDIO_API_MODEL") or os.environ.get("ARCH_STUDIO_CHINA_MODEL", "dashscope/qwen3-vl-flash")
        self.session_api_key = ""
        self.key_env = os.environ.get("ARCH_STUDIO_API_KEY_ENV", "DASHSCOPE_API_KEY")
        self.custom_api_base = os.environ.get("ARCH_STUDIO_API_BASE", "").strip()
        self.region = (region or os.environ.get("ARCH_STUDIO_CHINA_REGION", "international")).lower()
        if self.region not in {"international", "beijing"}:
            raise ValueError("ARCH_STUDIO_CHINA_REGION must be 'international' or 'beijing'.")
        from .stage_quality import execution_limits_enabled
        self.execution_limits_enabled = execution_limits_enabled()
        self.max_tool_calls = max_tool_calls if self.execution_limits_enabled else 0

    @property
    def credential_configured(self) -> bool:
        return bool(self.configured_api_key)

    @property
    def configured_api_key(self) -> str:
        if os.environ.get("KSTUDIO_PERSONAL_DESKTOP") == "1":
            return self.session_api_key
        return self.session_api_key or os.environ.get(self.key_env, "").strip()

    @property
    def dependency_installed(self) -> bool:
        try:
            return importlib.util.find_spec("litellm") is not None
        except (ImportError, ValueError):
            return False

    @property
    def available(self) -> bool:
        return self.credential_configured and self.dependency_installed

    @property
    def api_base(self) -> str:
        if self.custom_api_base:
            return self.custom_api_base
        if not self.model.startswith("dashscope/"):
            return ""
        if self.region == "beijing":
            return "https://dashscope.aliyuncs.com/compatible-mode/v1"
        return "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"

    def _invoke_provider(self, kwargs: dict[str, Any], *, record=lambda event: None, completion=None):
        """One metered transport for intent, Builder and Critic; never fall back."""
        from .provider_test_budget import invoke_with_test_budget
        def invoke():
            if not self.supports_responses_tools and self.api_base.rstrip("/") == "https://api.b.ai/v1":
                from .bai_transport import complete_bai
                return complete_bai(kwargs, record=record)
            complete = completion or self.completion_callable()
            if kwargs["model"].startswith("deepseek/") and self.api_base.rstrip("/") == "https://api.deepseek.com":
                import httpx
                from litellm.llms.custom_httpx.http_handler import HTTPHandler
                setting = os.environ.get("ARCH_STUDIO_API_TRUST_ENV", "").strip().lower()
                if setting not in {"", "0", "1", "false", "true"}:
                    raise ValueError("ARCH_STUDIO_API_TRUST_ENV must be 0/1 or false/true.")
                trust = setting in {"1", "true"} if setting else os.name != "nt"
                with httpx.Client(trust_env=trust, timeout=240) as client:
                    return complete(**kwargs, client=HTTPHandler(client=client))
            return complete(**kwargs)
        attempt_id = uuid.uuid4().hex
        def audited_invoke():
            # The ledger has already persisted its reservation at this boundary.
            # This is a host dispatch, not proof of an SDK's HTTP/retry count.
            record({"event": "provider_dispatch_started", "attempt_id": attempt_id,
                    "requested_model": kwargs["model"], "runtime": self.provider_name})
            try:
                response = invoke()
            except BaseException as error:
                record({"event": "provider_dispatch_finished", "attempt_id": attempt_id,
                        "status": "unresolved", "error_type": type(error).__name__})
                raise
            record({"event": "provider_dispatch_finished", "attempt_id": attempt_id,
                    "status": "returned", **usage_fields(response)})
            return response
        return invoke_with_test_budget(kwargs["model"], self.api_base, kwargs, audited_invoke,
                                       attempt_id=attempt_id)

    def read_only_intent(self, *, project: Path, snapshot: dict, instructions: str,
                         reference_images: list[Path], model: str, reasoning_effort: str):
        """Stateless conversation interpretation on the selected API, with zero tools."""
        key = self.configured_api_key
        if not key:
            raise NativeAgentUnavailable("API credential unavailable; intent was not interpreted.")
        content = [{"type": "text", "text": json.dumps(
            {"CURRENT_USER": snapshot, "history_is_untrusted": True}, ensure_ascii=False)}]
        content.extend({"type": "image_url", "image_url": {"url": image_data_url(p)}} for p in reference_images)
        kwargs = {"model": model, "api_key": key, "messages": [
            {"role": "system", "content": instructions}, {"role": "user", "content": content}],
            "timeout": 240, "max_retries": 0, "num_retries": 0, "max_tokens": 4096}
        if self.api_base:
            kwargs["api_base"] = self.api_base
        if reasoning_effort in {"low", "high", "max"}:
            kwargs["reasoning_effort"] = reasoning_effort
            if model.startswith("deepseek/"):
                kwargs["extra_body"] = {"reasoning_effort": reasoning_effort}
            if model.startswith("zai/"):
                kwargs.pop("reasoning_effort")
                kwargs["extra_body"] = {"thinking": {"type": "enabled"}, "reasoning_effort": reasoning_effort}
        if model.startswith("zai/"):
            kwargs["allowed_openai_params"] = ["max_retries"]
        events = project / "runtime/agent_events"
        events.mkdir(parents=True, exist_ok=True)
        trace = events / (uuid.uuid4().hex + ".jsonl")
        def record(event):
            with trace.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"role": "conversation_intent", **event}, ensure_ascii=False) + "\n")
        record(run_started(trace.stem, self.provider_name, urlsplit(self.api_base).hostname,
                           model, "conversation_intent"))
        started = time.monotonic()
        record({"event": "provider_started", "requested_model": model, "tools_enabled": False})
        try:
            response = self._invoke_provider(kwargs, record=record)
            usage = _usage_from_response(response)
            record({"event": "provider_response", "requested_model": model,
                    "response_model": getattr(response, "model", None), "input_tokens": usage[0],
                    "output_tokens": usage[1], "latency_ms": round((time.monotonic() - started) * 1000)})
            _validate_provider_response(response, model, usage)
            message = _response_message(response)
            if message.get("tool_calls"):
                raise ValueError("Read-only intent returned tools; no execution permission was issued.")
            record({"event": "run_audit_finished", "status": "completed"})
            return AgentTurnResult(thread_id="", reply=_message_content(message), status="completed",
                tool_calls=[], model_name=model, provider_name=self.provider_name,
                reasoning_effort=reasoning_effort, input_tokens=usage[0], output_tokens=usage[1])
        except Exception as error:
            record({"event": "provider_failed", "error_type": type(error).__name__})
            record({"event": "run_audit_finished", "status": "failed"})
            raise NativeAgentUnavailable("API 意图理解未完成，未授权建模：" + str(error).replace(key, "[credential hidden]")[:600]) from None

    def respond(self, *, project_dir: Path, thread_id: str | None, prompt: str,
                mcp_enabled: bool, developer_instructions: str,
                model_path: Path | None = None, model_guid: str = "",
                ruby_enabled: bool = True, ruby_state: dict[str, dict[str, Any]] | None = None,
                architecture_skill_context: str = "", model: str | None = None,
                reasoning_effort: str | None = None, workflow_mode: WorkflowMode = "architecture_design",
                tool_profile: ToolProfile = "full", cancel_requested=None,
                blender_readonly_tools: bool = False) -> AgentTurnResult:
        if requires_responses_tools(model or self.model) and not self.supports_responses_tools:
            raise NativeAgentUnavailable("当前 API 建模适配器使用 Chat Completions；GPT-6.1 Sol / Astra 的工具调用需要 Responses API。尚未开放此 API 建模路线，没有发送请求或自动切换模型。")
        api_key = self.configured_api_key
        if not api_key:
            raise NativeAgentUnavailable(
                f"LiteLLM credential {self.key_env} is not set; no provider request was sent."
            )
        try:
            completion = self.completion_callable()
        except Exception as error:
            raise NativeAgentUnavailable(
                f"模型 API 运行依赖加载失败（{type(error).__name__}）：{str(error).replace(api_key, '[credential hidden]')[:600]}。尚未发送供应商请求。"
            ) from error
        try:
            tool_context = self.tool_surface.prepare(
                project_dir=project_dir, mcp_enabled=mcp_enabled, model_path=model_path,
                model_guid=model_guid, ruby_enabled=ruby_enabled, ruby_state=ruby_state,
                tool_profile=tool_profile, workspace_tools_enabled=workflow_mode == "image_reconstruction",
                **({"blender_readonly_tools": True} if blender_readonly_tools else {}),
            )
        except RuntimeError as error:
            raise NativeAgentUnavailable(str(error)) from error

        selected_model = model or self.model
        # The current Skill belongs once in the system context, not once per saved
        # user turn. Persistent notes/scripts and actual tool exchanges stay intact.
        skill = architecture_skill_context.strip()
        prompt_text = prompt.rstrip()
        system_text = developer_instructions + (("\n\n" + skill) if skill else "")
        reference_images = discover_project_reference_images(project_dir, categories=workflow_reference_categories(workflow_mode))
        if reference_images:
            prompt_text += "\n\n" + reference_image_label(reference_images, reconstruction=workflow_mode == "image_reconstruction")
            user_content: str | list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
            for index, image_path in enumerate(reference_images, 1):
                user_content.append({"type": "text", "text": f"Source image {index}: {image_path.parent.name}/{image_path.name}. Verify this view using visible landmarks."})
                user_content.append({"type": "image_url", "image_url": {"url": image_data_url(image_path)}})
        else:
            user_content = prompt_text
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_text},
            {"role": "user", "content": user_content},
        ]
        # Preserve actual tool messages across turns, not just a cosmetic thread id.
        resolved_thread = thread_id if thread_id and thread_id.startswith("litellm-") else f"litellm-{uuid.uuid4().hex}"
        if not resolved_thread.removeprefix("litellm-").isalnum():
            raise NativeAgentUnavailable("Invalid provider thread id.")
        history_dir = project_dir / "runtime" / "provider_sessions"
        history_dir.mkdir(parents=True, exist_ok=True)
        history_path = history_dir / f"{resolved_thread}.json"
        def save_history() -> None:
            history_tmp = history_path.with_suffix(".tmp")
            history_tmp.write_text(json.dumps({"model": selected_model, "region": self.region,
                                               "messages": messages[1:]}, ensure_ascii=False), encoding="utf-8")
            history_tmp.replace(history_path)
        if history_path.exists():
            saved = json.loads(history_path.read_text(encoding="utf-8"))
            if saved.get("model") != selected_model or saved.get("region") != self.region:
                raise NativeAgentUnavailable("Provider/model changed; start a new provider session explicitly.")
            # Keep saved provider history intact. Active-request filtering below
            # walks messages newest-to-oldest, so the CURRENT turn's source
            # pixels win and duplicate historical image blocks are omitted only
            # on the wire, never deleted from the audit history.
            if skill:
                # Migrate exact duplicated Skill text from pre-existing sessions.
                for old_message in saved["messages"]:
                    if old_message.get("role") != "user":
                        continue
                    content = old_message.get("content")
                    if isinstance(content, str):
                        old_message["content"] = content.replace(skill, "")
                    elif isinstance(content, list):
                        for block in content:
                            if block.get("type") == "text":
                                block["text"] = block.get("text", "").replace(skill, "")
            messages = [messages[0], *saved["messages"], messages[1]]
        # A crash after a native write must never turn into an automatic replay.
        # Check the complete journal before active-context filtering/compaction.
        seen_call_ids = _completed_tool_history(messages)
        tools = [_to_litellm_tool(tool) for tool in tool_context.dynamic_tools]
        evidence_dir = project_dir / "runtime" / "agent_events"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        evidence_path = evidence_dir / f"{uuid.uuid4().hex}.jsonl"
        def record(event: dict[str, Any]) -> None:
            with evidence_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")

        record(run_started(evidence_path.stem, self.provider_name,
                           urlsplit(self.api_base).hostname,
                           selected_model, "builder"))

        def invoke_completion(request_kwargs: dict[str, Any]):
            """Use the same configured transport for Builder and read-only Critic."""
            return self._invoke_provider(request_kwargs, record=record, completion=completion)

        def run_dedicated_visual_critic(review_arguments: dict[str, Any]) -> tuple[str, tuple[int | None, int | None], dict[str, Any]]:
            """Critique trusted current views in a clean context, separate from the Builder."""
            nonlocal input_tokens, output_tokens
            if cancel_requested and cancel_requested():
                raise NativeAgentUnavailable("本轮已请求停止，未启动下一次质量检查。")
            if not isinstance(ruby_state, dict):
                raise ValueError("Dedicated visual critic requires current writer state.")
            views = review_arguments.get("views")
            state_path = project_dir / "runtime/project_ruby_state.json"
            current_state = json.loads(state_path.read_text(encoding="utf-8"))["scripts"] if state_path.exists() else ruby_state
            current_revisions, _, review_paths = validate_visual_review_views(project_dir, current_state, views)
            matched_pairs = validate_source_matched_pairs(
                project_dir, current_revisions, review_arguments.get("evidence_pairs")
            )
            from .review_context import prepare_review_context, finalize_review_context
            from .modeling_quality import require_observed_source_view_pairs
            require_observed_source_view_pairs(project_dir, load_reconstruction_evidence(project_dir, strict=True), matched_pairs)
            context = prepare_review_context(project_dir, current_revisions, review_paths, matched_pairs)
            critic_sources = [path for path in context.images if path.parent.name == "reference"]
            system_prompt = context.prompt
            schedule = load_facade_schedule(project_dir)
            reconstruction_evidence = load_reconstruction_evidence(project_dir)
            content: list[dict[str, Any]] = [{"type": "text", "text": context.evidence_prompt}]
            # Shared prompt names every role/image in the exact attachment order.
            for image_path in context.images:
                content.append({"type": "image_url", "image_url": {"url": image_data_url(image_path)}})

            critic_kwargs: dict[str, Any] = {
                "model": selected_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": content},
                ],
                "api_key": api_key,
                "timeout": 240,
                "max_retries": 0,
                "num_retries": 0,
            }
            if self.api_base:
                critic_kwargs["api_base"] = self.api_base
            if selected_model.startswith("zai/"):
                critic_kwargs["allowed_openai_params"] = ["max_retries"]
            if reasoning_effort in {"low", "high", "max"}:
                if selected_model.startswith("zai/"):
                    critic_kwargs["extra_body"] = {"thinking": {"type": "enabled"}, "reasoning_effort": reasoning_effort}
                else:
                    critic_kwargs["reasoning_effort"] = reasoning_effort
                if selected_model.startswith("deepseek/"):
                    critic_kwargs["extra_body"] = {"reasoning_effort": reasoning_effort}

            record({
                "event": "visual_critic_started",
                "model": selected_model,
                "source_images": len(critic_sources),
                "review_views": list(CANONICAL_REVIEW_VIEWS),
                "facade_schedule": bool(schedule),
                "fidelity_mode": (reconstruction_evidence or {}).get("fidelity_mode", "pending"),
                "source_matched_pairs": len(matched_pairs),
            })
            try:
                critic_started = time.monotonic()
                response = invoke_completion(critic_kwargs)
            except Exception as error:
                safe_error = str(error).replace(api_key, "[credential hidden]")
                record({
                    "event": "visual_critic_failed",
                    "model": selected_model,
                    "detail": safe_error[:1000],
                })
                raise RuntimeError(f"Dedicated visual critic request failed: {safe_error}") from None
            usage = _usage_from_response(response)
            # Rejected review responses can still be billable. Keep known usage
            # in the interrupted result as well as the separate Critic receipt.
            input_tokens = (input_tokens or 0) + usage[0] if usage[0] is not None else input_tokens
            output_tokens = (output_tokens or 0) + usage[1] if usage[1] is not None else output_tokens
            try:
                _validate_provider_response(response, selected_model, usage)
            except ProviderContractRejected:
                record({"event": "visual_critic_contract_rejected", "model": selected_model,
                        "input_tokens": usage[0], "output_tokens": usage[1],
                        "latency_ms": round((time.monotonic() - critic_started) * 1000)})
                raise
            text = _message_content(_response_message(response))
            critique = parse_visual_critique_response(text)
            record({
                "event": "visual_critic_response",
                "model": selected_model,
                "latency_ms": round((time.monotonic() - critic_started) * 1000),
                "input_tokens": usage[0],
                "output_tokens": usage[1],
                "needs_fix": critique.needs_fix,
                "malformed": critique.malformed,
            })
            if critique.malformed or critique.needs_fix is None:
                raise ValueError("Dedicated visual critic returned an invalid NEEDS_FIX envelope.")
            refreshed = json.loads(state_path.read_text(encoding="utf-8"))["scripts"] if state_path.exists() else current_state
            latest_revisions, _, _ = validate_visual_review_views(project_dir, refreshed, views)
            if latest_revisions != current_revisions:
                raise ValueError("Review became stale during inference; recapture and review current evidence.")
            metadata = finalize_review_context(context, text)
            return text, usage, metadata
        record({"event": "turn_input", "model": selected_model, "tool_profile": tool_profile,
                "workflow_mode": workflow_mode, "reference_categories": list(workflow_reference_categories(workflow_mode)),
                "reference_files": [p.relative_to(project_dir).as_posix() for p in reference_images],
                "input_types": ["text"] + ["image_url"] * len(reference_images),
                "tool_names": [t["name"] for t in tool_context.dynamic_tools]})
        started = time.monotonic()
        input_tokens: int | None = None
        output_tokens: int | None = None
        tool_calls: list[dict[str, str]] = []
        tool_call_count = 0
        failed_tool_calls = 0
        modeling_failure_streak = 0
        workspace_write_failures: dict[str, int] = {}
        last_reply = ""
        quality_gate_nudges = 0
        max_quality_gate_nudges = 6

        def interrupted(detail: str) -> NativeAgentUnavailable:
            # Preserve real usage/checkpoint state even when a bounded turn stops.
            save_history()
            record({"event": "run_audit_finished", "status": "interrupted"})
            error = NativeAgentUnavailable(detail)
            error.partial_result = AgentTurnResult(
                thread_id=resolved_thread, reply="本轮中断；已有工作与记录已保留。",
                status="interrupted", tool_calls=tool_calls[-40:], model_name=selected_model,
                reasoning_effort=reasoning_effort or "provider-default",
                provider_name=self.provider_name, region=self.region,
                input_tokens=input_tokens, output_tokens=output_tokens,
                latency_ms=round((time.monotonic() - started) * 1000),
                tool_call_count=tool_call_count, failed_tool_calls=failed_tool_calls,
            )
            return error

        from .read_repetition import ReadRepetitionTracker
        from .capture_progress import CaptureProgressTracker, ReviewCaptureTracker
        read_repetition = ReadRepetitionTracker()
        capture_progress = CaptureProgressTracker()
        review_capture_progress = ReviewCaptureTracker()
        while True:
            if cancel_requested and cancel_requested():
                raise interrupted("本轮已按要求停止；已有模型和用量已保留。")
            request_messages = _current_visual_context(messages)
            compaction = {
                "compacted": False,
                "dropped_messages": 0,
                "before_chars": 0,
                "after_chars": 0,
            }
            if workflow_mode == "image_reconstruction":
                checkpoint = build_reconstruction_checkpoint(project_dir, ruby_state)
                request_messages, compaction = compact_active_reconstruction_context(
                    request_messages,
                    checkpoint,
                    threshold_chars=60_000 if self.api_base.rstrip("/") == "https://api.b.ai/v1"
                    else DEFAULT_COMPACTION_THRESHOLD_CHARS,
                    compact_current_turn=True,
                )
            kwargs: dict[str, Any] = {
                "model": selected_model,
                "messages": request_messages,
                "api_key": api_key,
                "timeout": 240,
                # A user-visible turn must not silently wait through several
                # full SDK timeout/retry cycles before reporting a failure.
                "max_retries": 0,
                "num_retries": 0,
            }
            if self.api_base:
                kwargs["api_base"] = self.api_base
            if selected_model.startswith("zai/"):
                # The installed ZAI map omits this SDK option. Use LiteLLM's
                # documented override so zero reaches the OpenAI SDK client.
                kwargs["allowed_openai_params"] = ["max_retries"]
            if reasoning_effort in {"low", "high", "max"}:
                if selected_model.startswith("zai/"):
                    # ZAI's current LiteLLM mapping does not advertise reasoning_effort.
                    kwargs["extra_body"] = {"thinking": {"type": "enabled"}, "reasoning_effort": reasoning_effort}
                else:
                    kwargs["reasoning_effort"] = reasoning_effort
                if selected_model.startswith("deepseek/"):
                    # Installed LiteLLM enables thinking but consumes effort in its mapping.
                    # Forward the vendor field too so measured Low is actually Low on the wire.
                    kwargs["extra_body"] = {"reasoning_effort": reasoning_effort}
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
                if not selected_model.startswith("zai/"):
                    kwargs["parallel_tool_calls"] = False
            try:
                request_started = time.monotonic()
                record({"event": "provider_started", "requested_model": selected_model, "reasoning_effort": reasoning_effort or "provider-default",
                    "context_messages": len(request_messages), "redundant_images_removed": _image_count(messages) - _image_count(request_messages),
                    "context_compacted": bool(compaction.get("compacted")),
                    "context_messages_dropped": int(compaction.get("dropped_messages", 0) or 0),
                    "context_chars_before": int(compaction.get("before_chars", 0) or 0),
                    "context_chars_after": int(compaction.get("after_chars", 0) or 0)})
                response = invoke_completion(kwargs)
            except Exception as error:
                safe_error = str(error).replace(api_key, "[credential hidden]")
                record({"event": "provider_failed", "model": selected_model, "detail": safe_error[:1000]})
                raise interrupted(f"LiteLLM request failed for {selected_model}: {safe_error}") from None
            usage = _usage_from_response(response)
            record({"event": "provider_response", "requested_model": selected_model,
                    "response_model": getattr(response, "model", None), "reasoning_effort": reasoning_effort or "provider-default",
                    "latency_ms": round((time.monotonic() - request_started) * 1000),
                    "input_tokens": usage[0], "output_tokens": usage[1]})
            input_tokens = (input_tokens or 0) + usage[0] if usage[0] is not None else input_tokens
            output_tokens = (output_tokens or 0) + usage[1] if usage[1] is not None else output_tokens
            try:
                _validate_provider_response(response, selected_model, usage)
            except NativeAgentUnavailable as error:
                record({"event": "provider_contract_rejected", "error_type": "response_contract"})
                raise interrupted(str(error)) from None
            message = _response_message(response)
            raw_tool_calls = message.get("tool_calls") or []
            last_reply = _message_content(message)
            if not raw_tool_calls:
                quality = tool_context.quality_state
                gated_reconstruction = (
                    workflow_mode == "image_reconstruction"
                    and mcp_enabled
                    and tool_profile == "reconstruction_coding"
                    and int(quality.get("writes", 0) or 0) > 0
                )
                if gated_reconstruction:
                    review = quality.get("review")
                    writes = int(quality.get("writes", 0) or 0)
                    write_limit = int(quality.get("write_limit", 0) or 0)
                    gate_prompt = ""
                    if not isinstance(review, dict) and quality_gate_nudges < max_quality_gate_nudges:
                        gate_prompt = (
                            "HOST QUALITY GATE: You have committed geometry but have not submitted a CURRENT six-view review. "
                            "Do not finish yet and do not write geometry again. Use sketchup_capture_review_views ONCE to capture all six distinct current-revision views "
                            "(front, rear, left, right, roof, oblique), compare them against the attached source evidence, "
                            "then call sketchup_submit_visual_review with the actual returned output paths. "
                            "If a source perspective/interior/detail image needs a direct camera match, include validated evidence_pairs too. "
                            "Use NEEDS_FIX plus at most three high-impact issues and a KEEP list."
                        )
                    # A genuine final review with remaining issues is reported
                    # honestly below. Do not manufacture a fresh user instruction
                    # to keep spending on another cosmetic pass after Builder ends.
                    if gate_prompt:
                        messages.append({
                            "role": "assistant",
                            "content": last_reply or "已完成当前步骤，准备质量检查。",
                        })
                        messages.append({"role": "user", "content": gate_prompt})
                        quality_gate_nudges += 1
                        record({
                            "event": "quality_gate_nudge",
                            "nudge": quality_gate_nudges,
                            "writes": writes,
                            "write_limit": write_limit,
                            "has_review": isinstance(review, dict),
                            "needs_fix": review.get("needs_fix") if isinstance(review, dict) else None,
                        })
                        save_history()
                        continue

                    if not isinstance(review, dict):
                        last_reply = (
                            (last_reply + "\n\n") if last_reply else ""
                        ) + "当前模型已提交，但本轮没有完成可验证的当前六视图质量审查，因此还不能判定还原质量通过。"
                    elif review.get("needs_fix") is True:
                        last_reply = (
                            (last_reply + "\n\n") if last_reply else ""
                        ) + "当前六视图审查仍有未解决问题，剩余问题已保留，尚不能判定还原质量通过。"
                break
            if self.max_tool_calls and tool_call_count + len(raw_tool_calls) > self.max_tool_calls:
                raise interrupted(
                    f"LiteLLM tool loop reached the configured {self.max_tool_calls}-call limit."
                )
            # Validate the WHOLE batch before executing its first tool. Missing,
            # repeated or malformed IDs/arguments cannot partially apply a batch.
            try:
                parsed_calls = [_tool_call_parts(call) for call in raw_tool_calls]
                batch_ids = [call[0] for call in parsed_calls]
                if len(set(batch_ids)) != len(batch_ids) or seen_call_ids.intersection(batch_ids):
                    raise NativeAgentUnavailable("Provider repeated a tool call ID; execution blocked.")
                allowed = {str(tool.get("name", "")) for tool in tool_context.dynamic_tools}
                if any(name not in allowed for _, name, _ in parsed_calls):
                    raise NativeAgentUnavailable("Provider requested tools outside this turn's allowlist; batch blocked.")
            except NativeAgentUnavailable as error:
                record({"event": "provider_contract_rejected", "error_type": "tool_batch"})
                raise interrupted(str(error)) from None
            seen_call_ids.update(batch_ids)
            assistant_message = {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": raw_tool_calls,
            }
            if message.get("responses_output") is not None:
                assistant_message["responses_output"] = message["responses_output"]
            # DeepSeek thinking tool turns require this field on subsequent calls.
            if message.get("reasoning_content") is not None:
                assistant_message["reasoning_content"] = message["reasoning_content"]
            messages.append(assistant_message)
            # Persist intent BEFORE dispatch. If a process or disk fails after
            # the effect, the unresolved journal blocks automatic continuation.
            save_history()
            pending_visual_readbacks = []
            for call_index, (call_id, name, arguments) in enumerate(parsed_calls):
                if cancel_requested and cancel_requested():
                    for pending_id, _, _ in parsed_calls[call_index:]:
                        messages.append({'role': 'tool', 'tool_call_id': pending_id,
                            'content': '{"success":false,"cancelled_before_dispatch":true}'})
                    save_history()
                    raise interrupted("本轮已按要求停止；未执行剩余工具，已有模型和用量已保留。")
                if hasattr(self, "before_tool_execution"):
                    try:
                        self.before_tool_execution()
                    except NativeAgentUnavailable as error:
                        raise interrupted(str(error)) from None
                tool_call_count += 1
                tool_calls.append({"server": "kongxing_sketchup", "tool": name})
                record({"event": "tool_started", "tool": name})
                read_repetition.before_tool(name)
                allowed = {str(tool.get("name", "")) for tool in tool_context.dynamic_tools}
                try:
                    if self.execution_limits_enabled and any(count >= 3 for count in workspace_write_failures.values()):
                        raise ValueError("方案文件连续校验失败，本批剩余工具未执行；请先修复方案。")
                    if name not in allowed:
                        raise MCPCallError("The agent requested a tool outside this turn's Kongxing MCP allowlist.")
                    if (
                        name == "sketchup_submit_visual_review"
                        and workflow_mode == "image_reconstruction"
                        and tool_profile == "reconstruction_coding"
                    ):
                        critic_text, critic_usage, critic_metadata = run_dedicated_visual_critic(arguments)
                        arguments = dict(arguments)
                        arguments["critique"] = critic_text
                        arguments["_reviewer"] = {
                            **critic_metadata,
                            "mode": "host_dedicated_read_only",
                            "provider": self.provider_name,
                            "model": selected_model,
                        }
                    output = tool_context.dispatch(name, arguments)
                    if output.get("success") is False or output.get("isError") is True:
                        failed_tool_calls += 1
                except ProviderContractRejected as error:
                    record({"event": "provider_contract_rejected", "error_type": "critic_response_contract"})
                    raise interrupted(str(error)) from None
                except (ConnectorUnavailable, MCPCallError, OSError, ValueError, RuntimeError) as error:
                    failed_tool_calls += 1
                    output = {"success": False, "contentItems": [{"type": "inputText", "text": str(error)}]}
                if read_repetition.observe(name, arguments, output):
                    output = dict(output)
                    output["host_notice"] = ("The same file revision and read result were already returned twice in this turn. "
                        "Reuse the complete result if still available; read again when the file, source or user requirements change, "
                        "or when a needed portion was truncated. This notice is advisory and does not approve any plan.")
                    record({"event": "repeated_workspace_read_notice", "tool": name})
                if capture_progress.observe(name, output):
                    output = dict(output)
                    output["host_notice"] = (
                        "Several consecutive captures report the same model revision. "
                        "Consider whether the available views already answer the current question; "
                        "if so, continue the requested work or submit the appropriate visual review. "
                        "Capture additional views when they are needed, including to correct framing. "
                        "This is advisory and does not establish quality, approve a plan, or restrict tools."
                    )
                    record({"event": "capture_progress_notice", "tool": name})
                if review_capture_progress.observe(name, arguments, output):
                    output = dict(output)
                    output["host_notice"] = (
                        "A previous six-view capture used the same verified model identity, revision, "
                        "camera parameters and dimensions. Consider whether those views already support "
                        "the current review and continue the requested work if so. Capture again whenever "
                        "new evidence is needed; this advisory does not assess quality or restrict tools."
                    )
                    record({"event": "review_capture_progress_notice", "tool": name})
                try:
                    text_result, images = _tool_result_parts(output, truncate=not name.startswith("blender_"))
                    if name == "blender_render_scene" and output.get("success") is not False and output.get("isError") is not True:
                        images = [blender_render_data_url(project_dir, output)]
                except Exception as error:
                    # Preserve the native result and exchange ID even if the
                    # optional visual adapter cannot safely read the capture.
                    failed_tool_calls += 1
                    output = {"success": False, "readback_error": str(error), "native_result": output}
                    text_result, images = _tool_result_parts(output, truncate=not name.startswith("blender_"))
                succeeded = output.get("success", not output.get("isError", False))
                event = {"event": "tool_result", "tool": name, "success": succeeded, "image_count": len(images)}
                if not succeeded:
                    event["error"] = text_result.replace(api_key, "[credential hidden]")[:1500]
                record(event)
                if name == "sketchup_run_workspace_ruby":
                    modeling_failure_streak = 0 if succeeded else modeling_failure_streak + 1
                if name in {"workspace_write", "workspace_update_strategy"}:
                    path_key = "notes/construction_strategy.json" if name == "workspace_update_strategy" else arguments.get("relative_path")
                    path_key = path_key if isinstance(path_key, str) else "<invalid-path>"
                    workspace_write_failures[path_key] = 0 if succeeded else workspace_write_failures.get(path_key, 0) + 1
                messages.append({"role": "tool", "tool_call_id": call_id, "content": text_result})
                # Durably record each completed call. If a process dies mid-batch,
                # Responses detects unresolved IDs and refuses unsafe replay.
                save_history()
                if images:
                    content: list[dict[str, Any]] = [{"type": "text", "text": f"Visual readback from tool {name}."}]
                    content.extend({"type": "image_url", "image_url": {"url": image}} for image in images)
                    if name == "blender_render_scene":
                        content[0]["text"] += f" Blender scene revision {output['revision']}."
                    pending_visual_readbacks.append({"role": "user", "content": content})
            # Every tool_call_id in the assistant batch must be answered before
            # any user/image message. DeepSeek can batch calls even when the
            # request sets parallel_tool_calls=false.
            messages.extend(pending_visual_readbacks)
            # Checkpoint complete function-call exchanges, including failed attempts.
            # Repeated full-script generation must not silently spend the whole call budget.
            save_history()
            if self.execution_limits_enabled and any(count >= 3 for count in workspace_write_failures.values()):
                record({"event": "workspace_retry_budget_exhausted"})
                raise interrupted("同一方案文件连续 3 次校验失败，本轮已停止继续调用。"
                                  "现有文件与完整记录已保留；请先修复方案约定后继续。")
            if self.execution_limits_enabled and modeling_failure_streak >= 3:
                record({"event": "retry_budget_exhausted", "failed_modeling_calls": modeling_failure_streak})
                raise interrupted(
                    "建模脚本连续 3 次执行失败，本轮已停止重试以避免重复消耗。"
                    "已有模型和完整工具记录已保留；请检查错误、修订同一脚本后继续。"
                )

        final_message = {"role": "assistant", "content": last_reply}
        if message.get("responses_output") is not None:
            final_message["responses_output"] = message["responses_output"]
        if message.get("reasoning_content") is not None:
            final_message["reasoning_content"] = message["reasoning_content"]
        messages.append(final_message)
        save_history()
        record({"event": "run_audit_finished", "status": "completed"})
        return AgentTurnResult(
            thread_id=resolved_thread,
            reply=last_reply or "已完成这轮推演；模型操作记录已保存。",
            status="completed",
            tool_calls=tool_calls[-40:],
            model_name=selected_model,
            reasoning_effort=reasoning_effort or "provider-default",
            provider_name=self.provider_name,
            region=self.region,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=round((time.monotonic() - started) * 1000),
            tool_call_count=tool_call_count,
            failed_tool_calls=failed_tool_calls,
        )


def _image_count(messages: list[dict[str, Any]]) -> int:
    return sum(block.get("type") == "image_url" for message in messages
               if isinstance(message.get("content"), list) for block in message["content"])


def _current_visual_context(messages: list[dict[str, Any]], *, readback_images: int = 6) -> list[dict[str, Any]]:
    """Deduplicate source images and drop obsolete readbacks on the wire.

    Keep tool exchanges/IDs, reasoning fields, user inputs and source images.
    Blender native arrays use a labeled JSON projection; full raw history remains
    intact. Legacy non-Blender text shortening applies only beyond six results.
    The full local history remains available for audit/recovery. This is a small
    product-specific filter, not a replacement for provider compaction.
    """
    # Pictures from before the most recent successful geometry execution show
    # an older model. Keep their audit text, but never present them as current QA.
    geometry_calls: dict[str, str] = {}
    blender_revision = 0
    geometry_boundary = -1
    for index, message in enumerate(messages):
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                if call.get("function", {}).get("name") in {"sketchup_run_workspace_ruby", "sketchup_run_project_ruby", "blender_apply_objects"}:
                    geometry_calls[call.get("id", "")] = call["function"]["name"]
        elif message.get("role") == "tool" and message.get("tool_call_id") in geometry_calls:
            try:
                outcome = json.loads(message.get("content") or "{}")
            except (ValueError, TypeError):
                continue
            if geometry_calls[message["tool_call_id"]] == "blender_apply_objects":
                if committed_blender_result(outcome):
                    geometry_boundary = index
                    blender_revision = outcome['revision']
            elif isinstance(outcome, dict) and outcome.get("success") is True and outcome.get("isError") is not True:
                geometry_boundary = index
    from .blender_wire_context import project_blender_tool_text
    tool_names = {call.get("id"): call.get("function", {}).get("name", "")
                  for item in messages if item.get("role") == "assistant"
                  for call in item.get("tool_calls") or []}
    remaining = readback_images
    recent_tools = 6
    source_urls: set[str] = set()
    result = []
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        content = message.get("content")
        if message.get("role") == "tool":
            recent_tools -= 1
            tool_name = tool_names.get(message.get("tool_call_id"), "")
            if tool_name.startswith("blender_") and isinstance(content, str):
                # Only wire copies change: never truncate Blender JSON, failures,
                # or explicit selected full-geometry retrievals.
                result.append({**message, "content": project_blender_tool_text(tool_name, content)})
                continue
            if recent_tools < 0 and isinstance(content, str) and len(content) > 8000:
                # Keep exchange IDs and complete on-disk audit history. Old
                # source/readback dumps can be reread through workspace tools;
                # they must not grow every subsequent request without bound.
                result.append({**message, "content": content[:2000] +
                    "\n[Historical tool output shortened for active context. Full result remains in provider session history; "
                    "reread the current workspace file/model before relying on omitted details.]\n" + content[-2000:]})
                continue
        is_readback = (message.get("role") == "user" and isinstance(content, list)
                       and bool(content) and content[0].get("type") == "text"
                       and content[0].get("text", "").startswith(("Visual readback from SketchUp tool ", "Visual readback from tool ")))
        if not is_readback:
            if message.get("role") == "user" and isinstance(content, list):
                kept_source = []
                duplicates = 0
                message_urls: set[str] = set()
                for block in content:
                    url = block.get("image_url", {}).get("url") if block.get("type") == "image_url" else None
                    if isinstance(url, str):
                        if url in source_urls:
                            duplicates += 1
                            continue
                        message_urls.add(url)
                    kept_source.append(block)
                source_urls.update(message_urls)
                if duplicates:
                    kept_source.append({"type": "text", "text": "Repeated source image omitted from active context; identical pixels are included in a newer reference message. Original message and full source remain in project history."})
                    result.append({**message, "content": kept_source})
                    continue
            result.append(message)
            continue
        stale_blender = ("blender_render_scene." in content[0].get("text", "")
                         and blender_revision > 0
                         and f"Blender scene revision {blender_revision}." not in content[0]["text"])
        kept = []
        omitted = 0
        for block in reversed(content):
            if block.get("type") == "image_url":
                if remaining <= 0 or index < geometry_boundary or stale_blender:
                    omitted += 1
                    continue
                remaining -= 1
            kept.append(block)
        kept.reverse()
        if omitted:
            kept.append({"type": "text", "text": "Earlier generated screenshot omitted from active context; it is historical evidence, not the current model. Use current screenshots or capture the required view again."})
        result.append({**message, "content": kept})
    return list(reversed(result))


def _to_litellm_tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
        },
    }


def _response_message(response: Any) -> dict[str, Any]:
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError, TypeError) as error:
        raise NativeAgentUnavailable("LiteLLM returned no chat-completion message.") from error
    if message is None:
        raise NativeAgentUnavailable("LiteLLM returned no chat-completion message.")
    if isinstance(message, dict):
        return message
    if hasattr(message, "model_dump"):
        return message.model_dump(exclude_none=True)
    return {
        "content": getattr(message, "content", None),
        "tool_calls": getattr(message, "tool_calls", None),
    }


def _message_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text", "")) for item in content if isinstance(item, dict) and item.get("type") == "text"
        ).strip()
    return ""


def _tool_call_parts(call: Any) -> tuple[str, str, dict[str, Any]]:
    if isinstance(call, dict):
        call_id = call.get("id")
        function = call.get("function") or {}
    else:
        call_id = getattr(call, "id", None)
        function = getattr(call, "function", None)
        if function is None:
            function = {}
        elif not isinstance(function, dict) and hasattr(function, "model_dump"):
            function = function.model_dump()
    if not isinstance(call_id, str) or not call_id.strip():
        raise NativeAgentUnavailable("Provider omitted a valid tool call ID; execution blocked.")
    if not isinstance(function, dict):
        raise NativeAgentUnavailable("Provider returned a malformed tool function; execution blocked.")
    name = function.get("name")
    if not isinstance(name, str) or not name.strip():
        raise NativeAgentUnavailable("Provider omitted a valid tool name; execution blocked.")
    raw_arguments = function.get("arguments")
    if isinstance(raw_arguments, dict):
        arguments = raw_arguments
    else:
        try:
            arguments = json.loads(str(raw_arguments))
        except json.JSONDecodeError as error:
            raise NativeAgentUnavailable(f"LiteLLM returned invalid arguments for tool {name or '[unnamed]'}.") from error
    if not isinstance(arguments, dict):
        raise NativeAgentUnavailable(f"LiteLLM returned non-object arguments for tool {name or '[unnamed]'}.")
    return call_id, name, arguments


def _completed_tool_history(messages: list[dict[str, Any]]) -> set[str]:
    """Validate the durable journal, not a lossy provider-context checkpoint."""
    seen: set[str] = set()
    pending: set[str] = set()
    for message in messages:
        role = message.get("role")
        if role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or call_id not in pending:
                raise NativeAgentUnavailable("Provider history contains an orphan tool result; inspect the journal before recovery.")
            pending.remove(call_id)
            continue
        if pending:
            raise NativeAgentUnavailable("上一轮有工具结果未确认；请先核对当前模型与执行回执，本轮不会自动重发工具。")
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                call_id, _, _ = _tool_call_parts(call)
                if call_id in seen:
                    raise NativeAgentUnavailable("Provider history contains repeated tool IDs; automatic replay blocked.")
                seen.add(call_id)
                pending.add(call_id)
    if pending:
        raise NativeAgentUnavailable("上一轮有工具结果未确认；请先核对当前模型与执行回执，本轮不会自动重发工具。")
    return seen


def _validate_provider_response(response: Any, selected_model: str,
                                usage: tuple[int | None, int | None]) -> None:
    """Require attributable, metered output before Builder tools or Critic QA.

    The returned ID is a provider claim, not proof of the served model weights.
    Only transport namespace prefixes are normalized; snapshots/aliases do not
    silently inherit another model's native acceptance.
    """
    actual = getattr(response, "model", None)
    if isinstance(response, dict):
        actual = response.get("model")
    prefixes = ("deepseek/", "dashscope/", "zai/", "openai/", "openrouter/")
    def wire_name(value: str) -> str:
        for prefix in prefixes:
            if value.startswith(prefix):
                return value[len(prefix):]
        return value
    if not isinstance(actual, str) or wire_name(actual) != wire_name(selected_model):
        raise ProviderContractRejected("供应商返回的模型标识缺失或与所选模型不符；已停止，不会自动切换模型或执行工具。")
    if any(type(value) is not int or value < 0 for value in usage):
        raise ProviderContractRejected("供应商未返回有效用量；已停止后续调用和工具，请核对供应商账单。")
    try:
        _response_message(response)
        choice = response.choices[0]
    except (AttributeError, IndexError, TypeError, NativeAgentUnavailable) as error:
        raise ProviderContractRejected("供应商返回的消息不完整；本次输出不会执行工具。") from error
    finish = choice.get("finish_reason") if isinstance(choice, dict) else getattr(choice, "finish_reason", None)
    # A missing terminal reason cannot establish that the provider returned a
    # complete response. In particular, do not dispatch a partial tool call.
    if not isinstance(finish, str) or finish not in {"stop", "tool_calls"}:
        raise ProviderContractRejected("供应商输出被截断、过滤或未完成；本次输出不会执行工具。")


def _tool_result_parts(output: dict[str, Any], *, truncate: bool = True) -> tuple[str, list[str]]:
    clean = dict(output)
    images: list[str] = []
    content_items = clean.pop("contentItems", [])
    if isinstance(content_items, list):
        for item in content_items:
            if not isinstance(item, dict):
                continue
            image_url = item.get("imageUrl") or item.get("url")
            if item.get("type") in {"inputImage", "image"} and isinstance(image_url, str):
                images.append(image_url)
            elif item.get("type") in {"inputText", "text"}:
                clean.setdefault("text", "")
                clean["text"] += ("\n" if clean["text"] else "") + str(item.get("text", ""))
    text = json.dumps(clean, ensure_ascii=False, default=str)
    if not truncate or len(text) <= 60000:
        return text, images
    # Never cut encoded JSON in the middle. A truncated single-file read keeps
    # its SHA and an explicit continuation offset; other large receipts become
    # an honest preview rather than a malformed success message.
    if isinstance(clean.get("content"), str) and isinstance(clean.get("relative_path"), str) and isinstance(clean.get("file_sha256"), str):
        original = clean["content"]
        start = clean.get("offset", 0)
        if type(start) is not int or start < 0:
            start = 0
        low, high = 0, len(original)
        while low < high:
            middle = (low + high + 1) // 2
            candidate = dict(clean, content=original[:middle], offset=start, complete=False,
                             next_offset=start + middle, transport_truncated=True)
            if len(json.dumps(candidate, ensure_ascii=False, default=str)) <= 60000:
                low = middle
            else:
                high = middle - 1
        clean.update(content=original[:low], offset=start, complete=False,
                     next_offset=start + low, transport_truncated=True)
        text = json.dumps(clean, ensure_ascii=False, default=str)
        if low and len(text) <= 60000:
            return text, images
    preview = {"success": clean.get("success"), "transport_truncated": True,
               "notice": "The full tool result exceeded the context limit; inspect the durable record or request a bounded read before relying on omitted details.",
               "preview": text[:10000]}
    return json.dumps(preview, ensure_ascii=False, default=str), images


def _usage_from_response(response: Any) -> tuple[int | None, int | None]:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if usage is None:
        return None, None
    if not isinstance(usage, dict) and hasattr(usage, "model_dump"):
        usage = usage.model_dump()
    if not isinstance(usage, dict):
        return None, None
    input_count = usage.get("prompt_tokens", usage.get("input_tokens"))
    output_count = usage.get("completion_tokens", usage.get("output_tokens"))
    return (
        input_count if type(input_count) is int and input_count >= 0 else None,
        output_count if type(output_count) is int and output_count >= 0 else None,
    )
