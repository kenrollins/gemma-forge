"""Unit tests for VllmLlm tool-schema generation (F-17 / H-11).

Pure tests — no vLLM, no DB. They exercise ``_tools_to_functions`` and its
helpers to guarantee that:

  * non-``str`` annotations produce correct JSON-schema types
    (``list[str]`` -> array of string, ``Optional[int]`` -> integer),
  * per-parameter descriptions are taken ONLY from the docstring ``Args:``
    block, so unrelated prose colons cannot leak into a param description,
  * plain ``str`` parameters are unchanged (``type: string``).
"""

# NOTE: no `from __future__ import annotations` here — the schema generator
# inspects real annotation objects (as the skill runtime modules do), not the
# lazy string annotations that PEP 563 would produce.

from types import SimpleNamespace
from typing import Optional

from gemma_forge.models.vllm_llm import (
    VllmLlm,
    _annotation_to_schema,
    _parse_arg_descriptions,
)


def sample_tool(
    query: str,
    tags: list[str],
    limit: Optional[int] = None,  # noqa: UP045 — assert the typing.Optional spelling unwraps
) -> str:
    """Search a corpus and return a summary.

    Some prose here. ratio: this colon-bearing note is OUTSIDE the Args
    block and must NOT become a parameter description.

    Args:
        query: The search query string.
        tags: The tags to filter by.
        limit: Maximum number of results.

    Returns:
        A one-line summary. weight: not a param either.
    """
    return ""


def _schema_for(func) -> dict:
    tool = SimpleNamespace(func=func, description=(func.__doc__ or "").strip())
    functions = VllmLlm._tools_to_functions({func.__name__: tool})
    assert functions is not None
    return functions[0]["function"]["parameters"]


def test_list_param_is_array_of_string() -> None:
    props = _schema_for(sample_tool)["properties"]
    assert props["tags"]["type"] == "array"
    assert props["tags"]["items"] == {"type": "string"}


def test_optional_int_unwraps_to_integer() -> None:
    props = _schema_for(sample_tool)["properties"]
    assert props["limit"]["type"] == "integer"


def test_str_param_unchanged() -> None:
    props = _schema_for(sample_tool)["properties"]
    assert props["query"]["type"] == "string"
    assert props["query"]["description"] == "The search query string."


def test_required_reflects_defaults() -> None:
    params = _schema_for(sample_tool)
    assert set(params["required"]) == {"query", "tags"}
    assert "limit" not in params["required"]


def test_stray_colon_prose_does_not_leak() -> None:
    props = _schema_for(sample_tool)["properties"]
    all_descriptions = {p["description"] for p in props.values()}
    # The stray "ratio:"/"weight:" prose lives outside Args and must not
    # appear as any parameter's description.
    assert "ratio" not in props
    assert "weight" not in props
    for desc in all_descriptions:
        assert "colon-bearing note" not in desc
        assert "not a param either" not in desc


def test_args_block_descriptions_captured() -> None:
    docs = _parse_arg_descriptions(sample_tool.__doc__ or "")
    assert docs == {
        "query": "The search query string.",
        "tags": "The tags to filter by.",
        "limit": "Maximum number of results.",
    }


def test_pep604_union_unwraps() -> None:
    assert _annotation_to_schema(str | None) == {"type": "string"}
    assert _annotation_to_schema(int | None) == {"type": "integer"}


def test_multiline_arg_description_is_joined() -> None:
    doc = (
        "Do a thing.\n\n"
        "Args:\n"
        "    target_name: The container name (read from context,\n"
        '        e.g. "target-mongo"). Required.\n'
        "    count: How many.\n\n"
        "Returns: nothing.\n"
    )
    docs = _parse_arg_descriptions(doc)
    assert docs["count"] == "How many."
    assert docs["target_name"] == (
        'The container name (read from context, e.g. "target-mongo"). Required.'
    )
