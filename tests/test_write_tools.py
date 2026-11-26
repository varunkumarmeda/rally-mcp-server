"""Mocked tests for the Rally write tools. No network calls are made."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

with patch("dotenv.load_dotenv"):
    from rally_mcp.connection import RallyAPIError, RallyConnection
from rally_mcp.tools.WriteWorkItems import RallyWriteError

BASE = "https://rally1.rallydev.com/slm/webservice/v2.0/"
STORY_REF = BASE + "hierarchicalrequirement/111"


def query(*results):
    return {"QueryResult": {"Errors": [], "Results": list(results)}}


class FakeRally:
    """Routes requests by URL path and records writes."""

    def __init__(self):
        self.writes = []
        self.last_update = "2026-11-18T14:44:39.680Z"
        self.users = [{"_ref": BASE + "user/9", "_refObjectName": "Varun Kumar"}]

    def __call__(self, url, method="GET", params=None, payload=None):
        path = url[len(BASE):]
        if method in ("POST", "DELETE"):
            self.writes.append((path, payload))
            if method == "DELETE":
                return {"OperationResult": {"Errors": []}}
            if path.endswith("/create"):
                return {"CreateResult": {"Errors": [], "Object": {"FormattedID": "US999", "Name": "x"}}}
            return {"OperationResult": {"Errors": []}}
        if path.startswith(("hierarchicalrequirement", "defect", "task")):
            fid = params["query"].split('"')[1]
            if fid.endswith("404"):
                return query()
            return query({
                "_ref": STORY_REF,
                "ObjectID": 111,
                "FormattedID": fid,
                "Name": "Story",
                "LastUpdateDate": self.last_update,
                "Project": {"_ref": BASE + "project/5", "_refObjectName": "RM"},
                "ScheduleState": "Defined",
            })
        if path == "user":
            return query(*self.users)
        if path == "portfolioitem/feature":
            return query({"_ref": BASE + "portfolioitem/feature/12429", "FormattedID": "F12429",
                          "Name": "Productionalization Support"})
        if path in ("project", "iteration", "release"):
            return query({"_ref": BASE + f"{path}/7", "_refObjectName": params["query"].split('"')[1]})
        if path == "typedefinition":
            return query({"Attributes": {"_ref": BASE + "TypeDefinition/1/Attributes"}})
        if path.endswith("/Attributes"):
            return query({"ElementName": "ScheduleState",
                          "AllowedValues": {"_ref": BASE + "AttributeDefinition/2/AllowedValues"}})
        if path.endswith("/AllowedValues"):
            return query(*({"StringValue": v} for v in ("Defined", "In-Progress", "Completed", "Accepted")))
        raise AssertionError(f"Unexpected request: {method} {path}")


class WriteToolTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"RALLY_API_KEY": "test-key"}, clear=True):
            self.rally = RallyConnection()
        self.fake = FakeRally()
        patcher = patch.object(self.rally, "rally_request_url", side_effect=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_preview_writes_nothing_and_confirm_posts_exact_payload(self):
        preview = self.rally.preview_update_work_item(
            "us242001", {"schedule_state": "Completed", "owner": "vkumar3@example.com"})
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(preview["preview"]["current"]["schedule_state"], "Defined")
        self.rally.update_work_item(preview["confirmation_token"])
        path, payload = self.fake.writes[0]
        self.assertEqual(path, "hierarchicalrequirement/111")
        self.assertEqual(payload, {"HierarchicalRequirement": {
            "ScheduleState": "Completed", "Owner": BASE + "user/9"}})

    def test_token_is_single_use(self):
        token = self.rally.preview_add_comment("US1", "hi")["confirmation_token"]
        self.rally.add_comment(token)
        with self.assertRaises(RallyWriteError):
            self.rally.add_comment(token)

    def test_token_bound_to_action(self):
        token = self.rally.preview_add_comment("US1", "hi")["confirmation_token"]
        with self.assertRaises(RallyWriteError):
            self.rally.update_work_item(token)
        self.assertEqual(self.fake.writes, [])

    def test_expired_token_rejected(self):
        token = self.rally.preview_add_comment("US1", "hi")["confirmation_token"]
        self.rally._pending_writes[token]["expires"] = 0
        with self.assertRaises(RallyWriteError):
            self.rally.add_comment(token)

    def test_tampered_payload_rejected(self):
        token = self.rally.preview_add_comment("US1", "hi")["confirmation_token"]
        self.rally._pending_writes[token]["payload"]["Text"] = "changed"
        with self.assertRaises(RallyWriteError):
            self.rally.add_comment(token)
        self.assertEqual(self.fake.writes, [])

    def test_stale_item_rejected(self):
        token = self.rally.preview_update_work_item("US1", {"name": "New"})["confirmation_token"]
        self.fake.last_update = "2026-11-19T00:00:00.000Z"
        with self.assertRaises(RallyWriteError):
            self.rally.update_work_item(token)
        self.assertEqual(self.fake.writes, [])

    def test_invalid_status_and_unknown_field_rejected(self):
        with self.assertRaises(RallyWriteError):
            self.rally.preview_update_work_item("US1", {"schedule_state": "Done-ish"})
        with self.assertRaises(RallyWriteError):
            self.rally.preview_update_work_item("US1", {"ObjectID": 5})
        with self.assertRaises(RallyWriteError):
            self.rally.preview_update_work_item("TA1", {"iteration": "Sprint 17"})

    def test_ambiguous_owner_rejected(self):
        self.fake.users.append({"_ref": BASE + "user/10", "_refObjectName": "Other"})
        with self.assertRaises(RallyWriteError):
            self.rally.preview_update_work_item("US1", {"owner": "kumar"})

    def test_formatted_id_validation(self):
        for bad in ("US", "U S1", 'US1") OR (1', "TC12", "XX1"):
            with self.assertRaises(RallyWriteError):
                self.rally.preview_add_comment(bad, "hi")
        with self.assertRaises(RallyWriteError):
            self.rally.preview_add_comment("US404", "hi")

    def test_query_injection_characters_rejected(self):
        with self.assertRaises(RallyWriteError):
            self.rally.preview_update_work_item("US1", {"owner": 'a") OR (UserName = "b'})

    def test_create_task_requires_parent_and_uses_work_product(self):
        with self.assertRaises(RallyWriteError):
            self.rally.preview_create_work_item("task", "Do it")
        preview = self.rally.preview_create_work_item("task", "Do it", parent_formatted_id="US1")
        self.rally.create_work_item(preview["confirmation_token"])
        path, payload = self.fake.writes[0]
        self.assertEqual(path, "task/create")
        self.assertEqual(payload["Task"]["WorkProduct"], STORY_REF)

    def test_create_story_resolves_project_scoped_iteration(self):
        preview = self.rally.preview_create_work_item(
            "story", "New story", project="Revenue Management - Phase 3",
            fields={"iteration": "Sprint 17", "plan_estimate": 2})
        payload = self.rally._pending_writes[preview["confirmation_token"]]["payload"]
        self.assertEqual(payload["Project"], BASE + "project/7")
        self.assertEqual(payload["Iteration"], BASE + "iteration/7")
        self.assertEqual(payload["PlanEstimate"], 2.0)
        self.assertEqual(self.fake.writes, [])

    def test_create_story_with_feature_parent(self):
        preview = self.rally.preview_create_work_item(
            "story", "New story", project="RM", parent_formatted_id="f12429",
            fields={"plan_estimate": 1})
        payload = self.rally._pending_writes[preview["confirmation_token"]]["payload"]
        self.assertEqual(payload["PortfolioItem"], BASE + "portfolioitem/feature/12429")
        self.assertEqual(preview["preview"]["fields"]["parent"], "F12429: Productionalization Support")
        for bad in ("US1", "F12429x"):
            with self.assertRaises(RallyWriteError):
                self.rally.preview_create_work_item("story", "x", project="RM", parent_formatted_id=bad)
        with self.assertRaises(RallyWriteError):
            self.rally.preview_create_work_item("defect", "x", project="RM", parent_formatted_id="F12429")

    def test_delete_requires_confirmation_and_rejects_stale(self):
        preview = self.rally.preview_delete_work_item("US1")
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(preview["preview"]["formatted_id"], "US1")
        self.rally.delete_work_item(preview["confirmation_token"])
        self.assertEqual(self.fake.writes, [("hierarchicalrequirement/111", None)])
        with self.assertRaises(RallyWriteError):
            self.rally.delete_work_item(preview["confirmation_token"])

        token = self.rally.preview_delete_work_item("US1")["confirmation_token"]
        self.fake.last_update = "2026-11-19T00:00:00.000Z"
        with self.assertRaises(RallyWriteError):
            self.rally.delete_work_item(token)
        self.assertEqual(len(self.fake.writes), 1)

    def test_comment_text_is_html_escaped(self):
        token = self.rally.preview_add_comment("US1", "<b>x</b>\nline2")["confirmation_token"]
        self.rally.add_comment(token)
        _, payload = self.fake.writes[0]
        self.assertEqual(payload["ConversationPost"]["Text"], "&lt;b&gt;x&lt;/b&gt;<br>line2")


class TransportTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"RALLY_API_KEY": "test-key"}, clear=True):
            self.rally = RallyConnection()

    def test_body_errors_raise_and_timeout_is_set(self):
        class Response:
            content = b"{}"
            def raise_for_status(self):
                pass
            def json(self):
                return {"OperationResult": {"Errors": ["Not authorized"]}}

        with patch.object(self.rally._session, "request", return_value=Response()) as request:
            with self.assertRaises(RallyAPIError):
                self.rally.rally_request("POST", "defect", object_id="1", payload={})
        self.assertEqual(request.call_args.kwargs["timeout"], 30)

    def test_foreign_urls_refused(self):
        with self.assertRaises(ValueError):
            self.rally.rally_request_url("https://example.com/slm/webservice/x")


if __name__ == "__main__":
    unittest.main()
