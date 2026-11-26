import json
import logging

import mcp.server.stdio
import mcp.types as types
from mcp.server import Server

from rally_mcp.connection import RallyConnection

logger = logging.getLogger(__name__)

FORMATTED_ID_PROP = {
    "type": "string",
    "description": "Rally FormattedID of a story, defect, or task, e.g. 'US12345'.",
}
TOKEN_PROP = {
    "type": "string",
    "description": "confirmation_token returned by the matching preview tool.",
}
FIELDS_PROP = {
    "type": "object",
    "description": (
        "Fields to set. Common: name, description, notes, owner (Rally email or "
        "username; empty to unassign). Stories: iteration, release, plan_estimate, "
        "schedule_state, blocked, blocked_reason. Defects: same as stories plus "
        "state, severity, priority. Tasks: state, estimate, to_do, actuals, "
        "blocked, blocked_reason. Iteration/release are matched by name."
    ),
}
CONFIRM_NOTE = (
    " Only call this after showing the preview to the user and receiving "
    "their explicit approval."
)

# tool name -> (description, input schema, handler method name)
WRITE_TOOLS = {
    "preview_create_work_item": (
        "Preview creating a Rally story, defect, or task. Writes nothing; returns "
        "the resolved fields and a single-use confirmation_token (10 minutes).",
        {
            "type": "object",
            "properties": {
                "work_item_type": {"type": "string", "enum": ["story", "defect", "task"]},
                "name": {"type": "string", "description": "Title of the new work item."},
                "project": {
                    "type": "string",
                    "description": "Rally project name. Required for stories and defects.",
                },
                "parent_formatted_id": {
                    "type": "string",
                    "description": (
                        "Parent FormattedID. Required for tasks (a story or defect); "
                        "optional for stories (a Feature, e.g. 'F12345')."
                    ),
                },
                "fields": FIELDS_PROP,
            },
            "required": ["work_item_type", "name"],
        },
        "preview_create_work_item",
    ),
    "create_work_item": (
        "Create the work item from a preview_create_work_item token." + CONFIRM_NOTE,
        {"type": "object", "properties": {"confirmation_token": TOKEN_PROP},
         "required": ["confirmation_token"]},
        "create_work_item",
    ),
    "preview_update_work_item": (
        "Preview updating fields (including status, owner, and iteration) on a "
        "Rally story, defect, or task. Writes nothing; shows current and proposed "
        "values and returns a single-use confirmation_token (10 minutes).",
        {
            "type": "object",
            "properties": {"formatted_id": FORMATTED_ID_PROP, "fields": FIELDS_PROP},
            "required": ["formatted_id", "fields"],
        },
        "preview_update_work_item",
    ),
    "update_work_item": (
        "Apply an update from a preview_update_work_item token. Fails if the item "
        "changed in Rally since the preview." + CONFIRM_NOTE,
        {"type": "object", "properties": {"confirmation_token": TOKEN_PROP},
         "required": ["confirmation_token"]},
        "update_work_item",
    ),
    "preview_add_comment": (
        "Preview adding a discussion comment to a Rally story, defect, or task. "
        "Writes nothing; returns a single-use confirmation_token (10 minutes).",
        {
            "type": "object",
            "properties": {
                "formatted_id": FORMATTED_ID_PROP,
                "text": {"type": "string", "description": "Plain-text comment."},
            },
            "required": ["formatted_id", "text"],
        },
        "preview_add_comment",
    ),
    "add_comment": (
        "Post a comment from a preview_add_comment token." + CONFIRM_NOTE,
        {"type": "object", "properties": {"confirmation_token": TOKEN_PROP},
         "required": ["confirmation_token"]},
        "add_comment",
    ),
    "preview_delete_work_item": (
        "Preview deleting a Rally story, defect, or task. Writes nothing; shows the "
        "item that would be deleted and returns a single-use confirmation_token "
        "(10 minutes).",
        {"type": "object", "properties": {"formatted_id": FORMATTED_ID_PROP},
         "required": ["formatted_id"]},
        "preview_delete_work_item",
    ),
    "delete_work_item": (
        "Delete the work item from a preview_delete_work_item token. Fails if the "
        "item changed in Rally since the preview. Treat as permanent." + CONFIRM_NOTE,
        {"type": "object", "properties": {"confirmation_token": TOKEN_PROP},
         "required": ["confirmation_token"]},
        "delete_work_item",
    ),
}


class RallyServer(Server):
    """MCP server exposing Rally work-item tools."""

    def __init__(self):
        super().__init__("rally-mcp-server")
        self.rally = RallyConnection()
        self._register_tools()
        self._register_call_handler()

    # ------------------------------------------------------------------
    # Tool registration
    # ------------------------------------------------------------------

    def _register_tools(self):
        @self.list_tools()
        async def list_tools() -> list[types.Tool]:
            return [
                types.Tool(
                    name="get_work_item",
                    description=(
                        "Retrieve a Rally work item by its FormattedID "
                        "(e.g. US12345, DE6789, TA111). Returns fields such as "
                        "name, description, schedule state, priority, owner, "
                        "project, iteration, release, estimates, tags, and notes."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "formatted_id": {
                                "type": "string",
                                "description": (
                                    "The Rally FormattedID of the work item, "
                                    "e.g. 'US12345' or 'DE6789'."
                                ),
                            }
                        },
                        "required": ["formatted_id"],
                    },
                )
            ] + [
                types.Tool(name=name, description=description, inputSchema=schema)
                for name, (description, schema, _) in WRITE_TOOLS.items()
            ]

    # ------------------------------------------------------------------
    # Tool invocation
    # ------------------------------------------------------------------

    def _register_call_handler(self):
        @self.call_tool()
        async def call_tool(
            name: str, arguments: dict
        ) -> list[types.TextContent]:
            # Arguments may contain ticket content; log the tool name only.
            logger.debug("call_tool name=%s", name)

            try:
                if name == "get_work_item":
                    formatted_id = arguments.get("formatted_id", "").strip()
                    if not formatted_id:
                        raise ValueError("'formatted_id' is required.")
                    result = self.rally.get_work_item(formatted_id)
                elif name in WRITE_TOOLS:
                    handler = getattr(self.rally, WRITE_TOOLS[name][2])
                    result = handler(**(arguments or {}))
                else:
                    result = {"error": f"Unknown tool: '{name}'"}

            except TypeError as exc:
                result = {"error": f"Invalid arguments for tool '{name}': {exc}"}
            except Exception as exc:
                logger.error("Tool '%s' raised an exception: %s", name, exc)
                result = {"error": str(exc)}

            return [
                types.TextContent(
                    type="text",
                    text=json.dumps(result, indent=2),
                )
            ]
