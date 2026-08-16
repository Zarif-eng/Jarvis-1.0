"""Tool definitions and dispatch.

Schemas are written in a neutral shape (name / description / input_schema);
each provider converts them to its own wire format. Descriptions say *when*
to call a tool, not just what it does — that is what a smaller local model
routes on.
"""

import json
from dataclasses import dataclass
from typing import Any, Dict, List


@dataclass
class ToolResult:
    content: str
    is_error: bool = False


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "remember",
        "description": (
            "Store a durable fact about the user or someone they know. Call this "
            "whenever the user states something worth keeping across conversations "
            "— relationships ('my sister is Aisha'), contact details, preferences, "
            "device names, recurring places. Do not call it for one-off context "
            "that only matters in this conversation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "What kind of fact this is, lowercase: 'sister', 'employer', 'coffee order'.",
                },
                "value": {
                    "type": "string",
                    "description": "The fact itself: 'Aisha', 'McMaster University'.",
                },
                "subject": {
                    "type": "string",
                    "description": "Who the fact is about. Defaults to 'user'.",
                },
                "attrs": {
                    "type": "object",
                    "description": "Optional extra detail, e.g. {\"phone\": \"+14165550142\"}.",
                },
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "recall",
        "description": (
            "Look up stored facts by keyword. Call this before answering any question "
            "that depends on who or what the user is referring to — 'my sister', "
            "'my usual', 'the good laptop' — rather than guessing or saying you "
            "don't know."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keyword to search for across fact keys, values, and details.",
                }
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_facts",
        "description": (
            "List every fact currently stored. Call this when the user asks what you "
            "know or remember about them, or wants to review what you've recorded."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "forget",
        "description": (
            "Delete a stored fact by its id. Call this when the user says something "
            "you recorded is wrong or should be removed. Use recall or list_facts "
            "first to find the id."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "fact_id": {"type": "integer", "description": "The id of the fact to remove."}
            },
            "required": ["fact_id"],
        },
    },
    {
        "name": "search_history",
        "description": (
            "Search past conversations for something that was said before. Call this "
            "when the user refers to an earlier discussion that isn't in the current "
            "conversation ('what did I say about the engine project?')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keyword to search past messages for."}
            },
            "required": ["query"],
        },
    },
]

TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


def _fmt_facts(facts):
    if not facts:
        return "No matching facts stored."
    return "\n".join("[{}] {}".format(f.id, f.render()) for f in facts)


def dispatch(memory, name, arguments):
    """Execute one tool call against the memory store."""
    args = arguments if isinstance(arguments, dict) else {}

    try:
        if name == "remember":
            fact = memory.remember(
                key=args["key"],
                value=args["value"],
                subject=args.get("subject") or "user",
                attrs=args.get("attrs") or {},
                source="explicit",
                confidence=1.0,
            )
            return ToolResult("Stored [{}] {}".format(fact.id, fact.render()))

        if name == "recall":
            return ToolResult(_fmt_facts(memory.recall(args.get("query", ""))))

        if name == "list_facts":
            return ToolResult(_fmt_facts(memory.facts()))

        if name == "forget":
            fact_id = int(args["fact_id"])
            ok = memory.forget(fact_id)
            if ok:
                return ToolResult("Removed fact {}.".format(fact_id))
            return ToolResult("No active fact with id {}.".format(fact_id), is_error=True)

        if name == "search_history":
            hits = memory.search_history(args.get("query", ""))
            if not hits:
                return ToolResult("Nothing in past conversations matches that.")
            return ToolResult(
                "\n".join(
                    "{} {}: {}".format(h["created_at"], h["role"], h["content"][:300])
                    for h in hits
                )
            )

        return ToolResult("Unknown tool: {}".format(name), is_error=True)

    except KeyError as exc:
        return ToolResult("Missing required argument: {}".format(exc), is_error=True)
    except (ValueError, TypeError) as exc:
        return ToolResult("Bad argument: {}".format(exc), is_error=True)


def as_openai_tools():
    """Ollama and other OpenAI-compatible endpoints."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in TOOLS
    ]


def as_anthropic_tools():
    return [
        {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
        for t in TOOLS
    ]
