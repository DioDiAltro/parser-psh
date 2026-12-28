"""Optional hybrid LLM layer (BYOK / Ollama) and --emit-tasks queue exporter."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from ppsh.db import Fidelity
from ppsh.emitters.antigravity import ConversionRecord, ConversionResult
from ppsh.ir import PluginIR


class EmitTask(BaseModel):
    id: str
    type: str
    path: str
    source_model: str
    target_model: str
    reason: str
    instructions: str
    status: str = "pending"


class TaskQueue(BaseModel):
    version: str = "0.2"
    plugin: str
    source_model: str
    target_model: str
    tasks: list[EmitTask] = Field(default_factory=list)


class LLMClient(Protocol):
    def complete(self, system_prompt: str, user_prompt: str) -> str: ...


class LLMConfig(BaseModel):
    provider: str = "ollama"  # "ollama" | "openai" | "anthropic"
    model: str = "llama3.2"
    base_url: str | None = None
    api_key: str | None = None

    @classmethod
    def from_env(cls) -> LLMConfig:
        provider = os.environ.get("PPSH_LLM_PROVIDER", "").strip().lower()
        if not provider:
            if os.environ.get("OPENAI_API_KEY"):
                provider = "openai"
            elif os.environ.get("ANTHROPIC_API_KEY"):
                provider = "anthropic"
            else:
                provider = "ollama"

        default_model = {
            "openai": "gpt-4o-mini",
            "anthropic": "claude-3-5-haiku-latest",
            "ollama": "llama3.2",
        }.get(provider, "llama3.2")

        api_key = (
            os.environ.get("PPSH_LLM_API_KEY")
            or (os.environ.get("OPENAI_API_KEY") if provider == "openai" else None)
            or (os.environ.get("ANTHROPIC_API_KEY") if provider == "anthropic" else None)
        )
        return cls(
            provider=provider,
            model=os.environ.get("PPSH_LLM_MODEL", default_model),
            base_url=os.environ.get("PPSH_LLM_BASE_URL"),
            api_key=api_key,
        )


class HttpLLMClient:
    """Zero-dependency HTTP client for OpenAI-compatible, Anthropic, or Ollama APIs."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        provider = self.config.provider
        if provider == "ollama":
            url = (self.config.base_url or "http://localhost:11434").rstrip("/") + "/api/chat"
            payload = {
                "model": self.config.model,
                "stream": False,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            headers = {"Content-Type": "application/json"}
            data = _post_json(url, payload, headers)
            return str(data.get("message", {}).get("content", "")).strip()

        if provider == "openai":
            if not self.config.api_key:
                raise RuntimeError("OPENAI_API_KEY or PPSH_LLM_API_KEY is required for provider=openai")
            url = (self.config.base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
            payload = {
                "model": self.config.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            }
            data = _post_json(url, payload, headers)
            choices = data.get("choices", [])
            return str(choices[0]["message"]["content"]).strip() if choices else ""

        if provider == "anthropic":
            if not self.config.api_key:
                raise RuntimeError("ANTHROPIC_API_KEY or PPSH_LLM_API_KEY is required for provider=anthropic")
            url = (self.config.base_url or "https://api.anthropic.com/v1").rstrip("/") + "/messages"
            payload = {
                "model": self.config.model,
                "max_tokens": 2048,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            headers = {
                "Content-Type": "application/json",
                "x-api-key": self.config.api_key,
                "anthropic-version": "2023-06-01",
            }
            data = _post_json(url, payload, headers)
            blocks = data.get("content", [])
            return "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text").strip()

        raise ValueError(f"Unsupported LLM provider: {provider}")


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM HTTP {exc.code} from {url}: {detail}") from exc


def _instruction_for_task(task_type: str, target_model: str) -> str:
    if task_type in {"skill_prose", "agent_prose"}:
        return (
            f"Adapt the markdown instructions in this file for '{target_model}'. "
            "Preserve YAML frontmatter, replace any remaining source-specific tool or shell idioms "
            "(such as `cd <dir> && ...` when Cwd is separate), and do not invent unsupported runtime features."
        )
    if task_type == "missing_event_workaround":
        return (
            f"Design an explicit workaround for '{target_model}' explaining that the source event does not exist "
            "in the target runtime and how to achieve the check via skill checklists or main-loop Stop."
        )
    return (
        f"Adapt this hook configuration for '{target_model}' according to the stated compatibility note."
    )


def build_task_queue(ir: PluginIR, conversion: ConversionResult) -> TaskQueue:
    tasks: list[EmitTask] = []
    for idx, item in enumerate(conversion.needs_llm_tasks, start=1):
        t_type = item.get("type", "unknown")
        tasks.append(
            EmitTask(
                id=f"task-{idx:03d}",
                type=t_type,
                path=item.get("path", ""),
                source_model=ir.source_model,
                target_model=conversion.target_model,
                reason=item.get("reason", ""),
                instructions=_instruction_for_task(t_type, conversion.target_model),
            )
        )
    return TaskQueue(
        plugin=ir.manifest.name,
        source_model=ir.source_model,
        target_model=conversion.target_model,
        tasks=tasks,
    )


def write_task_queue(queue: TaskQueue, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(queue.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return dest


def apply_llm_adaptations(
    ir: PluginIR,
    conversion: ConversionResult,
    output_dir: Path,
    client: LLMClient,
    *,
    fill_missing: bool = False,
) -> list[ConversionRecord]:
    """Run LLM adaptations for queued tasks and mark outputs with [AI-DRAFT]."""
    extra_records: list[ConversionRecord] = []
    system_prompt = (
        "You are a coding-agent configuration transpiler. "
        "Adapt instructions accurately for the target harness. "
        "Never pretend an unsupported runtime event exists; if missing, state the workaround explicitly."
    )

    for task in conversion.needs_llm_tasks:
        t_type = task.get("type", "")
        rel_path = task.get("path", "")
        reason = task.get("reason", "")

        if t_type in {"skill_prose", "agent_prose"}:
            target_file = output_dir / rel_path
            if not target_file.is_file():
                continue
            original = target_file.read_text(encoding="utf-8")
            user_prompt = (
                f"Target harness: {conversion.target_model}\n"
                f"Compatibility note: {reason}\n\n"
                f"Rewrite the file below keeping YAML frontmatter intact:\n\n{original}"
            )
            adapted = client.complete(system_prompt, user_prompt)
            if adapted:
                marked = f"<!-- [AI-DRAFT] adapted by ppsh --llm -->\n{adapted.rstrip()}\n"
                target_file.write_text(marked, encoding="utf-8")
                extra_records.append(
                    ConversionRecord(
                        category="ai-draft",
                        source=rel_path,
                        target=rel_path,
                        fidelity=Fidelity.PARTIAL,
                        reason=f"[AI-DRAFT] Adapted prose via LLM ({reason})",
                        needs_llm=False,
                    )
                )

        elif fill_missing and t_type == "missing_event_workaround":
            safe_name = rel_path.replace(":", "-").replace("/", "-")
            draft_rel = f"workarounds/{safe_name}.md"
            draft_path = output_dir / draft_rel
            draft_path.parent.mkdir(parents=True, exist_ok=True)
            user_prompt = (
                f"Source plugin: {ir.manifest.name} ({ir.source_model})\n"
                f"Target harness: {conversion.target_model}\n"
                f"Missing feature: {rel_path}\n"
                f"Reason: {reason}\n\n"
                "Write a concise, honest markdown workaround (do NOT pretend the event exists)."
            )
            draft_body = client.complete(system_prompt, user_prompt)
            if draft_body:
                content = f"<!-- [AI-DRAFT] workaround generated by ppsh --fill-missing -->\n{draft_body.rstrip()}\n"
                draft_path.write_text(content, encoding="utf-8")
                conversion.emitted_files.append(draft_rel)
                extra_records.append(
                    ConversionRecord(
                        category="ai-draft",
                        source=rel_path,
                        target=draft_rel,
                        fidelity=Fidelity.PARTIAL,
                        reason=f"[AI-DRAFT] Explicit workaround generated for missing feature",
                        needs_llm=False,
                    )
                )

    conversion.records.extend(extra_records)
    return extra_records
