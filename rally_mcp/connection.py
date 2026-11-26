import base64
import logging
import os
from typing import Any

import requests
from dotenv import load_dotenv

from rally_mcp.tools.GetWorkItem import GetWorkItem
from rally_mcp.tools.WriteWorkItems import WriteWorkItems

logger = logging.getLogger(__name__)

load_dotenv()


class RallyAPIError(RuntimeError):
    """Raised when Rally returns errors in a response body."""


class RallyConnection(GetWorkItem, WriteWorkItems):
    """
    Manages authenticated communication with the Rally REST API v2.0.

    Authentication prefers a Rally API key sent in the ZSESSIONID header.
    HTTP Basic Auth (username + password) remains available as a fallback.
    """

    WSAPI_VERSION = "v2.0"
    REQUEST_TIMEOUT_SECONDS = 30

    def __init__(self):
        self.base_url = os.getenv("RALLY_BASE_URL", "https://rally1.rallydev.com").rstrip("/")
        self.api_key = os.getenv("RALLY_API_KEY")
        self.username = os.getenv("RALLY_USERNAME")
        self.password = os.getenv("RALLY_PASSWORD")

        if not self.api_key and (not self.username or not self.password):
            raise ValueError(
                "Set RALLY_API_KEY or both RALLY_USERNAME and RALLY_PASSWORD."
            )

        self._session: requests.Session | None = None
        self._pending_writes: dict = {}
        self.verify_connection()

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    def _get_auth_headers(self) -> dict[str, str]:
        """Return headers using the API key, or Basic Auth when no key is set."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["ZSESSIONID"] = self.api_key
        else:
            credentials = base64.b64encode(
                f"{self.username}:{self.password}".encode()
            ).decode()
            headers["Authorization"] = f"Basic {credentials}"
        return headers

    # ------------------------------------------------------------------
    # Session
    # ------------------------------------------------------------------

    def verify_connection(self) -> None:
        """Create a persistent requests session and verify credentials."""
        try:
            self._session = requests.Session()
            self._session.headers.update(self._get_auth_headers())
            logger.info("Rally session created for user: %s", self.username)
        except Exception as exc:
            logger.error("Failed to create Rally session: %s", exc)
            raise

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def rally_request(
        self,
        method: str,
        artifact_type: str,
        *,
        object_id: str | None = None,
        params: dict | None = None,
        payload: dict | None = None,
    ) -> dict[str, Any]:
        """
        Execute a request against the Rally WSAPI.

        Args:
            method:        HTTP verb (GET, POST, PUT, DELETE).
            artifact_type: Rally artifact type, e.g. "hierarchicalrequirement".
            object_id:     Optional Rally ObjectID for single-object endpoints.
            params:        Query-string parameters (e.g. query, fetch, pagesize).
            payload:       JSON body for POST/PUT requests.

        Returns:
            Parsed JSON response as a dict.
        """
        url = f"{self.base_url}/slm/webservice/{self.WSAPI_VERSION}/{artifact_type}"
        if object_id:
            url = f"{url}/{object_id}"
        return self.rally_request_url(url, method=method, params=params, payload=payload)

    def rally_request_url(
        self,
        url: str,
        *,
        method: str = "GET",
        params: dict | None = None,
        payload: dict | None = None,
    ) -> dict[str, Any]:
        """Execute a request against a full Rally WSAPI URL (e.g. a returned _ref)."""
        if not url.startswith(f"{self.base_url}/slm/webservice/"):
            raise ValueError("Refusing to call a URL outside the Rally WSAPI.")

        logger.debug("%s %s", method, url)

        try:
            response = self._session.request(
                method,
                url,
                params=params,
                json=payload,
                timeout=self.REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            logger.error("Rally HTTP error: %s", exc)
            raise

        if not response.content:
            return {}

        data = response.json()
        # Write endpoints report failures in the body with HTTP 200.
        for key in ("OperationResult", "CreateResult"):
            errors = data.get(key, {}).get("Errors")
            if errors:
                raise RallyAPIError(f"Rally rejected the request: {errors}")
        return data

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def cleanup(self) -> None:
        """Close the HTTP session."""
        if self._session:
            try:
                self._session.close()
                logger.info("Rally session closed.")
            except Exception as exc:
                logger.warning("Error closing Rally session: %s", exc)
