import hashlib
import html
import json
import logging
import re
import secrets
import time

logger = logging.getLogger(__name__)


class RallyWriteError(ValueError):
    """Raised when a write request is invalid or cannot be confirmed."""


class WriteWorkItems:
    """
    Mixin for previewing and confirming Rally writes.

    Every write is two-step: a preview validates the request, resolves
    references, and returns a single-use confirmation token. The matching
    confirm call submits exactly the previewed payload.
    """

    TOKEN_TTL_SECONDS = 600

    # FormattedID prefix -> (WSAPI path, payload type name)
    WRITE_TYPES = {
        "US": ("hierarchicalrequirement", "HierarchicalRequirement"),
        "DE": ("defect", "Defect"),
        "TA": ("task", "Task"),
    }
    TYPE_ALIASES = {"story": "US", "user_story": "US", "defect": "DE", "task": "TA"}

    # Writable fields per artifact type: tool field -> Rally attribute
    COMMON_FIELDS = {
        "name": "Name",
        "description": "Description",
        "notes": "Notes",
        "owner": "Owner",
    }
    TYPE_FIELDS = {
        "US": {
            "iteration": "Iteration",
            "release": "Release",
            "plan_estimate": "PlanEstimate",
            "schedule_state": "ScheduleState",
            "blocked": "Blocked",
            "blocked_reason": "BlockedReason",
        },
        "DE": {
            "iteration": "Iteration",
            "release": "Release",
            "plan_estimate": "PlanEstimate",
            "schedule_state": "ScheduleState",
            "state": "State",
            "severity": "Severity",
            "priority": "Priority",
            "blocked": "Blocked",
            "blocked_reason": "BlockedReason",
        },
        "TA": {
            "state": "State",
            "estimate": "Estimate",
            "to_do": "ToDo",
            "actuals": "Actuals",
            "blocked": "Blocked",
            "blocked_reason": "BlockedReason",
        },
    }
    VALIDATED_ATTRIBUTES = {"ScheduleState", "State", "Severity", "Priority"}

    _FORMATTED_ID = re.compile(r"^(US|DE|TA)(\d+)$")

    # ------------------------------------------------------------------
    # Public preview tools
    # ------------------------------------------------------------------

    def preview_create_work_item(
        self,
        work_item_type: str,
        name: str,
        project: str | None = None,
        parent_formatted_id: str | None = None,
        fields: dict | None = None,
    ) -> dict:
        prefix = self.TYPE_ALIASES.get((work_item_type or "").strip().lower())
        if not prefix:
            raise RallyWriteError("work_item_type must be 'story', 'defect', or 'task'.")
        path, type_name = self.WRITE_TYPES[prefix]

        values = dict(fields or {})
        if "name" in values:
            raise RallyWriteError("Pass the name as the 'name' argument, not inside fields.")
        values["name"] = name
        payload, display = self._build_payload(prefix, values, project_ref=None)

        if prefix == "TA":
            if project:
                raise RallyWriteError("Tasks inherit their project from the parent work item.")
            if not parent_formatted_id:
                raise RallyWriteError("Tasks require parent_formatted_id (a story or defect).")
            parent = self._resolve_item(parent_formatted_id, allowed_prefixes=("US", "DE"))
            payload["WorkProduct"] = parent["_ref"]
            display["parent"] = parent["FormattedID"]
        else:
            if parent_formatted_id and prefix != "US":
                raise RallyWriteError("Defects do not support parent_formatted_id.")
            if parent_formatted_id:
                feature = self._resolve_feature(parent_formatted_id)
                payload["PortfolioItem"] = feature["_ref"]
                display["parent"] = f"{feature['FormattedID']}: {feature.get('Name')}"
            if not project:
                raise RallyWriteError("Stories and defects require a project.")
            project_obj = self._resolve_named("project", project)
            payload["Project"] = project_obj["_ref"]
            display["project"] = project_obj["_refObjectName"]
            # Iteration/release must belong to the chosen project.
            payload, display = self._resolve_scoped(payload, display, project_obj["_ref"])

        return self._issue_token(
            action="create",
            target={"path": path, "type_name": type_name},
            payload=payload,
            summary={"action": "create", "type": type_name, "fields": display},
        )

    def preview_update_work_item(self, formatted_id: str, fields: dict) -> dict:
        if not fields:
            raise RallyWriteError("Provide at least one field to update.")
        item = self._resolve_item(formatted_id, allowed_prefixes=tuple(self.WRITE_TYPES))
        prefix = self._FORMATTED_ID.match(item["FormattedID"]).group(1)
        path, type_name = self.WRITE_TYPES[prefix]

        payload, display = self._build_payload(prefix, dict(fields), project_ref=None)
        project_ref = (item.get("Project") or {}).get("_ref")
        payload, display = self._resolve_scoped(payload, display, project_ref)

        current = {key: self._display_value(item.get(attr)) for key, attr in self._field_map(prefix).items()
                   if key in display}
        return self._issue_token(
            action="update",
            target={
                "path": path,
                "type_name": type_name,
                "object_id": str(item["ObjectID"]),
                "formatted_id": item["FormattedID"],
                "last_update": item.get("LastUpdateDate"),
            },
            payload=payload,
            summary={
                "action": "update",
                "formatted_id": item["FormattedID"],
                "name": item.get("Name"),
                "current": current,
                "proposed": display,
            },
        )

    def preview_add_comment(self, formatted_id: str, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            raise RallyWriteError("Comment text cannot be empty.")
        item = self._resolve_item(formatted_id, allowed_prefixes=tuple(self.WRITE_TYPES))
        body = html.escape(text).replace("\r\n", "\n").replace("\n", "<br>")
        return self._issue_token(
            action="comment",
            target={
                "path": "conversationpost",
                "type_name": "ConversationPost",
                "formatted_id": item["FormattedID"],
            },
            payload={"Artifact": item["_ref"], "Text": body},
            summary={
                "action": "add_comment",
                "formatted_id": item["FormattedID"],
                "name": item.get("Name"),
                "comment": text,
            },
        )

    def preview_delete_work_item(self, formatted_id: str) -> dict:
        item = self._resolve_item(formatted_id, allowed_prefixes=tuple(self.WRITE_TYPES))
        prefix = self._FORMATTED_ID.match(item["FormattedID"]).group(1)
        path, type_name = self.WRITE_TYPES[prefix]
        return self._issue_token(
            action="delete",
            target={
                "path": path,
                "type_name": type_name,
                "object_id": str(item["ObjectID"]),
                "formatted_id": item["FormattedID"],
                "last_update": item.get("LastUpdateDate"),
            },
            payload={},
            summary={
                "action": "delete",
                "formatted_id": item["FormattedID"],
                "name": item.get("Name"),
                "owner": self._display_value(item.get("Owner")),
                "project": self._display_value(item.get("Project")),
                "warning": "Deleting is treated as permanent.",
            },
        )

    # ------------------------------------------------------------------
    # Public confirm tools
    # ------------------------------------------------------------------

    def delete_work_item(self, confirmation_token: str) -> dict:
        pending = self._consume_token(confirmation_token, "delete")
        target = pending["target"]
        latest = self._resolve_item(target["formatted_id"], allowed_prefixes=tuple(self.WRITE_TYPES))
        if str(latest["ObjectID"]) != target["object_id"] or latest.get("LastUpdateDate") != target["last_update"]:
            raise RallyWriteError(
                f"{target['formatted_id']} changed in Rally after the preview. "
                "Preview the delete again before confirming."
            )
        self.rally_request("DELETE", target["path"], object_id=target["object_id"])
        return {"deleted": target["formatted_id"], "name": pending["summary"]["name"]}

    def create_work_item(self, confirmation_token: str) -> dict:
        pending = self._consume_token(confirmation_token, "create")
        result = self._post_create(pending)
        created = result.get("Object", {})
        return {"created": created.get("FormattedID"), "name": created.get("Name")}

    def update_work_item(self, confirmation_token: str) -> dict:
        pending = self._consume_token(confirmation_token, "update")
        target = pending["target"]
        latest = self._resolve_item(target["formatted_id"], allowed_prefixes=tuple(self.WRITE_TYPES))
        if latest.get("LastUpdateDate") != target["last_update"]:
            raise RallyWriteError(
                f"{target['formatted_id']} changed in Rally after the preview. "
                "Preview the update again before confirming."
            )
        self.rally_request(
            "POST",
            target["path"],
            object_id=target["object_id"],
            payload={target["type_name"]: pending["payload"]},
        )
        return {"updated": target["formatted_id"], "fields": pending["summary"]["proposed"]}

    def add_comment(self, confirmation_token: str) -> dict:
        pending = self._consume_token(confirmation_token, "comment")
        self._post_create(pending)
        return {"commented_on": pending["target"]["formatted_id"]}

    # ------------------------------------------------------------------
    # Token handling
    # ------------------------------------------------------------------

    def _issue_token(self, action: str, target: dict, payload: dict, summary: dict) -> dict:
        self._purge_expired_tokens()
        token = secrets.token_urlsafe(16)
        self._pending_writes[token] = {
            "action": action,
            "target": target,
            "payload": payload,
            "summary": summary,
            "digest": self._digest(action, target, payload),
            "expires": time.monotonic() + self.TOKEN_TTL_SECONDS,
        }
        return {
            "preview": summary,
            "confirmation_token": token,
            "expires_in_seconds": self.TOKEN_TTL_SECONDS,
            "note": "Nothing has been written. Confirm with the matching tool and this token.",
        }

    def _consume_token(self, token: str, action: str) -> dict:
        self._purge_expired_tokens()
        pending = self._pending_writes.pop((token or "").strip(), None)
        if not pending:
            raise RallyWriteError("Confirmation token is invalid, expired, or already used. Preview again.")
        if pending["action"] != action:
            raise RallyWriteError(
                f"This token is for a '{pending['action']}' preview, not '{action}'. Preview again."
            )
        if pending["digest"] != self._digest(action, pending["target"], pending["payload"]):
            raise RallyWriteError("Previewed payload was altered. Preview again.")
        return pending

    def _purge_expired_tokens(self) -> None:
        if not hasattr(self, "_pending_writes"):
            self._pending_writes = {}
        now = time.monotonic()
        for token in [t for t, p in self._pending_writes.items() if p["expires"] <= now]:
            del self._pending_writes[token]

    @staticmethod
    def _digest(action: str, target: dict, payload: dict) -> str:
        blob = json.dumps([action, target, payload], sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()

    # ------------------------------------------------------------------
    # Payload building and validation
    # ------------------------------------------------------------------

    def _field_map(self, prefix: str) -> dict:
        return {**self.COMMON_FIELDS, **self.TYPE_FIELDS[prefix]}

    def _build_payload(self, prefix: str, values: dict, project_ref):
        field_map = self._field_map(prefix)
        unknown = sorted(set(values) - set(field_map))
        if unknown:
            raise RallyWriteError(
                f"Unsupported field(s) for this type: {unknown}. Allowed: {sorted(field_map)}"
            )

        payload, display = {}, {}
        type_name = self.WRITE_TYPES[prefix][1]
        for key, value in values.items():
            attr = field_map[key]
            if key == "name":
                value = (value or "").strip()
                if not value:
                    raise RallyWriteError("name cannot be empty.")
            elif key == "owner":
                if value in (None, ""):
                    payload[attr], display[key] = None, None
                    continue
                user = self._resolve_user(value)
                payload[attr], display[key] = user["_ref"], user["_refObjectName"]
                continue
            elif key in ("iteration", "release"):
                # Resolved later, scoped to the project.
                payload[attr], display[key] = value, value
                continue
            elif key in ("plan_estimate", "estimate", "to_do", "actuals"):
                if value is not None:
                    try:
                        value = float(value)
                    except (TypeError, ValueError):
                        raise RallyWriteError(f"{key} must be a number.")
                    if value < 0:
                        raise RallyWriteError(f"{key} cannot be negative.")
            elif key == "blocked":
                if not isinstance(value, bool):
                    raise RallyWriteError("blocked must be true or false.")
            elif attr in self.VALIDATED_ATTRIBUTES:
                allowed = self._allowed_values(type_name, attr)
                if allowed and value not in allowed:
                    raise RallyWriteError(f"Invalid {key} '{value}'. Allowed values: {allowed}")
            payload[attr], display[key] = value, value
        return payload, display

    def _resolve_scoped(self, payload: dict, display: dict, project_ref):
        for key, attr in (("iteration", "Iteration"), ("release", "Release")):
            if attr not in payload:
                continue
            value = payload[attr]
            if value in (None, ""):
                payload[attr], display[key] = None, None
                continue
            obj = self._resolve_named(key, value, project_ref=project_ref)
            payload[attr], display[key] = obj["_ref"], obj["_refObjectName"]
        return payload, display

    # ------------------------------------------------------------------
    # Rally lookups
    # ------------------------------------------------------------------

    def _resolve_item(self, formatted_id: str, allowed_prefixes: tuple) -> dict:
        formatted_id = (formatted_id or "").strip().upper()
        match = self._FORMATTED_ID.match(formatted_id)
        if not match or match.group(1) not in allowed_prefixes:
            raise RallyWriteError(
                f"Invalid FormattedID '{formatted_id}'. Expected one of {list(allowed_prefixes)} followed by digits."
            )
        path, _ = self.WRITE_TYPES[match.group(1)]
        data = self.rally_request(
            "GET",
            path,
            params={
                "query": f'(FormattedID = "{formatted_id}")',
                "fetch": "ObjectID,FormattedID,Name,LastUpdateDate,Project,"
                         + ",".join(self._field_map(match.group(1)).values()),
                "pagesize": 2,
            },
        )
        results = self._query_results(data)
        if not results:
            raise RallyWriteError(f"No work item found with FormattedID '{formatted_id}'.")
        if len(results) > 1:
            raise RallyWriteError(f"FormattedID '{formatted_id}' matched multiple items.")
        return results[0]

    def _resolve_feature(self, formatted_id: str) -> dict:
        formatted_id = (formatted_id or "").strip().upper()
        if not re.fullmatch(r"F\d+", formatted_id):
            raise RallyWriteError(
                f"Invalid parent '{formatted_id}'. A story's parent must be a Feature, e.g. 'F12345'."
            )
        data = self.rally_request(
            "GET",
            "portfolioitem/feature",
            params={
                "query": f'(FormattedID = "{formatted_id}")',
                "fetch": "ObjectID,FormattedID,Name",
                "pagesize": 2,
            },
        )
        return self._single(self._query_results(data), "feature", formatted_id)

    def _resolve_user(self, value: str) -> dict:
        value = self._safe_query_value(value, "owner")
        data = self.rally_request(
            "GET",
            "user",
            params={
                "query": f'((EmailAddress = "{value}") OR (UserName = "{value}"))',
                "fetch": "ObjectID,UserName,DisplayName,EmailAddress",
                "pagesize": 2,
            },
        )
        return self._single(self._query_results(data), "owner", value, hint="Use the Rally email or username.")

    def _resolve_named(self, kind: str, value: str, project_ref=None) -> dict:
        value = self._safe_query_value(value, kind)
        query = f'(Name = "{value}")'
        if project_ref:
            query = f'({query} AND (Project = "{project_ref}"))'
        data = self.rally_request(
            "GET",
            kind,
            params={"query": query, "fetch": "ObjectID,Name", "pagesize": 2},
        )
        return self._single(self._query_results(data), kind, value)

    def _allowed_values(self, type_name: str, attribute: str) -> list:
        cache = self.__dict__.setdefault("_allowed_cache", {})
        key = (type_name, attribute)
        if key in cache:
            return cache[key]

        typedefs = self._query_results(self.rally_request(
            "GET",
            "typedefinition",
            params={"query": f'(ElementName = "{type_name}")', "fetch": "Attributes", "pagesize": 1},
        ))
        allowed = []
        if typedefs:
            attrs = self._query_results(self.rally_request_url(
                typedefs[0]["Attributes"]["_ref"],
                params={"fetch": "ElementName,AllowedValues", "pagesize": 200},
            ))
            for attr in attrs:
                if attr.get("ElementName") == attribute:
                    values = self._query_results(self.rally_request_url(
                        attr["AllowedValues"]["_ref"],
                        params={"fetch": "StringValue", "pagesize": 200},
                    ))
                    allowed = [v.get("StringValue") for v in values if v.get("StringValue")]
                    break
        cache[key] = allowed
        return allowed

    def _post_create(self, pending: dict) -> dict:
        target = pending["target"]
        data = self.rally_request(
            "POST",
            target["path"],
            object_id="create",
            payload={target["type_name"]: pending["payload"]},
        )
        return data.get("CreateResult", {})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _query_results(data: dict) -> list:
        result = data.get("QueryResult", {})
        if result.get("Errors"):
            raise RallyWriteError(f"Rally query failed: {result['Errors']}")
        return result.get("Results", [])

    @staticmethod
    def _single(results: list, kind: str, value: str, hint: str = "") -> dict:
        if not results:
            raise RallyWriteError(f"No {kind} found matching '{value}'. {hint}".strip())
        if len(results) > 1:
            raise RallyWriteError(f"'{value}' matched multiple {kind} records. Be more specific. {hint}".strip())
        return results[0]

    @staticmethod
    def _safe_query_value(value, kind: str) -> str:
        value = str(value or "").strip()
        if not value:
            raise RallyWriteError(f"{kind} cannot be empty.")
        if any(ch in value for ch in '"()\\'):
            raise RallyWriteError(f"{kind} contains unsupported characters.")
        return value

    @staticmethod
    def _display_value(value):
        if isinstance(value, dict):
            return value.get("_refObjectName")
        return value
