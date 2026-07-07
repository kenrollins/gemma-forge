"""VllmLlm — ADK BaseLlm adapter for local vLLM OpenAI-compatible endpoints.

This adapter lets ADK agents talk to our vLLM instances without
LiteLLM. It converts between ADK's Gemini-format Content/Part types
and the OpenAI Chat Completions API that vLLM serves.

Usage in an ADK Agent:
    from gemma_forge.models.vllm_llm import VllmLlm

    llm = VllmLlm(
        model="gemma-4-31B-IT-NVFP4",
        base_url="http://localhost:8050/v1",
        served_model_name="/weights/Gemma-4-31B-IT-NVFP4",
    )
    agent = Agent(name="architect", model=llm, ...)

The adapter handles:
  - Content → OpenAI messages conversion (user/model → user/assistant)
  - Tool schema → OpenAI function definitions
  - Tool calls in responses → FunctionCall Parts
  - Tool results → function role messages
"""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import re
from collections.abc import AsyncGenerator
from types import UnionType
from typing import Any, Union, get_args, get_origin

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from openai import AsyncOpenAI


@contextlib.contextmanager
def _nullcontext():
    """Null context manager for when OTel isn't available."""
    yield None


logger = logging.getLogger(__name__)


# -- Tool schema generation ---------------------------------------------------
#
# ADK wraps skill functions (e.g. apply_fix, propose_exploit) as FunctionTools
# and hands them to us via LlmRequest.tools_dict. We turn each into an OpenAI
# function definition. ADK's own FunctionTool._get_declaration() and pydantic's
# TypeAdapter both exist here, but both DROP the per-parameter Args: docstring
# text the model relies on (and ADK raises on `X | None` signatures, pydantic
# adds `title`/`anyOf` that would change our existing schemas). So we parse the
# signature + docstring ourselves — robustly.

# Scalar Python types -> JSON-schema "type" strings.
_SCALAR_TYPE_MAP: dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}

# Recognized Google-style docstring "Args" block headers.
_DOCSTRING_ARG_HEADERS = ("args:", "arguments:", "parameters:")

# A single "name: description" (or "name (type): description") Args entry.
_ARG_ENTRY_RE = re.compile(
    r"^(?P<name>[A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:\s*(?P<desc>.*)$"
)


def _annotation_to_schema(annotation: Any) -> dict[str, Any]:
    """Map a Python type annotation to a JSON-schema fragment.

    Handles scalars via ``_SCALAR_TYPE_MAP``, ``list[...]`` / ``List[...]``
    (and other sequences) as ``{"type": "array", "items": ...}``, and
    unwraps ``Optional[X]`` / ``X | None`` to ``X``. Anything unrecognized
    falls back to ``"string"`` — the safe default the model can coerce.
    """
    if annotation is inspect.Parameter.empty or annotation is None:
        return {"type": "string"}

    origin = get_origin(annotation)

    # Optional[X] / Union[...] / X | None -> unwrap, dropping NoneType.
    if origin is Union or origin is UnionType:
        non_none = [a for a in get_args(annotation) if a is not type(None)]
        if non_none:
            # For a genuine multi-type union we describe the first member and
            # stay permissive rather than emitting an unsupported shape.
            return _annotation_to_schema(non_none[0])
        return {"type": "string"}

    # Sequence generics -> array, with item type when it is known.
    if origin in (list, tuple, set, frozenset):
        schema: dict[str, Any] = {"type": "array"}
        item = next((a for a in get_args(annotation) if a is not Ellipsis), None)
        if item is not None:
            schema["items"] = _annotation_to_schema(item)
        return schema

    # Mapping generics -> object.
    if origin is dict:
        return {"type": "object"}

    # Bare `list`/`dict` (unsubscripted) and scalar types.
    return {"type": _SCALAR_TYPE_MAP.get(annotation, "string")}


def _parse_arg_descriptions(doc: str) -> dict[str, str]:
    """Extract per-parameter descriptions from a Google-style docstring.

    ONLY the ``Args:`` / ``Arguments:`` / ``Parameters:`` block is scanned,
    so prose elsewhere in the docstring (e.g. a stray ``note: ...`` line)
    can never leak into a parameter description. Continuation lines indented
    under an entry are joined into that entry's description.
    """
    if not doc:
        return {}

    lines = doc.splitlines()

    # Locate the Args block header (and remember its indentation).
    start: int | None = None
    header_indent = 0
    for i, line in enumerate(lines):
        if line.strip().lower() in _DOCSTRING_ARG_HEADERS:
            start = i + 1
            header_indent = len(line) - len(line.lstrip())
            break
    if start is None:
        return {}

    # The block runs until the next section header — i.e. a non-blank line
    # that dedents back to (or past) the "Args:" header's own indentation.
    # Comparing against the header indent works whether or not the docstring
    # has been dedented by inspect.getdoc().
    block: list[str] = []
    for line in lines[start:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= header_indent:
            break
        block.append(line)
    while block and not block[-1].strip():
        block.pop()
    if not any(line.strip() for line in block):
        return {}

    entry_indent = min(
        len(line) - len(line.lstrip()) for line in block if line.strip()
    )

    descriptions: dict[str, str] = {}
    current: str | None = None
    for line in block:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        match = _ARG_ENTRY_RE.match(stripped) if indent <= entry_indent else None
        if match:
            current = match.group("name")
            descriptions[current] = match.group("desc").strip()
        elif current is not None:
            # Continuation line of the current entry's description.
            descriptions[current] = f"{descriptions[current]} {stripped}".strip()

    return {name: desc for name, desc in descriptions.items() if desc}


# vLLM MTP per-call instrumentation. The metrics endpoint exposes cumulative
# spec_decode_* counters across the whole server; subtracting a before/after
# snapshot around a single chat.completions.create() yields per-call drafts,
# drafted, and accepted token counts. Caveat: if another client is hitting
# the same vLLM endpoint concurrently, the delta lumps their work in too —
# for Ralph (effectively single-stream against a dedicated endpoint) this
# approximation is tight. Returns None on any failure so observability
# never crashes the harness.
_MTP_COUNTERS = {
    "vllm:spec_decode_num_drafts_total": "drafts",
    "vllm:spec_decode_num_draft_tokens_total": "drafted",
    "vllm:spec_decode_num_accepted_tokens_total": "accepted",
}


async def _snapshot_mtp_counters(metrics_url: str) -> dict[str, float] | None:
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(metrics_url)
        if resp.status_code != 200:
            return None
        out: dict[str, float] = {}
        for line in resp.text.splitlines():
            if not line or line.startswith("#"):
                continue
            # Each metric has a "_total" series and a "_created" gauge; we
            # only want the "_total" series.
            if "_created" in line:
                continue
            for prefix, key in _MTP_COUNTERS.items():
                if line.startswith(prefix):
                    parts = line.rsplit(maxsplit=1)
                    if len(parts) == 2:
                        with contextlib.suppress(ValueError):
                            out[key] = float(parts[1])
                    break
        if set(_MTP_COUNTERS.values()) <= out.keys():
            return out
        return None
    except Exception:
        return None


def _mtp_delta(
    before: dict[str, float] | None,
    after: dict[str, float] | None,
) -> dict[str, Any] | None:
    if not before or not after:
        return None
    drafts = max(0.0, after["drafts"] - before["drafts"])
    drafted = max(0.0, after["drafted"] - before["drafted"])
    accepted = max(0.0, after["accepted"] - before["accepted"])
    if drafts == 0 and drafted == 0 and accepted == 0:
        # No speculation ran this call (e.g. tool-only short response).
        return {
            "drafts": 0,
            "drafted": 0,
            "accepted": 0,
            "acceptance": None,
            "tokens_per_step": None,
        }
    return {
        "drafts": int(drafts),
        "drafted": int(drafted),
        "accepted": int(accepted),
        "acceptance": (accepted / drafted) if drafted > 0 else None,
        "tokens_per_step": (1.0 + accepted / drafts) if drafts > 0 else None,
    }


class VllmLlm(BaseLlm):
    """ADK LLM adapter for a vLLM OpenAI-compatible endpoint."""

    base_url: str = "http://localhost:8050/v1"
    served_model_name: str = ""
    temperature: float = 0.3
    max_tokens: int = 2048

    def _get_client(self) -> AsyncOpenAI:
        return AsyncOpenAI(base_url=self.base_url, api_key="not-needed")

    # -- Conversion helpers ---------------------------------------------------

    @staticmethod
    def _contents_to_messages(
        contents: list[types.Content],
        system_instruction: str | None = None,
    ) -> list[dict[str, Any]]:
        """Convert ADK Content list to OpenAI messages."""
        messages: list[dict[str, Any]] = []

        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})

        for content in contents:
            role = "assistant" if content.role == "model" else (content.role or "user")

            if not content.parts:
                continue

            for part in content.parts:
                # Text content
                if part.text is not None:
                    messages.append({"role": role, "content": part.text})

                # Tool call from the model
                elif part.function_call is not None:
                    fc = part.function_call
                    messages.append(
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": fc.id or f"call_{fc.name}",
                                    "type": "function",
                                    "function": {
                                        "name": fc.name,
                                        "arguments": json.dumps(fc.args or {}),
                                    },
                                }
                            ],
                        }
                    )

                # Tool response
                elif part.function_response is not None:
                    fr = part.function_response
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": fr.id or f"call_{fr.name}",
                            "content": json.dumps(fr.response)
                            if isinstance(fr.response, dict)
                            else str(fr.response),
                        }
                    )

        return messages

    @staticmethod
    def _tools_to_functions(
        tools_dict: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        """Convert ADK tool schemas to OpenAI function definitions.

        Extracts parameter schemas from the tool's underlying function
        signature and type annotations, since ADK's FunctionTool API
        varies across versions.
        """
        if not tools_dict:
            return None

        functions = []
        for name, tool in tools_dict.items():
            try:
                # Get the description from the tool
                desc = getattr(tool, "description", "") or ""

                # Get the underlying function for signature inspection
                func = getattr(tool, "func", None)
                if func is None:
                    func = getattr(tool, "_func", None)

                properties: dict[str, Any] = {}
                required: list[str] = []

                if func:
                    sig = inspect.signature(func)
                    # Per-param descriptions come ONLY from the Args: block, so
                    # unrelated prose colons elsewhere can't leak in.
                    param_docs = _parse_arg_descriptions(inspect.getdoc(func) or "")

                    for pname, param in sig.parameters.items():
                        if pname in ("self", "cls", "return"):
                            continue
                        prop = _annotation_to_schema(param.annotation)
                        prop["description"] = param_docs.get(pname, "")
                        properties[pname] = prop
                        if param.default is inspect.Parameter.empty:
                            required.append(pname)

                schema = {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                }

                functions.append(
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": desc,
                            "parameters": schema,
                        },
                    }
                )
            except Exception as e:
                logger.warning("Failed to convert tool %s: %s", name, e)

        return functions if functions else None

    @staticmethod
    def _response_to_content(
        choice: Any,
    ) -> types.Content:
        """Convert an OpenAI chat completion choice to ADK Content."""
        msg = choice.message
        parts: list[types.Part] = []

        # Text content
        if msg.content:
            parts.append(types.Part(text=msg.content))

        # Tool calls
        if msg.tool_calls:
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except (json.JSONDecodeError, TypeError):
                    args = {"raw": tc.function.arguments}

                parts.append(
                    types.Part(
                        function_call=types.FunctionCall(
                            id=tc.id,
                            name=tc.function.name,
                            args=args,
                        )
                    )
                )

        return types.Content(role="model", parts=parts)

    # -- BaseLlm interface ----------------------------------------------------

    @classmethod
    def supported_models(cls) -> list[str]:
        # We don't register in the global registry — we instantiate directly.
        return []

    async def generate_content_async(
        self,
        llm_request: LlmRequest,
        stream: bool = False,
    ) -> AsyncGenerator[LlmResponse, None]:
        """Send a request to the vLLM endpoint and yield the response."""
        # Extract system instruction from config
        system_instruction = None
        if llm_request.config and llm_request.config.system_instruction:
            si = llm_request.config.system_instruction
            if isinstance(si, str):
                system_instruction = si
            elif hasattr(si, "parts") and si.parts:
                system_instruction = " ".join(p.text for p in si.parts if p.text)

        messages = self._contents_to_messages(llm_request.contents, system_instruction)
        tools = self._tools_to_functions(llm_request.tools_dict)

        # Build the request
        model_name = self.served_model_name or self.model
        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }

        if llm_request.config:
            if llm_request.config.temperature is not None:
                kwargs["temperature"] = llm_request.config.temperature
            if llm_request.config.max_output_tokens is not None:
                kwargs["max_tokens"] = llm_request.config.max_output_tokens

        if tools:
            kwargs["tools"] = tools

        client = self._get_client()

        # OTel tracing — emit a span for each LLM call with GenAI conventions
        try:
            from gemma_forge.observability.otel import get_tracer, record_token_usage

            tracer = get_tracer("gemma_forge.models")
        except Exception:
            tracer = None

        span_ctx = (
            tracer.start_as_current_span(
                f"llm.{self.model}",
                attributes={
                    "gen_ai.system": "vllm",
                    "gen_ai.request.model": model_name,
                    "gen_ai.request.max_tokens": kwargs.get("max_tokens", 0),
                    "gen_ai.request.temperature": kwargs.get("temperature", 0),
                },
            )
            if tracer
            else _nullcontext()
        )

        metrics_url = self.base_url.rstrip("/")
        if metrics_url.endswith("/v1"):
            metrics_url = metrics_url[: -len("/v1")]
        metrics_url = metrics_url + "/metrics"

        with span_ctx as span:
            try:
                mtp_before = await _snapshot_mtp_counters(metrics_url)
                # Non-streaming: response.usage is populated unconditionally.
                # If this is ever flipped to streaming, also set
                # stream_options={"include_usage": True} or token counters
                # silently zero out under MTP. See docs/journal/gotchas/mtp-streaming-usage.md.
                response = await client.chat.completions.create(**kwargs)
                mtp_after = await _snapshot_mtp_counters(metrics_url)
                mtp = _mtp_delta(mtp_before, mtp_after)

                choice = response.choices[0]
                content = self._response_to_content(choice)

                prompt_tokens = response.usage.prompt_tokens if response.usage else 0
                completion_tokens = response.usage.completion_tokens if response.usage else 0

                if span:
                    record_token_usage(span, prompt_tokens, completion_tokens)
                    span.set_attribute(
                        "gen_ai.response.finish_reasons", [choice.finish_reason or ""]
                    )
                    if choice.message.tool_calls:
                        span.set_attribute(
                            "gen_ai.response.tool_calls", len(choice.message.tool_calls)
                        )
                    if mtp:
                        span.set_attribute("gen_ai.vllm.mtp.drafts", mtp["drafts"])
                        span.set_attribute("gen_ai.vllm.mtp.drafted", mtp["drafted"])
                        span.set_attribute("gen_ai.vllm.mtp.accepted", mtp["accepted"])
                        if mtp["acceptance"] is not None:
                            span.set_attribute("gen_ai.vllm.mtp.acceptance", mtp["acceptance"])
                        if mtp["tokens_per_step"] is not None:
                            span.set_attribute(
                                "gen_ai.vllm.mtp.tokens_per_step", mtp["tokens_per_step"]
                            )

                yield LlmResponse(
                    content=content,
                    turn_complete=choice.finish_reason in ("stop", "length"),
                    custom_metadata={
                        "usage": {
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                        },
                        "finish_reason": choice.finish_reason,
                        "mtp": mtp,
                    },
                )
            except Exception as e:
                logger.error("vLLM request failed: %s", e)
                if span:
                    span.set_attribute("error", True)
                    span.set_attribute("error.message", str(e))
                yield LlmResponse(
                    error_code="VLLM_ERROR",
                    error_message=str(e),
                )
