from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from responder_lambda.ai.schemas import IncidentReport
from responder_lambda.integrations.common.errors import IntegrationError
from responder_lambda.integrations.common.http import (
    create_http_client,
    https_parts,
    quiet_http_logging,
    send_request,
)
from responder_lambda.integrations.context import IncidentContext
from responder_lambda.integrations.jira.document import (
    _ISSUE_KEY,
    _PROJECT_KEY,
    build_jira_issue,
    incident_label,
)


@dataclass(frozen=True)
class JiraResult:
    issue_key: str
    created: bool


class JiraClient:
    """Creates incident tickets in Jira Cloud, once per incident."""

    def __init__(
        self,
        *,
        base_url: str,
        email: str,
        api_token: SecretStr,
        project_key: str,
        issue_type: str = "Task",
        http_client: httpx.Client | None = None,
    ) -> None:
        parts = https_parts(base_url)

        if parts is None:
            raise IntegrationError("JIRA_INVALID_BASE_URL")

        if not _PROJECT_KEY.fullmatch(project_key):
            raise IntegrationError("JIRA_INVALID_PROJECT_KEY")

        self._base_url = f"https://{parts.netloc}"
        self._auth = httpx.BasicAuth(email, api_token.get_secret_value())
        self._project_key = project_key
        self._issue_type = issue_type
        quiet_http_logging()
        self._http = http_client or create_http_client()

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        return send_request(
            self._http,
            method,
            f"{self._base_url}{path}",
            prefix="JIRA",
            auth=self._auth,
            headers={"Accept": "application/json"},
            **kwargs,
        )

    @staticmethod
    def _json(response: httpx.Response, expected_status: int) -> dict:
        if response.status_code != expected_status:
            raise IntegrationError(f"JIRA_HTTP_{response.status_code}")

        try:
            data = response.json()
        except ValueError:
            raise IntegrationError("JIRA_INVALID_RESPONSE") from None

        if not isinstance(data, dict):
            raise IntegrationError("JIRA_INVALID_RESPONSE")

        return data

    def find_existing_issue(self, incident_key: str) -> str | None:
        """Return the key of a ticket that already carries this incident's label."""

        label = incident_label(incident_key)

        response = self._request(
            "GET",
            "/rest/api/3/search/jql",
            params={
                "jql": f'project = "{self._project_key}" AND labels = "{label}"',
                "maxResults": 1,
                "fields": "key",
            },
        )

        issues = self._json(response, 200).get("issues")

        if not isinstance(issues, list):
            raise IntegrationError("JIRA_INVALID_RESPONSE")

        if not issues:
            return None

        issue_key = issues[0].get("key") if isinstance(issues[0], dict) else None

        if not isinstance(issue_key, str) or not _ISSUE_KEY.fullmatch(issue_key):
            raise IntegrationError("JIRA_INVALID_RESPONSE")

        return issue_key

    def create_issue(self, payload: dict) -> str:
        response = self._request("POST", "/rest/api/3/issue", json=payload)

        issue_key = self._json(response, 201).get("key")

        if not isinstance(issue_key, str) or not _ISSUE_KEY.fullmatch(issue_key):
            raise IntegrationError("JIRA_INVALID_RESPONSE")

        return issue_key

    def create_incident_issue(
        self,
        report: IncidentReport,
        context: IncidentContext,
    ) -> JiraResult:
        """Create the ticket unless one already exists for this incident."""

        existing = self.find_existing_issue(context.incident_key)

        if existing:
            return JiraResult(existing, created=False)

        payload = build_jira_issue(
            report,
            context,
            project_key=self._project_key,
            issue_type=self._issue_type,
        )

        return JiraResult(self.create_issue(payload), created=True)
