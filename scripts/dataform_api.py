"""Thin client for the Dataform REST API (v1beta1).

Used by scripts/deploy.py and by CI. Authentication is Application Default
Credentials, so the same code works with:
  * a local `gcloud auth application-default login`
  * Workload Identity Federation in GitHub Actions
  * the Cloud Build service account
No service-account JSON keys are needed anywhere.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import google.auth
import requests
from google.auth.transport.requests import Request as AuthRequest

BASE = "https://dataform.googleapis.com/v1beta1"
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
TERMINAL_STATES = {"SUCCEEDED", "CANCELLED", "FAILED"}


class DataformApiError(RuntimeError):
    """Any non-2xx response, or a compilation that produced errors.

    `status` carries the HTTP status code when there was one, so callers can
    branch on it (409 = already exists) instead of matching on text.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class DataformClient:
    def __init__(self, project: str, location: str, repository: str) -> None:
        self.project = project
        self.location = location
        self.repository = repository
        self._creds, _ = google.auth.default(scopes=SCOPES)
        self._session = requests.Session()

    # ---------------------------------------------------------------- helpers
    @property
    def repo_path(self) -> str:
        return (
            f"projects/{self.project}/locations/{self.location}"
            f"/repositories/{self.repository}"
        )

    def _token(self) -> str:
        if not self._creds.valid:
            self._creds.refresh(AuthRequest())
        return self._creds.token

    def _call(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        url = path if path.startswith("http") else f"{BASE}/{path.lstrip('/')}"
        headers = {"Authorization": f"Bearer {self._token()}"}
        resp = self._session.request(method, url, headers=headers, timeout=120, **kwargs)
        if resp.status_code >= 400:
            raise DataformApiError(
                f"{method} {url} -> {resp.status_code}: {resp.text}",
                status=resp.status_code,
            )
        return resp.json() if resp.text else {}

    # ------------------------------------------------------------ compilation
    def create_compilation_result(
        self, git_commitish: str, code_compilation_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compile a specific commit/branch/tag with environment overrides."""
        body = {
            "gitCommitish": git_commitish,
            "codeCompilationConfig": code_compilation_config,
        }
        result = self._call("POST", f"{self.repo_path}/compilationResults", json=body)
        errors = result.get("compilationErrors") or []
        if errors:
            lines = [
                f"  - {e.get('path', '?')}: {e.get('message', '')}" for e in errors
            ]
            raise DataformApiError(
                "Compilation failed with %d error(s):\n%s" % (len(errors), "\n".join(lines))
            )
        return result

    def query_compilation_actions(self, compilation_result: str) -> List[Dict[str, Any]]:
        actions: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            params = {"pageSize": 1000}
            if page_token:
                params["pageToken"] = page_token
            page = self._call("GET", f"{compilation_result}:query", params=params)
            actions.extend(page.get("compilationResultActions", []))
            page_token = page.get("nextPageToken")
            if not page_token:
                return actions

    # ------------------------------------------------------------- invocation
    def invoke(
        self,
        compilation_result: str,
        included_tags: Optional[List[str]] = None,
        included_targets: Optional[List[Dict[str, str]]] = None,
        full_refresh: bool = False,
        transitive_dependencies: bool = True,
        service_account: Optional[str] = None,
    ) -> Dict[str, Any]:
        invocation_config: Dict[str, Any] = {
            "transitiveDependenciesIncluded": transitive_dependencies,
            "fullyRefreshIncrementalTablesEnabled": full_refresh,
        }
        if included_tags:
            invocation_config["includedTags"] = included_tags
        if included_targets:
            invocation_config["includedTargets"] = included_targets
        if service_account:
            invocation_config["serviceAccount"] = service_account
        body = {
            "compilationResult": compilation_result,
            "invocationConfig": invocation_config,
        }
        return self._call("POST", f"{self.repo_path}/workflowInvocations", json=body)

    def wait_for(self, invocation_name: str, poll_seconds: int = 15,
                 timeout_seconds: int = 3600) -> Dict[str, Any]:
        deadline = time.time() + timeout_seconds
        state = "UNKNOWN"
        while time.time() < deadline:
            inv = self._call("GET", invocation_name)
            state = inv.get("state", "UNKNOWN")
            if state in TERMINAL_STATES:
                return inv
            time.sleep(poll_seconds)
        raise DataformApiError(
            f"Timed out after {timeout_seconds}s waiting for {invocation_name} (last state {state})"
        )

    def failed_actions(self, invocation_name: str) -> List[Dict[str, Any]]:
        page = self._call("GET", f"{invocation_name}:query", params={"pageSize": 1000})
        return [
            a
            for a in page.get("workflowInvocationActions", [])
            if a.get("state") in {"FAILED", "CANCELLED"}
        ]

    # ------------------------------------------------------- release/workflow
    def upsert_release_config(
        self,
        release_config_id: str,
        git_commitish: str,
        code_compilation_config: Dict[str, Any],
        cron_schedule: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "gitCommitish": git_commitish,
            "codeCompilationConfig": code_compilation_config,
        }
        if cron_schedule:
            body["cronSchedule"] = cron_schedule
            if time_zone:
                body["timeZone"] = time_zone
        name = f"{self.repo_path}/releaseConfigs/{release_config_id}"
        try:
            return self._call(
                "POST",
                f"{self.repo_path}/releaseConfigs",
                params={"releaseConfigId": release_config_id},
                json=body,
            )
        except DataformApiError as exc:
            if exc.status != 409:
                raise

        # The release config already exists. codeCompilationConfig is immutable
        # once set, so it must be left out of the update mask or the PATCH is
        # rejected with "update_mask contains immutable fields".
        mutable = {k: v for k, v in body.items() if k != "codeCompilationConfig"}
        updated = self._call(
            "PATCH",
            name,
            params={"updateMask": ",".join(mutable.keys())},
            json=mutable,
        )

        # Warn if the stored compilation config has drifted from the file. Only
        # scheduled runs use it - deploy.py creates its own compilation result
        # for every invocation - so this is a warning, not an error.
        live = updated.get("codeCompilationConfig") or {}
        wanted = code_compilation_config or {}
        drift = [k for k, v in wanted.items() if live.get(k) != v]
        if drift:
            print(
                f"warning: release config '{release_config_id}' was created with a "
                f"different compilation config and these keys cannot be updated: "
                f"{', '.join(sorted(drift))}. Delete and recreate the release "
                f"config if scheduled runs must pick the new values up."
            )
        return updated

    def upsert_workflow_config(
        self,
        workflow_config_id: str,
        release_config_id: str,
        cron_schedule: str,
        time_zone: str = "UTC",
        included_tags: Optional[List[str]] = None,
        service_account: Optional[str] = None,
    ) -> Dict[str, Any]:
        invocation_config: Dict[str, Any] = {"transitiveDependenciesIncluded": True}
        if included_tags:
            invocation_config["includedTags"] = included_tags
        if service_account:
            invocation_config["serviceAccount"] = service_account
        body = {
            "releaseConfig": f"{self.repo_path}/releaseConfigs/{release_config_id}",
            "cronSchedule": cron_schedule,
            "timeZone": time_zone,
            "invocationConfig": invocation_config,
        }
        name = f"{self.repo_path}/workflowConfigs/{workflow_config_id}"
        try:
            return self._call(
                "POST",
                f"{self.repo_path}/workflowConfigs",
                params={"workflowConfigId": workflow_config_id},
                json=body,
            )
        except DataformApiError as exc:
            if exc.status != 409:
                raise
            mask = ",".join(body.keys())
            return self._call("PATCH", name, params={"updateMask": mask}, json=body)
