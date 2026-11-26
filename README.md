# Rally MCP Server

> Forked from [Data-Engineering-MCP/rally-mcp-server](https://github.com/Data-Engineering-MCP/rally-mcp-server).
> This fork adds API-key authentication and preview-confirm write tools (create, update, comment, delete).

A [Model Context Protocol](https://modelcontextprotocol.io/) server that lets AI assistants interact with Rally (CA Agile Central).

## Available Tools

| Tool | Description |
|---|---|
| `get_work_item` | Retrieve a Rally work item by FormattedID (US, DE, TA, TC, DS) |
| `preview_create_work_item` / `create_work_item` | Create a story, defect, or task (tasks need a parent story/defect) |
| `preview_update_work_item` / `update_work_item` | Update fields, including status, owner, iteration, release, estimates |
| `preview_add_comment` / `add_comment` | Add a discussion comment to a story, defect, or task |
| `preview_delete_work_item` / `delete_work_item` | Delete a story, defect, or task (treat as permanent) |

### Write safeguards

Writes are always two-step. A `preview_*` tool validates the request, resolves
owner/project/iteration/release names to Rally references, checks status values
against Rally's allowed values, and returns the exact change plus a
`confirmation_token`. Nothing is written until the matching confirm tool is
called with that token.

- Tokens are single-use, expire after 10 minutes, and only work with the matching action.
- The submitted payload is exactly what was previewed; tampered payloads are rejected.
- Updates and deletes are refused if the item changed in Rally after the preview.
- Only listed fields are writable. Bulk changes are not supported.
- Tool arguments (ticket content) are not logged.

Run the mocked tests (no network access):

```bash
python tests/test_write_tools.py -v
```

## Setup

### 1. Install dependencies

```bash
git clone https://github.com/varunkumarmeda/rally-mcp-server.git
cd rally-mcp-server
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Create a Rally API key

In Rally, open **Application Manager → API Keys** and create a key with
**full access** (read-only keys work for `get_work_item` only). Every change
the server makes is recorded in Rally under the key owner's name, so each
person should use their own key.

### 3. Add the server to your MCP client

Pass the key to the server as the `RALLY_API_KEY` environment variable. Keep
it in your client's secret store rather than in a file where possible.

**Cortex Code** — store the key once (the prompt hides input):

```bash
cortex secret store rally-api-key --prompt --scope persistent
```

Then add the server to `~/.snowflake/cortex/mcp.json` under `mcpServers`, so
the key is injected at launch. Windows example (on Windows the `cortex`
launcher is `cortex.cmd`; run `where cortex` to find it). On macOS/Linux use the
`cortex` path from `which cortex` and `venv/bin/python`:

```json
"rally": {
  "command": "C:\\Users\\<you>\\AppData\\Local\\cortex\\bin\\cortex.cmd",
  "args": [
    "secret", "run", "--map", "rally-api-key=RALLY_API_KEY", "--",
    "C:\\full\\path\\to\\rally-mcp-server\\venv\\Scripts\\python.exe",
    "C:\\full\\path\\to\\rally-mcp-server\\rally_mcp\\main.py"
  ]
}
```

Restart Cortex Code (`/restart`) to load the tools.

**Cursor / Claude Desktop** — add to `~/.cursor/mcp.json` (or
`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "rally": {
      "command": "/full/path/to/rally-mcp-server/venv/bin/python",
      "args": ["/full/path/to/rally-mcp-server/rally_mcp/main.py"],
      "env": { "RALLY_API_KEY": "<your-rally-api-key>" }
    }
  }
}
```

**Local `.env` (development only)** — copy `.env.example` to `.env` and set
`RALLY_API_KEY`. `.env` is git-ignored; never commit it.

### 4. Check it works

Ask your assistant to read a known work item, e.g. "get Rally work item
US12345". A 401 error means the key is missing, wrong, or revoked.

## Authentication

Prefers a **Rally API key** (`RALLY_API_KEY`), sent in the `ZSESSIONID` header. If no key is set, falls back to **HTTP Basic Authentication** with `RALLY_USERNAME` and `RALLY_PASSWORD` (not recommended). Never hard-code credentials.

## Workspace rules

Rally workspaces can enforce extra required fields. For example, some require
every new story to have a parent Feature (`parent_formatted_id`, e.g. `F12345`)
and a `plan_estimate`. If Rally rejects a create, the error lists the missing
fields.

## Supported FormattedID Prefixes

| Prefix | Artifact Type |
|---|---|
| `US` | User Story (HierarchicalRequirement) |
| `DE` | Defect |
| `TA` | Task |
| `TC` | Test Case |
| `DS` | Defect Suite |
