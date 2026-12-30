"""Host tests in "serve" mode.

Altium starts on a hidden desktop and stays up while this runner drives it over
HTTP, so each test exercises exactly what an agent client sees. A run refuses to
start while any Altium (X2.exe) is running, works only on disposable copies of
fixtures, and always ends the Altium process tree it launched.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_monkey_host.dialog_watchdog import DialogWatchdog
from agent_monkey_host.hidden_desktop import HiddenDesktopProcess, launch_on_hidden_desktop

EXTENSION_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = EXTENSION_ROOT / "tests" / "fixtures"
HOST_TEST_VARIABLE = "AGENT_MONKEY_HOST_TEST"

# Files Altium itself writes beside a project when it opens it; they hold no design data.
ALTIUM_SIDE_FILES = (".prjpcbstructure",)

# The self-closing dialog that host_test_modal opens; the watchdog expects it.
HOST_TEST_MODAL_CAPTION = "Agent Monkey host test"

MCP_VERSION = "2026-07-28"
TOOLS_JSON = EXTENSION_ROOT / "src" / "AgentMonkey.Core" / "Generated" / "tools.json"


def identity() -> dict[str, Any]:
    return json.loads((EXTENSION_ROOT / "identity.json").read_text(encoding="utf-8"))


def running_x2() -> list[int]:
    output = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq X2.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [int(row[1]) for row in csv.reader(io.StringIO(output)) if len(row) > 1 and row[0].lower() == "x2.exe"]


def request(
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: float = 3.0,
) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    all_headers = dict(headers or {})
    if data is not None:
        all_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=all_headers, method="GET" if data is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def data_directory() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / identity()["local_appdata_directory"]


def log_path() -> Path:
    return data_directory() / identity()["log_filename"]


def file_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# Evidence folders of this run's sessions. When every check passes, the disposable
# project copies in them are deleted; the results, responses and logs stay.
SESSION_FOLDERS: list[Path] = []
COPY_FOLDERS = ("project", "fixture")


def remove_copies() -> None:
    for folder in SESSION_FOLDERS:
        for name in COPY_FOLDERS:
            if (folder / name).is_dir():
                shutil.rmtree(folder / name)


class HostSession:
    """One hidden Altium serving Agent Monkey, plus the run's evidence folder."""

    def __init__(self, args: argparse.Namespace, test: str) -> None:
        ident = identity()
        self.port = int(ident["port"])
        self.base = f"http://127.0.0.1:{self.port}"
        self.version = ident["version"]
        self.x2 = Path(args.altium_root) / "X2.exe"
        self.timeout = float(args.timeout)
        if not self.x2.is_file():
            raise SystemExit(f"no X2.exe under {args.altium_root}")
        already = running_x2()
        if already:
            raise SystemExit(f"Altium is already running (PID {', '.join(map(str, already))}); close it before a host test.")
        try:
            status, _ = request(self.base + "/health", timeout=1.0)
            raise SystemExit(f"something already answers on {self.base} (HTTP {status}); stop it before a host test.")
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.out = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"{test}-{stamp}"
        self.out.mkdir(parents=True, exist_ok=False)
        SESSION_FOLDERS.append(self.out)
        self.log_offset = log_path().stat().st_size if log_path().exists() else 0
        self.checks: dict[str, bool] = {}
        self.result: dict[str, Any] = {
            "schema": "agent_monkey.host_test_result.a0",
            "test": test,
            "altium_root": str(Path(args.altium_root)),
            "started_at_utc": stamp,
            "checks": self.checks,
        }
        self.process: HiddenDesktopProcess | None = None
        self.watchdog: DialogWatchdog | None = None
        self.health: Any = None

    def check(self, name: str, passed: bool, detail: Any = None) -> bool:
        self.checks[name] = bool(passed)
        if not passed and detail is not None:
            self.result.setdefault("failures", {})[name] = detail
        return bool(passed)

    def launch(self, host_test: bool) -> bool:
        env = dict(os.environ)
        if host_test:
            env[HOST_TEST_VARIABLE] = "1"
        else:
            env.pop(HOST_TEST_VARIABLE, None)
        started = time.monotonic()
        self.process = launch_on_hidden_desktop([str(self.x2), "-SEmptyWorkspace"], env, current_directory=str(self.x2.parent))
        self.result["x2_pid"] = self.process.pid
        # Records every window on the hidden desktop and screenshots unexpected dialogs; never clicks
        # (with the narrow opt-in WM_CLOSE dismissal for Altium's "Update Available" startup nag).
        self.watchdog = DialogWatchdog(
            desktop_name=self.process.desktop_name,
            x2_pid=self.process.pid,
            output_directory=self.out / "windows",
            poll_seconds=0.5,
            expected_window_captions=frozenset({HOST_TEST_MODAL_CAPTION}),
            dismiss_startup_update_nags=True,
        )
        self.watchdog.start()
        while time.monotonic() - started < self.timeout:
            if self.process.poll() is not None:
                self.result["error"] = f"Altium exited with code {self.process.returncode} before serving"
                return False
            try:
                status, body = request(self.base + "/health")
                if status == 200:
                    self.health = body
                    break
            except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError):
                pass
            time.sleep(1.0)
        self.result["seconds_to_serve"] = round(time.monotonic() - started, 1)
        if self.health is None:
            self.result["error"] = f"no answer from {self.base}/health within {self.timeout} s"
            return False
        self.result["health"] = self.health
        self.check("serving_process_is_launched_altium", self.health.get("process_id") == self.process.pid)
        self.check("extension_version", self.health.get("extension_version") == self.version)
        if host_test:
            # The listener answers before Altium finishes starting; its UI thread can stay busy for a while.
            token = read_token()
            while time.monotonic() - started < self.timeout:
                status, body = request(f"{self.base}/api/v1/ops/get_session", {"Authorization": f"Bearer {token}"}, {}, 30.0)
                if status == 200:
                    break
                if body.get("code") not in ("altium_timeout", "altium_busy", "queue_full"):
                    break
                time.sleep(2.0)
            self.result["seconds_to_ui_ready"] = round(time.monotonic() - started, 1)
            if not self.check("ui_thread_ready", status == 200, body):
                return False
        return True

    def end(self, quit_cleanly: bool) -> None:
        """Ends Altium: through host_test_quit when asked, else (or on failure) by ending its job."""
        if self.process is None:
            return
        if quit_cleanly and self.process.poll() is None:
            token = read_token()
            status, _ = self.call("host_test_quit", {}, token)
            try:
                self.process.wait(timeout=90.0)
                self.check("clean_quit", status == 200)
            except Exception as error:  # noqa: BLE001 - any wait failure means the quit did not finish
                self.check("clean_quit", False, f"Altium did not exit after host_test_quit: {error}")
        if self.process.poll() is None:
            self.process.terminate()
        self.result["altium_exit_code"] = self.process.returncode
        if self.watchdog is not None:
            self.watchdog.stop_event.set()
            self.watchdog.join(timeout=10)
            self.result["dialogs"] = [record.to_json() for record in self.watchdog.records]
            if self.watchdog.dismissed_nags:
                self.result["dismissed_startup_nags"] = list(self.watchdog.dismissed_nags)
            if self.watchdog.error:
                self.result["dialog_watchdog_error"] = self.watchdog.error
        self.process.close()

    def call(
        self,
        operation: str,
        body: Any,
        token: str | None,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        retry_busy: bool = True,
    ) -> tuple[int, Any]:
        all_headers = dict(headers or {})
        if token is not None:
            all_headers["Authorization"] = f"Bearer {token}"
        status, response = request(f"{self.base}/api/v1/ops/{operation}", all_headers, body, timeout)
        for _ in range(3):
            nag_recent = (
                self.watchdog is not None
                and self.watchdog.dismiss_startup_update_nags
                and self.watchdog.last_nag_dismissed_monotonic > 0.0
                and (time.monotonic() - self.watchdog.last_nag_dismissed_monotonic) <= 3.0
            )
            if retry_busy and nag_recent and status == 503 and isinstance(response, dict) and response.get("code") == "altium_busy":
                time.sleep(1.2)
                status, response = request(f"{self.base}/api/v1/ops/{operation}", all_headers, body, timeout)
            else:
                break
        responses = self.out / "responses"
        responses.mkdir(exist_ok=True)
        count = len(list(responses.iterdir()))
        (responses / f"{count:02d}-{operation}.json").write_text(
            json.dumps({"request": body, "status": status, "response": response}, indent=2) + "\n", encoding="utf-8"
        )
        return status, response

    def mcp(
        self,
        method: str,
        params: dict[str, Any] | None,
        token: str | None,
        headers: dict[str, str] | None = None,
        request_id: Any = 1,
        timeout: float = 30.0,
    ) -> tuple[int, Any]:
        """Sends one MCP 2026-07-28 request with the headers and _meta a conforming client sends."""
        body_params = dict(params or {})
        body_params.setdefault(
            "_meta",
            {
                "io.modelcontextprotocol/protocolVersion": MCP_VERSION,
                "io.modelcontextprotocol/clientInfo": {"name": "agent-monkey-host-runner", "version": self.version},
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        )
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": body_params}
        if request_id is not None:
            message["id"] = request_id
        all_headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_VERSION,
            "Mcp-Method": method,
        }
        if method == "tools/call":
            all_headers["Mcp-Name"] = str(body_params.get("name", ""))
        if token is not None:
            all_headers["Authorization"] = f"Bearer {token}"
        all_headers.update(headers or {})
        status, response = request(self.base + "/mcp", all_headers, message, timeout)
        responses = self.out / "responses"
        responses.mkdir(exist_ok=True)
        count = len(list(responses.iterdir()))
        label = body_params.get("name", method).replace("/", "-")
        (responses / f"{count:02d}-mcp-{label}.json").write_text(
            json.dumps({"request": message, "headers": {k: v for k, v in all_headers.items() if k != "Authorization"}, "status": status, "response": response}, indent=2) + "\n",
            encoding="utf-8",
        )
        return status, response

    def finish(self) -> int:
        log = log_path()
        if log.exists():
            with log.open("rb") as stream:
                stream.seek(self.log_offset)
                (self.out / "agent-monkey.log").write_bytes(stream.read())
        passed = "error" not in self.result and bool(self.checks) and all(self.checks.values())
        self.result["passed"] = passed
        (self.out / "result.json").write_text(json.dumps(self.result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({key: value for key, value in self.result.items() if key != "health"}, indent=2))
        print(("PASS" if passed else "FAIL") + f": {self.out}")
        return 0 if passed else 1


def read_token() -> str:
    path = data_directory() / "token"
    if not path.is_file():
        raise SystemExit(f"no token at {path}; run install.ps1 first")
    return path.read_text(encoding="ascii").strip()


def run_smoke(args: argparse.Namespace) -> int:
    session = HostSession(args, "smoke")
    try:
        if session.launch(host_test=False):
            status, body = request(session.base + "/health", headers={"Origin": "http://evil.example"})
            session.check("browser_origin_refused", status == 403 and body.get("code") == "bad_origin")
            status, body = request(session.base + "/nope")
            session.check("unknown_route_404", status == 404 and body.get("code") == "not_found")
            status, body = session.call("host_test_quit", {}, read_token())
            session.check("quit_refused_outside_host_tests", status == 403 and body.get("code") == "not_host_test", body)
            if args.hold > 0:
                print(f"serving at {session.base}; holding Altium for {args.hold} s")
                time.sleep(args.hold)
    finally:
        session.end(quit_cleanly=False)
    return session.finish()


def run_panel(args: argparse.Namespace) -> int:
    """Opens the Agent Monkey panel and checks what it shows; saves a picture of it."""
    session = HostSession(args, "panel")
    try:
        if session.launch(host_test=True):
            token = read_token()
            status, body = session.call("host_test_panel_state", {}, token)
            session.check("panel_opens", status == 200, body)
            # Altium docks and lays out a newly shown panel after the call that showed it.
            time.sleep(2.0)
            image = session.out / "panel.png"
            status, body = session.call("host_test_panel_state", {"image_path": str(image)}, token)
            if session.check("panel_state_answers", status == 200, body):
                session.check("panel_visible", body.get("visible") is True, body)
                tabs = body.get("tabs") or []
                tabs_ok = (
                    len(tabs) == 5
                    and tabs[:4] == ["Terminal", "Reports", "Messages", "Status"]
                    and tabs[4] in ("Setup", "Setup!")
                )
                session.check("tabs_are_terminal_reports_messages_status_and_setup", tabs_ok, tabs)
                msg_status, msg_body = session.call("post_message", {
                    "level": "info",
                    "title": "Host panel smoke message",
                    "body": "Verifying Messages panel tab wiring.",
                    "source": "host-runner",
                }, token)
                session.check("post_message_succeeds", msg_status == 200 and msg_body.get("type") == "agent_monkey.post_message_result", msg_body)
                shown = {field["label"]: field["value"] for field in body.get("status", [])}
                session.check("status_says_serving", shown.get("Server") == "Serving", shown)
                session.check("status_mcp_endpoint", shown.get("MCP endpoint") == f"{session.base}/mcp", shown)
                session.check("status_version", shown.get("Version") == session.version, shown)
                session.check("status_altium_process", f"process {session.process.pid}" in shown.get("Altium", ""), shown)
                config = {field["label"]: field["value"] for field in body.get("config", [])}
                session.check("config_token_present", config.get("Token", "").startswith("Present"), config)
                session.check("panel_image_written", body.get("image_written") is True and image.is_file() and image.stat().st_size > 1000)
            log = log_path().read_bytes()[session.log_offset:].decode("utf-8", "replace") if log_path().exists() else ""
            problems = [line for line in log.splitlines() if "panel" in line and ("failed" in line or "could not" in line)]
            session.check("no_panel_errors_logged", not problems, problems)
    finally:
        session.end(quit_cleanly=True)
    return session.finish()


def same_path(left: str, right: Path) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(str(right)))


def run_read_tools(args: argparse.Namespace) -> int:
    session = HostSession(args, "read-tools")
    token = read_token()
    fixture = session.out / "fixture" / "simple_hierchical"
    shutil.copytree(FIXTURES / "simple_hierchical", fixture)
    before = file_hashes(fixture)
    project = fixture / "simple.PrjPCB"
    parent = fixture / "parent.SchDoc"
    child = fixture / "child.SchDoc"
    try:
        if session.launch(host_test=True):
            drive_read_tools(session, token, project, parent, child, fixture)
    finally:
        session.end(quit_cleanly=True)
    after = file_hashes(fixture)
    session.check("fixture_files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
    added = sorted(set(after) - set(before))
    session.result["files_altium_added"] = added
    session.check("only_altium_side_files_added", all(name.lower().endswith(ALTIUM_SIDE_FILES) for name in added), added)
    return session.finish()


def drive_read_tools(session: HostSession, token: str, project: Path, parent: Path, child: Path, fixture: Path) -> None:
    check = session.check
    call = session.call

    # Requests without the token, from a browser, or naming another host are refused.
    status, body = call("get_session", {}, None)
    check("no_token_refused", status == 401 and body.get("code") == "unauthorized", body)
    status, body = call("get_session", {}, "0" * 64)
    check("wrong_token_refused", status == 401, body)
    status, body = call("get_session", {}, token, {"Origin": "http://127.0.0.1:8770"})
    check("browser_origin_refused", status == 403 and body.get("code") == "bad_origin", body)
    status, body = call("get_session", {}, token, {"Host": "evil.example"})
    check("bad_host_refused", status == 403 and body.get("code") == "bad_host", body)

    status, body = call("get_session", {}, token)
    check("get_session", status == 200 and body.get("process_id") == session.health["process_id"], body)

    # Projects.
    status, body = call("open_project", {"project_path": str(project.with_name("missing.PrjPcb"))}, token)
    check("open_missing_project_404", status == 404 and body.get("code") == "file_not_found", body)
    status, body = call("open_project", {"project_path": "simple.PrjPCB"}, token)
    check("relative_path_refused", status == 400 and body.get("code") == "invalid_input", body)
    status, body = call("open_project", {"project_path": str(project)}, token, timeout=60.0)
    check("open_project", status == 200 and body.get("was_open") is False, body)
    status, body = call("open_project", {"project_path": str(project)}, token)
    check("open_project_again_reports_was_open", status == 200 and body.get("was_open") is True, body)
    status, body = call("focus_project", {"project_path": str(project)}, token, timeout=60.0)
    check("focus_project", status == 200 and body.get("project", {}).get("is_focused") is True, body)
    status, body = call("list_projects", {}, token)
    listed = [item for item in (body.get("projects", []) if status == 200 else []) if same_path(item["path"], project)]
    check("list_projects", len(listed) == 1 and listed[0]["is_focused"] and listed[0]["document_count"] >= 3, body)

    # Documents. Altium may add virtual documents with no file, such as Altium 26.5's ActiveBOM.VirtualBOM.
    status, body = call("list_project_documents", {"project_path": str(project)}, token)
    documents = body.get("documents", []) if status == 200 else []
    fixture_kinds = {document["name"]: document["kind"] for document in documents if (fixture / document["name"]).is_file()}
    check(
        "list_project_documents",
        fixture_kinds == {"test.SchLib": "SCHLIB", "parent.SchDoc": "SCH", "child.SchDoc": "SCH"}
        and len(listed) == 1
        and len(documents) == listed[0]["document_count"],
        body,
    )
    session.result["virtual_documents"] = [document["name"] for document in documents if document["name"] not in fixture_kinds]
    check("documents_saved_before", all(document["state"] == "saved" for document in documents), body)

    # Sheet queries.
    status, body = call("query_objects", {"document_path": str(parent)}, token)
    symbols = [item for item in body.get("objects", []) if item["kind"] == "sheet_symbol"] if status == 200 else []
    check("query_parent_sheet_symbols", any(item.get("file_name", "").lower() == "child.schdoc" for item in symbols), body)
    status, body = call("query_objects", {"document_path": str(parent), "filter": {"kinds": ["sheet_symbol"]}}, token)
    check("query_kind_filter", status == 200 and body["total"] > 0 and all(item["kind"] == "sheet_symbol" for item in body["objects"]), body)
    status, body = call("query_objects", {"document_path": str(child)}, token)
    child_objects = body.get("objects", []) if status == 200 else []
    components = [item for item in child_objects if item["kind"] == "component"]
    parameters = [item for item in child_objects if item["kind"] == "parameter"]
    check(
        "query_child_components",
        bool(components) and all(item.get("designator") for item in components)
        and all(any(p["parent"] == item["id"] for p in parameters) for item in components),
        body,
    )
    check("query_child_no_warnings", status == 200 and body.get("warnings") == [], body.get("warnings"))
    total = body.get("total", 0) if status == 200 else 0
    status, page = call("query_objects", {"document_path": str(child), "limit": 1}, token)
    check("query_paging_first", status == 200 and len(page["objects"]) == min(1, total) and page["has_more"] == (total > 1), page)
    status, page = call("query_objects", {"document_path": str(child), "offset": total}, token)
    check("query_paging_end", status == 200 and page["objects"] == [] and page["has_more"] is False, page)
    status, body = call("query_objects", {"document_path": str(fixture / "childA.SchDoc")}, token)
    check("document_outside_project_404", status == 404 and body.get("code") == "document_not_found", body)
    status, body = call("query_objects", {"document_path": str(fixture / "test.SchLib")}, token)
    check("library_is_queryable", status == 200 and body.get("document", {}).get("kind") == "schlib", body)

    # Show and selection.
    target = (components or child_objects or [{"id": ""}])[0]["id"]
    status, body = call("show_objects", {"document_path": str(child), "ids": [target, "NOT-AN-ID"]}, token, timeout=60.0)
    check("show_objects", status == 200 and body.get("shown") == [target] and body.get("not_found") == ["NOT-AN-ID"], body)
    status, body = call("get_selection", {"document_path": str(child)}, token)
    check("selection_has_shown", status == 200 and any(item["id"] == target for item in body.get("objects", [])), body)
    status, body = call("get_selection", {}, token)
    check("selection_defaults_to_current_sheet", status == 200 and same_path(body.get("document", {}).get("path", ""), child), body)
    status, body = call("get_session", {}, token)
    check("session_current_document", status == 200 and same_path(body.get("current_document_path", ""), child), body)
    status, body = call("list_project_documents", {"project_path": str(project)}, token)
    check(
        "documents_saved_after",
        status == 200 and all(document["state"] == "saved" for document in body["documents"]),
        body,
    )

    # While a modal dialog is open, the listener answers and queued work is refused.
    status, body = call("host_test_modal", {"seconds": 6}, token)
    check("modal_opened", status == 200, body)
    time.sleep(2.0)
    status, body = request(session.base + "/health")
    check("health_answers_during_modal", status == 200, body)
    status, body = call("get_session", {}, token, retry_busy=False)
    check("busy_during_modal", status == 503 and body.get("code") == "altium_busy", body)
    time.sleep(6.0)
    status, body = call("get_session", {}, token)
    check("works_after_modal", status == 200, body)


def run_mcp(args: argparse.Namespace) -> int:
    session = HostSession(args, "mcp")
    token = read_token()
    fixture = session.out / "fixture" / "simple_hierchical"
    shutil.copytree(FIXTURES / "simple_hierchical", fixture)
    before = file_hashes(fixture)
    project = fixture / "simple.PrjPCB"
    child = fixture / "child.SchDoc"
    try:
        if session.launch(host_test=True):
            drive_mcp(session, token, project, child, fixture)
            if args.clients:
                drive_clients(session, token, project, child)
    finally:
        # The clients' edits leave a sheet modified, and a clean quit would then ask to save it.
        session.end(quit_cleanly=not args.clients)
    after = file_hashes(fixture)
    session.check("fixture_files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
    added = sorted(set(after) - set(before))
    session.check("only_altium_side_files_added", all(name.lower().endswith(ALTIUM_SIDE_FILES) for name in added), added)
    return session.finish()


def tool_result(status: int, body: Any) -> tuple[bool, Any]:
    """Returns (succeeded, structured content) for a tools/call response, or (False, the error)."""
    result = body.get("result") if status == 200 and isinstance(body, dict) else None
    if not isinstance(result, dict) or result.get("resultType") != "complete":
        return False, body
    text = (result.get("content") or [{}])[0].get("text", "")
    if result.get("isError"):
        return False, json.loads(text) if text else result
    structured = result.get("structuredContent")
    return json.loads(text) == structured, structured


def drive_mcp(session: HostSession, token: str, project: Path, child: Path, fixture: Path) -> None:
    check = session.check
    mcp = session.mcp

    # Transport: POST only, the token, a supported protocol version, headers that match the body.
    status, body = request(session.base + "/mcp", {"Authorization": f"Bearer {token}"})
    check("mcp_get_405", status == 405, body)
    status, body = mcp("server/discover", None, None)
    check("mcp_no_token_401", status == 401, body)
    status, body = mcp("server/discover", None, token)
    result = body.get("result", {}) if status == 200 else {}
    server_info = result.get("_meta", {}).get("io.modelcontextprotocol/serverInfo", {})
    check(
        "mcp_discover",
        result.get("supportedVersions") == [MCP_VERSION] and "tools" in result.get("capabilities", {}) and server_info.get("version") == session.version,
        body,
    )
    # The initialization-based flow that Codex 0.167 uses by default: initialize, then the negotiated version in a header.
    legacy_headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream, application/json"}
    legacy = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "legacy", "version": "1"}}
    status, body = request(session.base + "/mcp", legacy_headers, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": legacy})
    result = body.get("result", {}) if status == 200 and isinstance(body, dict) else {}
    check("mcp_legacy_initialize", result.get("protocolVersion") == "2025-06-18" and "tools" in result.get("capabilities", {}), body)
    legacy_headers["MCP-Protocol-Version"] = "2025-06-18"
    status, body = request(session.base + "/mcp", legacy_headers, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    check("mcp_legacy_initialized_accepted", status == 202, body)
    status, body = request(
        session.base + "/mcp",
        legacy_headers,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_session", "arguments": {}}},
        timeout=30.0,
    )
    result = body.get("result", {}) if status == 200 and isinstance(body, dict) else {}
    check("mcp_legacy_tool_call", result.get("isError") is False and result.get("structuredContent", {}).get("type") == "agent_monkey.session", body)
    # Older 2025-03-26 Streamable HTTP clients omit MCP-Protocol-Version after initialize.
    headerless = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    status, body = request(
        session.base + "/mcp",
        headerless,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_session", "arguments": {}}},
        timeout=30.0,
    )
    result = body.get("result", {}) if status == 200 and isinstance(body, dict) else {}
    check("mcp_legacy_2025_03_26_headerless", result.get("isError") is False and result.get("structuredContent", {}).get("type") == "agent_monkey.session", body)
    status, body = mcp("subscriptions/listen", {}, token)
    check("mcp_unknown_method_404", status == 404 and body.get("error", {}).get("code") == -32601, body)
    status, body = mcp("tools/list", {}, token, headers={"Mcp-Method": "tools/call"})
    check("mcp_header_mismatch_400", status == 400 and body.get("error", {}).get("code") == -32020, body)
    status, body = mcp("tools/list", {}, token)
    tools = body.get("result", {}).get("tools") if status == 200 else None
    expected = json.loads(TOOLS_JSON.read_text(encoding="utf-8"))["tools"]
    check("mcp_tools_list_is_generated_list", tools == expected, [tool.get("name") for tool in tools or []])

    def call_tool(name: str, arguments: dict[str, Any], timeout: float = 30.0) -> tuple[bool, Any]:
        status, body = mcp("tools/call", {"name": name, "arguments": arguments}, token, timeout=timeout)
        return tool_result(status, body)

    # Every tool against the live session.
    ok, value = call_tool("get_session", {})
    check("mcp_get_session", ok and value.get("process_id") == session.health["process_id"], value)
    ok, value = call_tool("open_project", {"project_path": str(project)}, 60.0)
    check("mcp_open_project", ok and same_path(value["project"]["path"], project), value)
    ok, value = call_tool("focus_project", {"project_path": str(project)}, 60.0)
    check("mcp_focus_project", ok and value["project"]["is_focused"] is True, value)
    ok, value = call_tool("list_projects", {})
    check("mcp_list_projects", ok and any(same_path(item["path"], project) for item in value["projects"]), value)
    ok, value = call_tool("list_project_documents", {"project_path": str(project)})
    check("mcp_list_project_documents", ok and {"parent.SchDoc", "child.SchDoc", "test.SchLib"} <= {item["name"] for item in value["documents"]}, value)
    status, api = session.call("list_project_documents", {"project_path": str(project)}, token)
    check("mcp_matches_json_api", ok and status == 200 and api == value, api)
    ok, value = call_tool("query_objects", {"document_path": str(child), "filter": {"kinds": ["component"]}})
    components = value.get("objects", []) if ok else []
    check("mcp_query_objects", ok and bool(components) and all(item["kind"] == "component" for item in components), value)
    target = components[0]["id"] if components else ""
    ok, value = call_tool("show_objects", {"document_path": str(child), "ids": [target]}, 60.0)
    check("mcp_show_objects", ok and value.get("shown") == [target], value)
    ok, value = call_tool("get_selection", {"document_path": str(child)})
    check("mcp_get_selection", ok and any(item["id"] == target for item in value.get("objects", [])), value)
    ok, value = call_tool("review_live_design", {"project_path": str(project)}, 150.0)
    check("mcp_review_live_design", ok and value.get("type") == "agent_monkey.live_review" and value.get("include_sections") == ["violations"], value)
    ok, value = call_tool("get_netlist", {"project_path": str(project), "pin_names": True}, 150.0)
    check(
        "mcp_get_netlist",
        ok and value.get("type") == "agent_monkey.netlist" and value["compiled"] and bool(value["components"]) and bool(value["nets"]),
        value,
    )
    # The edit tools, as dry runs: the fixture copy must stay unchanged.
    comment = components[0].get("comment", "") if components else ""
    change = {"id": target, "set": {"comment": comment + " (dry run)"}, "expect": {"comment": comment}}
    ok, value = call_tool("update_objects", {"document_path": str(child), "changes": [change], "dry_run": True})
    check("mcp_update_objects_dry_run", ok and value["dry_run"] is True and value["updated"][0].get("comment") == comment and not value["document_modified"], value)
    note = {"kind": "note", "corner1": {"x": 1000, "y": 2000}, "corner2": {"x": 2500, "y": 2500}, "text": "dry run"}
    ok, value = call_tool("create_objects", {"document_path": str(child), "objects": [note], "dry_run": True})
    check("mcp_create_objects_dry_run", ok and value["dry_run"] is True and value["created"][0]["id"] == "" and not value["document_modified"], value)
    ok, value = call_tool("delete_objects", {"document_path": str(child), "ids": ["NOT-AN-ID"], "dry_run": True})
    check("mcp_delete_objects_unknown_refused", not ok and isinstance(value, dict) and value.get("code") == "changes_refused", value)
    ok, value = call_tool("create_document", {"project_path": str(project), "file_name": "Notes.SchDoc", "dry_run": True})
    check("mcp_create_document_dry_run", ok and value["dry_run"] is True and not value["project_modified"] and not (fixture / "Notes.SchDoc").exists(), value)
    # Problems the agent can act on come back as tool results, not protocol errors.
    ok, value = call_tool("query_objects", {"document_path": str(fixture / "childA.SchDoc")})
    check("mcp_tool_error_is_a_result", not ok and isinstance(value, dict) and value.get("code") == "document_not_found", value)
    ok, value = call_tool("open_project", {"path": str(project)})
    check("mcp_unknown_argument_refused", not ok and isinstance(value, dict) and value.get("code") == "invalid_input", value)
    status, body = mcp("tools/call", {"name": "host_test_quit", "arguments": {}}, token)
    check("mcp_transport_only_is_not_a_tool", status == 200 and body.get("error", {}).get("code") == -32602, body)


CLIENT_TOOLS = (
    "get_session",
    "list_projects",
    "open_project",
    "focus_project",
    "list_project_documents",
    "query_objects",
    "show_objects",
    "get_selection",
    "review_live_design",
    "get_netlist",
    "update_objects",
    "create_objects",
    "delete_objects",
    "create_document",
)


def client_prompt(project: Path, child: Path) -> str:
    return (
        "You are checking the agent-monkey MCP server. Use only its tools; do not use a shell or files. "
        "Call each of these tools once, in this order, and carry on after any error:\n"
        "1. get_session\n"
        "2. list_projects\n"
        f"3. open_project with project_path {project}\n"
        f"4. focus_project with project_path {project}\n"
        f"5. list_project_documents with project_path {project}\n"
        f'6. query_objects with document_path {child} and filter {{"kinds": ["component"]}}\n'
        f"7. show_objects with document_path {child} and ids holding the id of the first component from step 6\n"
        f"8. get_selection with document_path {child}\n"
        f"9. review_live_design with project_path {project}\n"
        f"10. get_netlist with project_path {project}\n"
        f"11. update_objects with document_path {child} and one change: the id of the first component from step 6, "
        'set {"comment": "Checked by an agent"} and expect {"comment": its comment as step 6 returned it}\n'
        f"12. create_objects with document_path {child} and one object: kind note, corner1 x 1000 y 2000, "
        'corner2 x 3000 y 2500, text "Checked by an agent"\n'
        f"13. delete_objects with document_path {child} and ids holding the id step 12 returned\n"
        f'14. create_document with project_path {project}, file_name "Agent notes.SchDoc" and dry_run true\n'
        "Then reply with one line per tool: its name, then ok or failed."
    )

def run_client(session: HostSession, name: str, command: list[str], env: dict[str, str], workdir: Path) -> str:
    started = time.monotonic()
    completed = subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=workdir, timeout=900
    )
    clients = session.out / "clients"
    clients.mkdir(exist_ok=True)
    (clients / f"{name}.jsonl").write_text(completed.stdout, encoding="utf-8")
    if completed.stderr:
        (clients / f"{name}.stderr.txt").write_text(completed.stderr, encoding="utf-8")
    session.result.setdefault("clients", {})[name] = {"exit_code": completed.returncode, "seconds": round(time.monotonic() - started, 1)}
    return completed.stdout


def json_lines(text: str) -> list[dict[str, Any]]:
    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def claude_tool_calls(events: list[dict[str, Any]]) -> tuple[dict[str, bool], str]:
    """Maps each agent-monkey tool Claude Code called to whether a call succeeded; also the server's status."""
    prefix = "mcp__agent-monkey__"
    names: dict[str, str] = {}
    succeeded: dict[str, bool] = {}
    status = ""
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            status = next((server.get("status", "") for server in event.get("mcp_servers", []) if server.get("name") == "agent-monkey"), "")
        for item in (event.get("message") or {}).get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use" and str(item.get("name", "")).startswith(prefix):
                names[item["id"]] = item["name"][len(prefix):]
                succeeded.setdefault(names[item["id"]], False)
            elif item.get("type") == "tool_result" and item.get("tool_use_id") in names and not item.get("is_error"):
                succeeded[names[item["tool_use_id"]]] = True
    return succeeded, status


def codex_tool_calls(events: list[dict[str, Any]]) -> dict[str, bool]:
    """Maps each agent-monkey tool Codex called to whether a call succeeded."""
    succeeded: dict[str, bool] = {}
    for event in events:
        item = event.get("item") or {}
        if event.get("type") != "item.completed" or item.get("type") != "mcp_tool_call" or item.get("server") != "agent-monkey":
            continue
        result = item.get("result") or {}
        ok = item.get("status") == "completed" and not item.get("error") and not result.get("isError", result.get("is_error", False))
        succeeded[item.get("tool", "")] = succeeded.get(item.get("tool", ""), False) or ok
    return succeeded


def agy_tool_calls(events: list[dict[str, Any]]) -> dict[str, bool]:
    """Maps each agent-monkey tool Google Antigravity (agy) called to whether a call succeeded."""
    succeeded: dict[str, bool] = {}
    for event in events:
        if event.get("event") != "step_update":
            continue
        update = event.get("step_update") or {}
        if update.get("step_type") != "tool" or update.get("tool_name") != "call_mcp_tool":
            continue
        info = update.get("tool_info") or {}
        params = info.get("parameters") or {}
        if params.get("ServerName") != "agent-monkey":
            continue
        tool = str(params.get("ToolName") or "")
        if not tool:
            continue
        succeeded.setdefault(tool, False)
        if update.get("state") == "DONE" and not info.get("error"):
            succeeded[tool] = True
    return succeeded


def drive_clients(session: HostSession, token: str, project: Path, child: Path) -> None:
    """Claude Code, Codex, and Antigravity (agy), as registered by setup-clients.ps1, call every tool."""
    prompt = client_prompt(project, child)
    workdir = Path(tempfile.mkdtemp(prefix="agent-monkey-client-"))
    try:
        claude = shutil.which("claude")
        if claude is None:
            session.check("claude_code_installed", False, "claude is not on PATH")
        else:
            env = dict(os.environ)
            listing = subprocess.run(
                [claude, "mcp", "get", "agent-monkey"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=env, cwd=workdir,
            )
            # The listing prints the Authorization header; never keep the token in evidence.
            shown = "\n".join(line for line in listing.stdout.splitlines() if "bearer" not in line.lower()).strip()
            session.result.setdefault("client_registration", {})["claude"] = shown
            session.check("claude_code_registered_and_connected", listing.returncode == 0 and "connected" in shown.lower(), shown)
            output = run_client(
                session,
                "claude",
                [claude, "-p", prompt, "--output-format", "stream-json", "--verbose", "--allowedTools", "mcp__agent-monkey", "--no-session-persistence"],
                env,
                workdir,
            )
            calls, status = claude_tool_calls(json_lines(output))
            session.result["clients"]["claude"]["tools"] = calls
            session.check("claude_code_connected", status == "connected", status)
            session.check("claude_code_called_every_tool", all(calls.get(tool) for tool in CLIENT_TOOLS), calls)

        codex = shutil.which("codex")
        if codex is None:
            session.check("codex_installed", False, "codex is not on PATH")
        else:
            env = dict(os.environ)
            env["AGENT_MONKEY_TOKEN"] = token  # what setup-clients.ps1 persists for the user
            # codex exec cannot ask the user, so it refuses MCP calls that need approval. Approve this
            # server for this run only, as --allowedTools does for Claude Code; the user's config is unchanged.
            approve = 'mcp_servers.agent-monkey.default_tools_approval_mode="approve"'
            command = [codex, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "-c", approve, "-C", str(workdir), prompt]
            output = run_client(session, "codex", command, env, workdir)
            calls = codex_tool_calls(json_lines(output))
            session.result["clients"]["codex"]["tools"] = calls
            session.check("codex_called_every_tool", all(calls.get(tool) for tool in CLIENT_TOOLS), calls)

        agy = shutil.which("agy")
        if agy is not None:
            env = dict(os.environ)
            listing = subprocess.run(
                [agy, "mcp", "list"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, env=env, cwd=workdir,
            )
            shown = "\n".join(line for line in listing.stdout.splitlines() if "bearer" not in line.lower()).strip()
            session.result.setdefault("client_registration", {})["agy"] = shown
            session.check("agy_registered", listing.returncode == 0 and "agent-monkey" in shown, shown)
            command = [agy, "-p", prompt, "--output-format", "stream-json", "--dangerously-skip-permissions", "--print-timeout", "240s"]
            output = run_client(session, "agy", command, env, workdir)
            calls = agy_tool_calls(json_lines(output))
            session.result["clients"]["agy"]["tools"] = calls
            session.check("agy_called_every_tool", all(calls.get(tool) for tool in CLIENT_TOOLS), calls)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


COMPILE_STRATEGIES = (
    "dm_compile",
    "compile_ex_all",
    "main_compile_smart",
    "main_compile_all",
    "project_or_document",
    "load_all_dm_compile",
    "load_scrap_project_or_document",
    "crossrefs_project_or_document",
    "load_scrap_crossrefs",
)

# The public fixtures and their project files.
FIXTURE_PROJECTS = {
    "simple_hierchical": "simple.PrjPCB",
    "m2_emmc": "m2_emmc.PrjPcb",
    "rt_super_c1": "RT_SUPER_C1.PrjPcb",
    "hydroscope": "Hydroscope.PrjPcb",
}


def project_source(spec: str) -> tuple[str, Path, str]:
    """A fixture name, or the path of a .PrjPcb whose folder is copied; returns (label, folder, project file name)."""
    if spec in FIXTURE_PROJECTS:
        return spec, FIXTURES / spec, FIXTURE_PROJECTS[spec]
    path = Path(spec)
    if not path.is_file() or not path.suffix.lower().startswith(".prj"):
        raise SystemExit(f"{spec} is neither a fixture ({', '.join(FIXTURE_PROJECTS)}) nor a project file")
    return "project", path.parent, path.name


def changed_documents(result: dict[str, Any]) -> list[str]:
    return [
        Path(document["path"]).name
        for document in result.get("documents", [])
        if (document["modified_after"] and not document["modified_before"])
        or (document["object_count_before"] >= 0 and document["object_count_after"] != document["object_count_before"])
    ]


def run_compile_probe(args: argparse.Namespace) -> int:
    """Each strategy on each project, in a fresh Altium, so no strategy sees another's compiled state."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"compile-probe-{stamp}"
    token = read_token()
    strategies = args.strategies.split(",") if args.strategies else list(COMPILE_STRATEGIES)
    rows: list[dict[str, Any]] = []
    failed = False
    for spec in args.projects.split(","):
        label, folder, project_name = project_source(spec)
        for strategy in strategies:
            run_args = argparse.Namespace(**vars(args))
            run_args.out = str(root / f"{label}-{strategy}")
            session = HostSession(run_args, "compile-probe")
            copy = session.out / "project" / folder.name
            shutil.copytree(folder, copy, ignore=shutil.ignore_patterns("*.PrjPcbStructure", ".git", "History", "__Previews", "Project Logs for *", "output"))
            before = file_hashes(copy)
            project = copy / project_name
            row: dict[str, Any] = {"project": label, "strategy": strategy}
            try:
                if session.launch(host_test=True):
                    status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=120.0)
                    session.check("open_project", status == 200, body)
                    status, body = session.call("host_test_compile_probe", {"project_path": str(project), "strategy": strategy}, token, timeout=300.0)
                    session.check("probe_answered", status == 200, body)
                    if status == 200:
                        session.result["probe"] = body
                        row.update(
                            compiled=body["compiled"],
                            seconds=body["seconds"],
                            logical=body["logical_document_count"],
                            physical=body["physical_document_count"],
                            components=body["flattened_component_count"],
                            nets=body["flattened_net_count"],
                            sheet_symbols=body["flattened_sheet_symbol_count"],
                            child_links=body["child_sheet_link_count"],
                            violations=body["violation_count"],
                            changed=changed_documents(body),
                            project_modified=body["project_modified_after"] and not body["project_modified_before"],
                            warnings=len(body["warnings"]),
                        )
            finally:
                session.end(quit_cleanly=True)
            after = file_hashes(copy)
            session.check("files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
            row["passed"] = session.finish() == 0
            failed |= not row["passed"]
            rows.append(row)
    (root / "summary.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    columns = ("project", "strategy", "compiled", "logical", "physical", "components", "nets", "sheet_symbols", "child_links", "violations", "changed", "project_modified", "seconds")
    print("\t".join(columns))
    for row in rows:
        print("\t".join(str(row.get(column, "")) for column in columns))
    print(f"summary: {root / 'summary.json'}")
    return 1 if failed else 0


ALL_REVIEW_SECTIONS = ["violations", "physical_documents", "components", "sheet_symbols", "nets", "net_items"]


def copy_project(session: HostSession, folder: Path) -> Path:
    copy = session.out / "project" / folder.name
    shutil.copytree(folder, copy, ignore=shutil.ignore_patterns("*.PrjPcbStructure", ".git", "History", "__Previews", "Project Logs for *", "output"))
    return copy


def check_review(session: HostSession, name: str, status: int, body: Any) -> bool:
    """A full review succeeded, expanded the hierarchy, and lists what its summary counts."""
    if not session.check(f"{name}_answered", status == 200, body):
        return False
    summary = body["summary"]
    compile_block = body["compile"]
    session.check(f"{name}_compiled", compile_block["success"] and not compile_block["suspect_physical_hierarchy_unexpanded"], compile_block)
    session.check(
        f"{name}_rows_match_summary",
        len(body["components"]) == summary["flattened_component_count"]
        and len(body["nets"]) == summary["flattened_net_count"]
        and len(body["sheet_symbols"]) == summary["flattened_sheet_symbol_count"]
        and len(body["physical_documents"]) == summary["physical_document_count"],
        summary,
    )
    session.check(f"{name}_no_warnings", body["warnings"] == [], body["warnings"])
    rows = body["components"] + body["nets"] + body["physical_documents"] + body["sheet_symbols"] + body["violations"]
    errors = [row["errors"] for row in rows if row["errors"]]
    session.check(f"{name}_no_row_errors", not errors, errors[:5])
    return True


def run_review(args: argparse.Namespace) -> int:
    session = HostSession(args, "review")
    token = read_token()
    reviews = session.out / "reviews"
    reviews.mkdir()
    copies: list[tuple[str, Path, dict[str, str]]] = []
    try:
        if session.launch(host_test=True):
            for spec in args.projects.split(","):
                label, folder, project_name = project_source(spec)
                copy = copy_project(session, folder)
                copies.append((label, copy, file_hashes(copy)))
                project = copy / project_name
                status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
                if not session.check(f"{label}_open", status == 200, body):
                    continue
                status, body = session.call("review_live_design", {"project_path": str(project)}, token, timeout=150.0)
                session.check(
                    f"{label}_default_is_violations_only",
                    status == 200
                    and body["include_sections"] == ["violations"]
                    and not (body["components"] or body["nets"] or body["physical_documents"] or body["sheet_symbols"]),
                    body if status != 200 else body["include_sections"],
                )
                status, body = session.call("review_live_design", {"project_path": str(project), "sections": ALL_REVIEW_SECTIONS}, token, timeout=150.0)
                if check_review(session, f"{label}_review", status, body):
                    (reviews / f"{label}.json").write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
                    session.result.setdefault("reviews", {})[label] = {
                        "components": len(body["components"]),
                        "nets": len(body["nets"]),
                        "physical_documents": len(body["physical_documents"]),
                        "violations": len(body["violations"]),
                        "project": str(project),
                    }
                status, body = session.call("list_project_documents", {"project_path": str(project)}, token)
                session.check(f"{label}_documents_saved_after", status == 200 and all(item["state"] == "saved" for item in body["documents"]), body)
    finally:
        # Altium marks some projects (rt_super_c1) modified as soon as it opens them, before any
        # compile, so a clean quit would ask to save; the other host tests cover the clean quit.
        session.end(quit_cleanly=False)
    for label, copy, before in copies:
        after = file_hashes(copy)
        session.check(f"{label}_files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
    return session.finish()


def sheet_components(session: HostSession, token: str, project: Path) -> dict[str, dict[str, Any]]:
    """Every placed component of the project's schematics, by designator, as query_objects shows it, with its parameters."""
    status, body = session.call("list_project_documents", {"project_path": str(project)}, token)
    found: dict[str, dict[str, Any]] = {}
    for document in body.get("documents", []) if status == 200 else []:
        if document["kind"] != "SCH":
            continue
        rows: list[dict[str, Any]] = []
        while True:
            status, page = session.call(
                "query_objects",
                {"document_path": document["path"], "filter": {"kinds": ["component", "parameter"]}, "offset": len(rows), "limit": 500},
                token,
                timeout=60.0,
            )
            if status != 200:
                break
            rows.extend(page["objects"])
            if not page["has_more"] or not page["objects"]:
                break
        for item in rows:
            if item["kind"] == "component":
                item["parameters"] = [p for p in rows if p["kind"] == "parameter" and p["parent"] == item["id"]]
                found.setdefault(item["designator"], item)
    return found


def drive_netlist(session: HostSession, token: str, label: str, project: Path) -> None:
    status, review = session.call(
        "review_live_design", {"project_path": str(project), "sections": ["components", "nets", "net_items"]}, token, timeout=150.0
    )
    if not session.check(f"{label}_review_answered", status == 200, review):
        return
    status, netlist = session.call("get_netlist", {"project_path": str(project)}, token, timeout=150.0)
    if not session.check(f"{label}_netlist_answered", status == 200 and netlist["compiled"], netlist):
        return
    session.check(f"{label}_no_warnings", netlist["warnings"] == [], netlist["warnings"])
    session.check(f"{label}_no_parameters_unless_asked", all("parameters" not in item for item in netlist["components"]))

    # The same design as the full review: counts, components and every net's pins.
    review_pins = {net["name"]: sorted(f"{pin['physical_part_designator']}.{pin['pin_number']}" for pin in net["pins"]) for net in review["nets"]}
    netlist_pins = {net["name"]: sorted(net["pins"]) for net in netlist["nets"]}
    summary = netlist["summary"]
    session.check(
        f"{label}_summary_matches_review",
        summary["component_count"] == len(review["components"])
        and summary["net_count"] == len(review["nets"])
        and summary["pin_count"] == sum(len(pins) for pins in review_pins.values()),
        {"netlist": summary, "review": [len(review["components"]), len(review["nets"])]},
    )
    session.check(f"{label}_nets_match_review", netlist_pins == review_pins, sorted(set(netlist_pins) ^ set(review_pins))[:10])
    review_parts = {item["physical_designator"]: (item["library_reference"], item["footprint"]) for item in review["components"]}
    netlist_parts = {item["designator"]: (item["library_reference"], item["footprint"]) for item in netlist["components"]}
    session.check(f"{label}_components_match_review", netlist_parts == review_parts, sorted(set(netlist_parts) ^ set(review_parts))[:10])
    designators = set(netlist_parts)
    loose = sorted({pin.split(".")[0] for pins in netlist_pins.values() for pin in pins} - designators)
    session.check(f"{label}_every_pin_names_a_component", not loose, loose[:10])

    # Comments and parameters as the sheets show them; "=Name" shows that parameter's value.
    placed = sheet_components(session, token, project)

    def shown(raw: str, values: dict[str, str]) -> str:
        return values.get(raw[1:].strip().lower(), raw) if raw.startswith("=") else raw

    wanted = summary["parameter_names"][:3]
    mismatched = []
    for item in netlist["components"]:
        sheet = placed.get(item["designator"])
        if sheet is None:
            continue  # a channel copy (R1_2) has no designator of its own on a sheet
        values = {parameter["name"].lower(): parameter["value"] for parameter in sheet["parameters"]}
        if item["comment"] != shown(sheet["comment"], values):
            mismatched.append((item["designator"], item["comment"], sheet["comment"]))
    session.check(f"{label}_comments_match_sheets", not mismatched, mismatched[:5])
    if wanted:
        status, chosen = session.call("get_netlist", {"project_path": str(project), "parameters": wanted}, token, timeout=150.0)
        wrong = []
        for item in chosen.get("components", []) if status == 200 else []:
            sheet = placed.get(item["designator"])
            values = {parameter["name"].lower(): parameter["value"] for parameter in sheet["parameters"]} if sheet else {}
            for name, value in item["parameters"].items():
                if name.lower() not in {want.lower() for want in wanted} or (sheet and shown(values.get(name.lower(), value), values) != value):
                    wrong.append((item["designator"], name, value))
        session.check(
            f"{label}_requested_parameters",
            status == 200 and not wrong and all("parameters" in item for item in chosen["components"]) and any(item["parameters"] for item in chosen["components"]),
            wrong[:5] or chosen,
        )

    # Compact: a small fraction of the full review.
    compact = len(json.dumps(netlist, separators=(",", ":")))
    full = len(json.dumps(review, separators=(",", ":")))
    session.result.setdefault("netlist_bytes", {})[label] = {"netlist": compact, "review_components_nets_items": full}
    session.check(f"{label}_compact", compact <= 64 * 1024 and compact * 10 <= full, {"netlist": compact, "review": full})

    # Filters and pin names.
    busy = max(netlist["nets"], key=lambda net: len(net["pins"]), default=None)
    if busy and busy["pins"]:
        status, one = session.call("get_netlist", {"project_path": str(project), "nets": [busy["name"].lower()], "pin_names": True}, token, timeout=150.0)
        on_net = {pin.split(".")[0] for pin in busy["pins"]}
        session.check(
            f"{label}_net_filter",
            status == 200
            and [net["name"] for net in one["nets"]] == [busy["name"]]
            and {item["designator"] for item in one["components"]} == on_net
            and len(one["nets"][0]["pins"]) == len(busy["pins"])
            and all(pin.split(" ")[0] in busy["pins"] for pin in one["nets"][0]["pins"])
            and any(" " in pin for pin in one["nets"][0]["pins"]),
            one,
        )
        part = sorted(on_net)[0]
        status, around = session.call("get_netlist", {"project_path": str(project), "designators": [part]}, token, timeout=150.0)
        session.check(
            f"{label}_designator_filter",
            status == 200
            and around["nets"]
            and all(any(pin.split(".")[0] == part for pin in net["pins"]) for net in around["nets"])
            and part in {item["designator"] for item in around["components"]}
            and len(around["nets"]) == sum(1 for net in netlist["nets"] if any(pin.split(".")[0] == part for pin in net["pins"])),
            around,
        )
    status, missing = session.call("get_netlist", {"project_path": str(project), "nets": ["NO_SUCH_NET_X"]}, token, timeout=150.0)
    session.check(
        f"{label}_unknown_net_warns",
        status == 200 and not missing["nets"] and not missing["components"] and "no net named NO_SUCH_NET_X" in missing["warnings"],
        missing,
    )


def run_netlist(args: argparse.Namespace) -> int:
    session = HostSession(args, "netlist")
    token = read_token()
    copies: list[tuple[str, Path, dict[str, str]]] = []
    try:
        if session.launch(host_test=True):
            for spec in args.projects.split(","):
                label, folder, project_name = project_source(spec)
                copy = copy_project(session, folder)
                copies.append((label, copy, file_hashes(copy)))
                project = copy / project_name
                status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
                if session.check(f"{label}_open", status == 200, body):
                    drive_netlist(session, token, label, project)
    finally:
        # As in review: some projects are marked modified on open, so a clean quit would ask to save.
        session.end(quit_cleanly=False)
    for label, copy, before in copies:
        after = file_hashes(copy)
        session.check(f"{label}_files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
    return session.finish()


def rename_label_unsaved(session: HostSession, token: str, sheet_path: Path, project: Path) -> tuple[str, str] | None:
    """Renames every net label with one text, in memory only; returns (old text, new text)."""
    status, body = session.call("query_objects", {"document_path": str(sheet_path), "filter": {"kinds": ["net_label"]}, "limit": 500}, token)
    labels = body.get("objects", []) if status == 200 else []
    if not session.check("net_label_found", bool(labels), body):
        return None
    # Every label with the text, so the net cannot keep its old name through another label.
    text = labels[0]["text"]
    renamed = f"{text}_UNSAVED"
    for item in (item for item in labels if item["text"] == text):
        status, body = session.call("host_test_rename_net_label", {"document_path": str(sheet_path), "unique_id": item["id"], "text": renamed}, token)
        session.check(f"renamed_in_memory_{item['id']}", status == 200, body)
    status, body = session.call("query_objects", {"document_path": str(sheet_path), "filter": {"kinds": ["net_label"]}, "limit": 500}, token)
    texts_now = sorted(item["text"] for item in body.get("objects", [])) if status == 200 else []
    session.check("sheet_shows_new_text", renamed in texts_now and text not in texts_now, texts_now)
    status, body = session.call("list_project_documents", {"project_path": str(project)}, token)
    states = {document["name"]: document["state"] for document in body.get("documents", [])}
    session.check("sheet_reported_modified", states.get(sheet_path.name) == "modified", states)
    return text, renamed


def run_unsaved_edit(args: argparse.Namespace) -> int:
    """Whether a compile sees an edit that is only in memory: rename a net's labels, leave them unsaved, compile.

    "review" checks review_live_design; any other name runs that compile strategy through the probe.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"unsaved-edit-{stamp}"
    token = read_token()
    rows: list[dict[str, Any]] = []
    failed = False
    for strategy in (args.strategies.split(",") if args.strategies else ["review"]):
        run_args = argparse.Namespace(**vars(args))
        run_args.out = str(root / strategy)
        session = HostSession(run_args, "unsaved-edit")
        copy = copy_project(session, FIXTURES / "m2_emmc")
        before = file_hashes(copy)
        project = copy / "m2_emmc.PrjPcb"
        row: dict[str, Any] = {"strategy": strategy}
        try:
            if session.launch(host_test=True):
                session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
                # What an agent does: review, edit, review again. The first compile must not hide the edit from the second.
                status, body = session.call("review_live_design", {"project_path": str(project), "sections": ["nets"]}, token, timeout=150.0)
                session.check("first_review", status == 200, body)
                names = rename_label_unsaved(session, token, copy / "m2_emmc.SchDoc", project)
                if names is not None:
                    text, renamed = names
                    if strategy == "review":
                        status, body = session.call("review_live_design", {"project_path": str(project), "sections": ["nets"]}, token, timeout=150.0)
                        nets = {net["name"] for net in body.get("nets", [])} if status == 200 else set()
                    else:
                        status, body = session.call("host_test_compile_probe", {"project_path": str(project), "strategy": strategy}, token, timeout=150.0)
                        nets = set(body.get("net_names", [])) if status == 200 else set()
                    row.update(label=text, renamed=renamed, old_name_present=text in nets, new_name_present=renamed in nets)
                    session.result["unsaved_edit"] = row
                    session.check("compile_sees_unsaved_edit", renamed in nets and text not in nets, row)
        finally:
            # The sheet is left modified on purpose; a clean quit would ask to save it.
            session.end(quit_cleanly=False)
        after = file_hashes(copy)
        session.check("files_unchanged", all(after.get(name) == digest for name, digest in before.items()))
        row["passed"] = session.finish() == 0
        failed |= not row["passed"]
        rows.append(row)
    (root / "summary.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    for row in rows:
        print(row)
    return 1 if failed else 0


PCB_PROBE_LAYER = "Mechanical13"
PCB_PROBE_COPPER = ("Top Layer", "TopLayer", "Top")
PCB_PROBE_NET = "GND"
PCB_PROBE_KINDS = 6
PCB_PROBE_UNION = "agent-monkey probe"


def run_pcb_probe(args: argparse.Namespace) -> int:
    """Measures drawing on a live board: groupings and Undo, focus, removal, copper on a net, save and reopen.

    A probe records what Altium does; its checks only require each call to answer. The findings are
    in each session's result.json under "findings" and are printed at the end.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"pcb-probe-{stamp}"
    token = read_token()
    label, folder, project_name = project_source(args.project)
    findings: dict[str, Any] = {}
    results: list[int] = []

    def session_for(step: str) -> HostSession:
        run_args = argparse.Namespace(**vars(args))
        run_args.out = str(root / step)
        return HostSession(run_args, "pcb-probe")

    def probe(session: HostSession, name: str, board: str, action: str, **fields: Any) -> dict[str, Any]:
        status, body = session.call("host_test_pcb_probe", {"document_path": board, "action": action, **fields}, token, timeout=120.0)
        session.check(f"{name}_answered", status == 200, body)
        return body if status == 200 else {}

    def tagged(session: HostSession, board: str, tag: int) -> list[dict[str, Any]]:
        return probe(session, f"find_{tag}", board, "find", tag=tag).get("objects", [])

    def documents(session: HostSession, project: Path) -> tuple[str, str]:
        status, body = session.call("list_project_documents", {"project_path": str(project)}, token)
        paths = [d["path"] for d in body.get("documents", [])] if status == 200 else []
        board = next((p for p in paths if p.lower().endswith(".pcbdoc")), "")
        sheet = next((p for p in paths if p.lower().endswith(".schdoc")), "")
        session.check("board_and_sheet_found", bool(board and sheet), paths)
        return board, sheet

    def make_sheet_current(session: HostSession, sheet: str) -> None:
        # show_objects opens and shows the schematic; an id that matches nothing selects nothing.
        status, body = session.call("show_objects", {"document_path": sheet, "ids": ["NOSUCHID"]}, token, timeout=60.0)
        session.check("sheet_made_current", status == 200, body)

    def mechanical_name(v7_id: int) -> str:
        # Runtime V7 ids: Mechanical 1 to 16 are 57 to 72; Mechanical 17 and up are 0x04000000 + n.
        return f"Mechanical{v7_id - 0x04000000 if v7_id > 0x04000000 else v7_id - 56}"

    def undo_case(session: HostSession, board: str, sheet: str, name: str, tag: int, grouping: str, focus: bool, layer: str = PCB_PROBE_LAYER) -> None:
        if not focus:
            make_sheet_current(session, sheet)
        drawn = probe(session, f"{name}_draw", board, "draw", layer=layer, tag=tag, grouping=grouping, focus=focus)
        if not focus:
            session.check(f"{name}_sheet_was_current", Path(drawn.get("current_before", "")).name.lower() == Path(sheet).name.lower(), drawn.get("current_before"))
        after_draw = len(tagged(session, board, tag))
        undone = probe(session, f"{name}_undo", board, "undo", tag=tag)
        findings[name] = {
            "grouping": grouping,
            "focus": focus,
            "current_during_draw": drawn.get("current_before", ""),
            "added": len(drawn.get("objects", [])),
            "board_object_delta": drawn.get("object_count_after", 0) - drawn.get("object_count_before", 0),
            "found_after_draw": after_draw,
            "left_after_one_undo": len(undone.get("objects", [])),
            "kinds": sorted({o["kind"] for o in drawn.get("objects", [])}),
            "layers": sorted({o["layer"] for o in drawn.get("objects", [])}),
            "notes": drawn.get("notes", []),
        }

    # Session 1: groupings and focus with Undo, removal, copper on a net; nothing is saved.
    def design_hashes(copy: Path) -> dict[str, str]:
        # Altium rewrites its version-warning report (<board>.htm) whenever it opens an older board.
        return {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}

    session = session_for("edit-undo")
    copy = copy_project(session, folder)
    before = design_hashes(copy)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if session.check("open_project", status == 200, body):
                board, sheet = documents(session, project)
                layers = probe(session, "layers", board, "layers")
                findings["layers"] = layers.get("layers", [])
                undo_case(session, board, sheet, "process_focused", 101, "process", True)
                undo_case(session, board, sheet, "messages_focused", 102, "messages", True)
                undo_case(session, board, sheet, "process_unfocused", 103, "process", False)
                undo_case(session, board, sheet, "messages_unfocused", 104, "messages", False)
                undo_case(session, board, sheet, "none_focused", 105, "none", True)
                left = len(tagged(session, board, 105))
                for _ in range(PCB_PROBE_KINDS):
                    if left == 0:
                        break
                    probe(session, "none_extra_undo", board, "undo", tag=105)
                    left = len(tagged(session, board, 105))
                findings["none_focused"]["left_after_extra_undos"] = left

                # Every drawing kind on copper too.
                undo_case(session, board, sheet, "copper_focused", 108, "messages", True, layer=PCB_PROBE_COPPER[0])

                # Disabled mechanical layers: draw on one, enable another; each with one Undo.
                disabled = [mechanical_name(row["v7_id"]) for row in findings["layers"] if row["mechanical"] and not row["enabled"]]
                if session.check("two_disabled_mechanical_layers", len(disabled) >= 2, disabled):
                    drawn = probe(session, "disabled_draw", board, "draw", layer=disabled[0], tag=109, grouping="messages")
                    undone = probe(session, "disabled_undo", board, "undo", layer=disabled[0], tag=109)
                    enabled = probe(session, "enable_layer", board, "enable_layer", layer=disabled[1], grouping="messages")
                    reverted = probe(session, "enable_undo", board, "undo", layer=disabled[1])
                    findings["disabled_layer"] = {
                        "draw_layer": disabled[0],
                        "drawn": len(drawn.get("objects", [])),
                        "enabled_after_draw": [row["enabled"] for row in drawn.get("layers", [])],
                        "left_after_undo": len(undone.get("objects", [])),
                        "enabled_after_draw_undo": [row["enabled"] for row in undone.get("layers", [])],
                        "enable_layer": disabled[1],
                        "enabled_after_enable": [row["enabled"] for row in enabled.get("layers", [])],
                        "enabled_after_enable_undo": [row["enabled"] for row in reverted.get("layers", [])],
                    }

                probe(session, "remove_draw", board, "draw", layer=PCB_PROBE_LAYER, tag=106)
                removed = probe(session, "remove", board, "remove", tag=106)
                restored = probe(session, "remove_undo", board, "undo", tag=106)
                findings["remove"] = {
                    "left_after_remove": len(removed.get("objects", [])),
                    "board_object_delta": removed.get("object_count_after", 0) - removed.get("object_count_before", 0),
                    "back_after_one_undo": len(restored.get("objects", [])),
                    "notes": removed.get("notes", []),
                }

                copper: dict[str, Any] = {}
                for name in PCB_PROBE_COPPER:
                    status, body = session.call(
                        "host_test_pcb_probe",
                        {"document_path": board, "action": "net_copper", "layer": name, "tag": 107, "net": PCB_PROBE_NET},
                        token, timeout=120.0,
                    )
                    copper[name] = {"status": status, "objects": body.get("objects", []), "notes": body.get("notes", []), "message": body.get("message", "")}
                    if status == 200:
                        probe(session, "net_copper_undo", board, "undo", tag=107)
                        break
                findings["net_copper"] = copper
                session.check("net_copper_answered", any(row["status"] == 200 for row in copper.values()), copper)

                # A named user union as the tag: Altium allocates the index; Undo and removal must take the union too.
                drawn = probe(session, "union_draw", board, "draw", layer=PCB_PROBE_LAYER, union_name=PCB_PROBE_UNION)
                found = probe(session, "union_find", board, "find", union_name=PCB_PROBE_UNION)
                undone = probe(session, "union_undo", board, "undo", union_name=PCB_PROBE_UNION)
                probe(session, "union_redraw", board, "draw", layer=PCB_PROBE_LAYER, union_name=PCB_PROBE_UNION)
                removed = probe(session, "union_remove", board, "remove", union_name=PCB_PROBE_UNION)
                restored = probe(session, "union_remove_undo", board, "undo", union_name=PCB_PROBE_UNION)
                findings["union"] = {
                    "index_after_draw": drawn.get("union_index", 0),
                    "found": len(found.get("objects", [])),
                    "union_indexes": sorted({o["union_index"] for o in found.get("objects", [])}),
                    "after_one_undo": {"objects": len(undone.get("objects", [])), "union_index": undone.get("union_index", 0)},
                    "after_remove": {"objects": len(removed.get("objects", [])), "union_index": removed.get("union_index", 0)},
                    "after_remove_undo": {"objects": len(restored.get("objects", [])), "union_index": restored.get("union_index", 0)},
                    "notes": drawn.get("notes", []) + removed.get("notes", []) + restored.get("notes", []),
                }
    finally:
        session.end(quit_cleanly=False)
    after = design_hashes(copy)
    session.check("files_unchanged", after == before, sorted(name for name in after if after.get(name) != before.get(name)))
    session.result["findings"] = findings
    results.append(session.finish())

    # Session 2: draw and save. Session 3: a fresh Altium finds the tagged objects with the same ids.
    def shapes(objects: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return sorted((o["kind"], o["layer"], o["x1"], o["y1"], o["x2"], o["y2"]) for o in objects)

    session = session_for("save")
    copy = copy_project(session, folder)
    project = copy / project_name
    saved: list[dict[str, Any]] = []
    saved_union: list[dict[str, Any]] = []
    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if session.check("open_project", status == 200, body):
                board, _ = documents(session, project)
                saved = probe(session, "save_draw", board, "draw", layer=PCB_PROBE_LAYER, tag=201).get("objects", [])
                saved_union = probe(session, "save_union_draw", board, "draw", layer=PCB_PROBE_LAYER, union_name=PCB_PROBE_UNION).get("objects", [])
                probe(session, "save", board, "save")
    finally:
        session.end(quit_cleanly=False)
    results.append(session.finish())

    session = session_for("reopen")
    try:
        if session.launch(host_test=True) and saved:
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if session.check("open_project", status == 200, body):
                board, _ = documents(session, project)
                found = tagged(session, board, 201)
                union = probe(session, "reopen_union_find", board, "find", union_name=PCB_PROBE_UNION)
                findings["save_reopen"] = {
                    "saved": len(saved),
                    "found_after_reopen": len(found),
                    # Free primitives carry no unique id, so kind, layer and bounds stand for identity.
                    "unique_ids": sorted({o["unique_id"] for o in saved}),
                    "same_objects": shapes(found) == shapes(saved),
                    "kinds_after_reopen": sorted(o["kind"] for o in found),
                    "union_saved": len(saved_union),
                    "union_found_after_reopen": len(union.get("objects", [])),
                    "union_index_after_reopen": union.get("union_index", 0),
                    "union_same_objects": shapes(union.get("objects", [])) == shapes(saved_union),
                }
    finally:
        session.end(quit_cleanly=False)
    session.result["findings"] = findings.get("save_reopen", {})
    results.append(session.finish())

    (root / "findings.json").write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in findings.items() if key != "layers"}, indent=2))
    print(f"findings: {root / 'findings.json'}")
    return 1 if any(results) else 0


OBJECTS_UNION = "agent-monkey objects"
GUID_KINDS = ("track", "arc", "text", "fill", "region", "via", "pad", "component")


def run_objects(args: argparse.Namespace) -> int:
    """query_objects on a disposable copy of a fixture.

    Board: ids, parents, every filter, the three units, and the probe's six objects in a union at exact mils
    from the user origin. Sheets: ids, parameters and pins under their components, bounds. Nothing is saved.
    """
    session = HostSession(args, "objects")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)

    def design_hashes() -> dict[str, str]:
        return {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}

    before = design_hashes()
    project = copy / project_name

    def call(name: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        status, response = session.call(operation, body, token, timeout=300.0)
        session.check(f"{name}_answered", status == 200, response)
        return response if status == 200 else {}

    def objects(name: str, document: str, **fields: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Every matching object, a page at a time, and the document frame."""
        found: list[dict[str, Any]] = []
        frame: dict[str, Any] = {}
        while True:
            page = call(name, "query_objects", {"document_path": document, "offset": len(found), "limit": 500, **fields})
            if not page:
                return found, frame
            frame = page["document"]
            found.extend(page["objects"])
            if not page["has_more"] or not page["objects"]:
                session.check(f"{name}_pages_add_up", len(found) == page["total"], {"listed": len(found), "total": page["total"]})
                return found, frame

    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if session.check("open_project", status == 200, body):
                documents = call("documents", "list_project_documents", {"project_path": str(project)}).get("documents", [])
                board = next((d["path"] for d in documents if d["path"].lower().endswith(".pcbdoc")), "")
                sheets = [d["path"] for d in documents if d["path"].lower().endswith(".schdoc")]
                if board:
                    objects_on_board(session, objects, board)
                    state = [d["state"] for d in call("documents_after_reads", "list_project_documents", {"project_path": str(project)}).get("documents", []) if d["path"] == board]
                    session.check("reads_leave_the_board_unmodified", state == ["saved"], state)
                    objects_union(session, call, objects, board)
                session.check("sheets_found", bool(sheets), documents)
                for sheet in sheets[:4]:
                    objects_on_sheet(session, objects, sheet)
    finally:
        session.end(quit_cleanly=False)
    after = design_hashes()
    session.check("files_unchanged", after == before, sorted(name for name in after if after.get(name) != before.get(name)))
    return session.finish()


def close(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= tolerance


def objects_on_board(session: HostSession, objects: Callable[..., Any], board: str) -> None:
    every, frame = objects("board_all", board, units="nm")
    session.check("board_frame", frame.get("kind") == "board" and frame.get("origin") == "user" and frame.get("units") == "nm", frame)
    ids = [o["id"] for o in every]
    session.check("board_ids_unique", len(set(ids)) == len(ids), len(ids) - len(set(ids)))
    kinds = {kind: [o for o in every if o["kind"] == kind] for kind in sorted({o["kind"] for o in every})}
    session.result["board_objects"] = {kind: len(rows) for kind, rows in kinds.items()}
    session.check("board_ids_by_kind", all(o["id"].startswith("{") for kind in GUID_KINDS for o in kinds.get(kind, []))
                  and all(o["id"].startswith("union:") for o in kinds.get("union", [])) and all(o["id"] == o["layer"] for o in kinds.get("layer", [])))

    # Parents: every child names a listed component, and asking by parent finds exactly its children.
    component_ids = {c["id"] for c in kinds.get("component", [])}
    children = [o for o in every if o["parent"]]
    session.check("board_parents_are_components", bool(children) and all(o["parent"] in component_ids for o in children))
    some = next(c for c in kinds["component"] if any(o["parent"] == c["id"] for o in children))
    by_parent, _ = objects("board_by_parent", board, filter={"parents": [some["id"]]})
    session.check("board_parent_filter", sorted(o["id"] for o in by_parent) == sorted(o["id"] for o in children if o["parent"] == some["id"]))

    # Kinds, ids, layers, nets, area and text.
    counted = {kind: len(objects(f"board_kind_{kind}", board, filter={"kinds": [kind]})[0]) for kind in kinds}
    session.check("board_kinds_partition", counted == {kind: len(rows) for kind, rows in kinds.items()}, counted)
    picked = ids[:: max(1, len(ids) // 7)][:7]
    session.check("board_id_filter", sorted(o["id"] for o in objects("board_by_id", board, filter={"ids": picked})[0]) == sorted(picked))
    for layer in [row for row in kinds.get("layer", []) if row["object_count"] > 0][:12]:
        on, _ = objects(f"board_layer_{layer['id']}", board, filter={"layers": [layer["name"]]}, units="nm")
        session.check(f"board_layer_{layer['id']}", all(o.get("layer") == layer["id"] for o in on) and len(on) <= layer["object_count"] + 1, len(on))
    status, body = session.call("query_objects", {"document_path": board, "filter": {"layers": ["No Such Layer"]}}, read_token())
    session.check("board_unknown_layer_refused", status == 400 and "No Such Layer" in body.get("message", ""), body)
    gnd = [o for o in every if o.get("net", "").upper() == "GND"]
    by_net, _ = objects("board_by_net", board, filter={"nets": ["gnd"]})
    session.check("board_net_filter", bool(gnd) and sorted(o["id"] for o in by_net) == sorted(o["id"] for o in gnd), len(by_net))
    boxes = [c["bounds"] for c in kinds["component"]]
    area = {"left": min(b["left"] for b in boxes), "bottom": min(b["bottom"] for b in boxes)}
    area.update(right=(area["left"] + max(b["right"] for b in boxes)) / 2, top=(area["bottom"] + max(b["top"] for b in boxes)) / 2)
    inside, _ = objects("board_by_area", board, units="nm", filter={"area": area})
    expected = [o["id"] for o in every if "bounds" in o and o["bounds"]["left"] <= area["right"] and area["left"] <= o["bounds"]["right"] and o["bounds"]["bottom"] <= area["top"] and area["bottom"] <= o["bounds"]["top"]]
    session.check("board_area_filter", [o["id"] for o in inside] == expected and 0 < len(inside) < len(every), {"found": len(inside), "expected": len(expected)})
    designator = some["designator"]
    by_text, _ = objects("board_by_text", board, filter={"text": designator.lower()})
    session.check("board_text_filter", any(o["id"] == some["id"] for o in by_text)
                  and all(any(designator.lower() in str(v).lower() for v in o.values() if isinstance(v, str)) for o in by_text), len(by_text))

    # Units: the same component in mils, millimetres and nanometres.
    in_units = {unit: {o["id"]: o for o in objects(f"board_components_{unit}", board, units=unit, filter={"kinds": ["component"]})[0]} for unit in ("mil", "mm", "nm")}
    session.check("board_units_agree", all(
        close(in_units["mil"][i]["location"]["x"] * 0.0254, in_units["mm"][i]["location"]["x"], 1e-9)
        and close(in_units["mil"][i]["location"]["y"] * 25400, in_units["nm"][i]["location"]["y"], 1e-6)
        for i in in_units["mil"]))
    session.check("board_default_unit_is_mil", objects("board_default_unit", board, filter={"kinds": ["layer"]})[1].get("units") == "mil")


def objects_union(session: HostSession, call: Callable[..., dict[str, Any]], objects: Callable[..., Any], board: str) -> None:
    """The probe's six objects, drawn at mil offsets from the user origin, come back in their union at exact mils."""
    call("probe_draw", "host_test_pcb_probe", {"document_path": board, "action": "draw", "layer": PCB_PROBE_LAYER, "union_name": OBJECTS_UNION, "grouping": "messages"})
    unions, _ = objects("unions", board, filter={"kinds": ["union"], "text": OBJECTS_UNION})
    union = next((u for u in unions if u["name"] == OBJECTS_UNION), None)
    if not session.check("union_listed", union is not None and union["object_count"] == PCB_PROBE_KINDS, unions):
        return
    members, _ = objects("union_members", board, filter={"unions": [union["id"]]})
    one = {o["kind"]: o for o in members if o["kind"] != "union"}
    session.check("union_members", len([o for o in members if o["kind"] != "union"]) == PCB_PROBE_KINDS and all(o["layer"] == "MECHANICAL13" for o in one.values()), members)
    session.check("union_track_in_mils", one.get("track", {}).get("start") == {"x": 100, "y": 100} and one["track"]["end"] == {"x": 600, "y": 100} and one["track"]["line_width"] == 10, one.get("track"))
    session.check("union_arc_in_mils", one.get("arc", {}).get("center") == {"x": 800, "y": 200} and one["arc"]["radius"] == 100, one.get("arc"))
    session.check("union_fill_in_mils", one.get("fill", {}).get("corner1") == {"x": 700, "y": 350} and one["fill"]["corner2"] == {"x": 900, "y": 450}, one.get("fill"))
    session.check("union_region_in_mils", sorted((p["x"], p["y"]) for p in one.get("region", {}).get("points", [])) == [(1000, 100), (1100, 300), (1200, 100)], one.get("region"))
    call("probe_undo", "host_test_pcb_probe", {"document_path": board, "action": "undo", "union_name": OBJECTS_UNION})


def objects_on_sheet(session: HostSession, objects: Callable[..., Any], sheet: str) -> None:
    label = Path(sheet).stem.lower()
    every, frame = objects(f"sheet_{label}", sheet)
    session.check(f"sheet_{label}_frame", frame.get("kind") == "sheet" and frame.get("origin") == "sheet_corner" and frame.get("units") == "mil", frame)
    ids = [o["id"] for o in every]
    session.check(f"sheet_{label}_ids_unique", len(set(ids)) == len(ids))
    top = {o["id"]: o for o in every if not o["parent"]}
    unbounded = [i for i, o in top.items() if "bounds" not in o or o["bounds"]["left"] > o["bounds"]["right"] or o["bounds"]["bottom"] > o["bounds"]["top"]]
    session.check(f"sheet_{label}_objects_have_bounds", bool(top) and not unbounded, unbounded[:10])
    owners = {i for i, o in top.items() if o["kind"] in ("component", "sheet_symbol")}
    parameters = [o for o in every if o["kind"] == "parameter"]
    session.check(f"sheet_{label}_parameters_under_owners", all(p["parent"] in owners or not p["parent"] for p in parameters) and all(p.get("name") for p in parameters), len(parameters))
    pins = [o for o in every if o["kind"] == "pin"]
    # Each placed part lists its own pins: before part filtering, every part listed every part's pins.
    groups: dict[tuple[str, str], list[str]] = {}
    for o in top.values():
        if o["kind"] == "component" and o.get("part_count", 1) > 1 and "?" not in o.get("designator", "?"):
            groups.setdefault((o["designator"], o["lib_reference"]), []).append(o["id"])
    pin_sets = [{frozenset(p["designator"] for p in pins if p["parent"] == part) for part in parts} for parts in groups.values() if len(parts) > 1]
    session.result.setdefault("multi_part_groups", {})[label] = len(pin_sets)
    if pin_sets:
        session.check(f"sheet_{label}_parts_list_their_own_pins", all(len(sets) > 1 for sets in pin_sets), [len(sets) for sets in pin_sets])
    components = {i for i, o in top.items() if o["kind"] == "component"}
    session.check(f"sheet_{label}_pins_under_components", not components or (bool(pins) and all(p["parent"] in components for p in pins)), len(pins))
    session.result.setdefault("sheets", {})[label] = {kind: sum(1 for o in every if o["kind"] == kind) for kind in sorted({o["kind"] for o in every})}


def board_shapes(layer: str, union: str, x0: float, y0: float, tag: str) -> list[dict[str, Any]]:
    """One board object of each drawable kind, in mils from the user origin."""
    def p(x: float, y: float) -> dict[str, float]:
        return {"x": x0 + x, "y": y0 + y}

    common = {"layer": layer, **({"union": union} if union else {})}
    return [
        {"kind": "track", **common, "start": p(0, 0), "end": p(500, 0), "line_width": 10},
        {"kind": "arc", **common, "center": p(700, 100), "radius": 100, "start_angle": 0, "end_angle": 270, "line_width": 8},
        {"kind": "text", **common, "text": f"AM {tag} STROKE", "location": p(0, 200), "height": 50, "stroke_width": 6},
        {"kind": "text", **common, "text": f"AM {tag} TT", "location": p(0, 300), "height": 50, "font": "truetype", "font_name": "Arial"},
        {"kind": "fill", **common, "corner1": p(600, 250), "corner2": p(800, 350), "rotation": 0},
        {"kind": "region", **common, "points": [p(900, 0), p(1100, 0), p(1000, 200)]},
    ]


def shape_mismatches(objects: list[dict[str, Any]], asked: list[dict[str, Any]]) -> list[Any]:
    """Where objects read back differ from what was asked for, field by field."""
    problems: list[Any] = []
    rest = [o for o in objects if o["kind"] != "union"]
    for item in asked:
        if item["kind"] == "union":
            continue
        fields = {k: v for k, v in item.items() if k not in ("kind", "ref", "union", "layer")}
        candidates = [o for o in rest if o["kind"] == item["kind"]]
        if item["kind"] == "region":
            ok = any(sorted((q["x"], q["y"]) for q in o["points"]) == sorted((q["x"], q["y"]) for q in item["points"]) for o in candidates)
        else:
            ok = any(all(o.get(k) == v for k, v in fields.items()) for o in candidates)
        if not ok:
            problems.append({"asked": item, "read_back": candidates})
    return problems


def run_edits(args: argparse.Namespace) -> int:
    """create_objects, update_objects and delete_objects on a fixture's board and sheet.

    Session 1 edits in memory only: refusals, dry runs, each kind read back exactly, one Undo per call, union
    renames and membership, deleting a union, parameters and the multi-part rule, and the files unchanged.
    Session 2 creates objects on the board and the sheet and saves; session 3, a fresh Altium, finds them by id.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"edits-{stamp}"
    token = read_token()
    _, folder, project_name = project_source(args.project)
    results: list[int] = []

    def session_for(step: str) -> HostSession:
        run_args = argparse.Namespace(**vars(args))
        run_args.out = str(root / step)
        return HostSession(run_args, "edits")

    def tools(session: HostSession) -> tuple[Callable[..., tuple[int, dict[str, Any]]], Callable[..., list[dict[str, Any]]]]:
        def call(operation: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            return session.call(operation, body, token, timeout=300.0)

        def query(document: str, **fields: Any) -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = []
            while True:
                status, page = call("query_objects", {"document_path": document, "offset": len(found), "limit": 500, **fields})
                if status != 200:
                    session.check("query_answered", False, page)
                    return found
                found.extend(page["objects"])
                if not page["has_more"]:
                    return found

        return call, query

    def open_documents(session: HostSession, call: Callable[..., tuple[int, dict[str, Any]]], project: Path) -> tuple[str, str]:
        status, body = call("open_project", {"project_path": str(project)})
        if not session.check("open_project", status == 200, body):
            return "", ""
        status, body = call("list_project_documents", {"project_path": str(project)})
        paths = [d["path"] for d in body.get("documents", [])] if status == 200 else []
        board = next((p for p in paths if p.lower().endswith(".pcbdoc")), "")
        sheet = next((p for p in paths if p.lower().endswith(".schdoc")), "")
        session.check("board_and_sheet_found", bool(board and sheet), paths)
        return board, sheet

    def hashes(copy: Path) -> dict[str, str]:
        return {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}

    session = session_for("edit-undo")
    copy = copy_project(session, folder)
    before = hashes(copy)
    try:
        if session.launch(host_test=True):
            call, query = tools(session)
            board, sheet = open_documents(session, call, copy / project_name)
            if board:
                edits_on_board(session, call, query, board)
            if sheet:
                design_before = compiled_design(call, copy / project_name)
                edits_on_sheet(session, call, query, sheet)
                design_after = compiled_design(call, copy / project_name)
                session.check("sheet_markup_leaves_the_design", bool(design_before) and design_after == design_before,
                              sorted(set(design_after.get("nets", {})) ^ set(design_before.get("nets", {})))[:10])
    finally:
        session.end(quit_cleanly=False)
    after = hashes(copy)
    session.check("files_unchanged", after == before, sorted(name for name in after if after.get(name) != before.get(name)))
    results.append(session.finish())

    session = session_for("save")
    copy = copy_project(session, folder)
    project = copy / project_name
    saved: dict[str, Any] = {}
    try:
        if session.launch(host_test=True):
            call, query = tools(session)
            board, sheet = open_documents(session, call, project)
            if board and sheet:
                status, receipt = call("create_objects", {"document_path": board, "objects": [{"kind": "union", "ref": "u", "name": "saved marks"}, *board_shapes("MECHANICAL13", "@u", 100, 1500, "SAVED")]})
                if session.check("board_created", status == 200 and len(receipt["created"]) == 7, receipt):
                    saved["board"] = sorted(o["id"] for o in receipt["created"] if o["kind"] != "union")
                status, receipt = call("create_objects", {"document_path": sheet, "objects": [{"kind": "note", "corner1": {"x": 500, "y": 500}, "corner2": {"x": 2500, "y": 1500}, "text": "saved note"}]})
                if session.check("sheet_created", status == 200 and len(receipt["created"]) == 1, receipt):
                    saved["sheet"] = receipt["created"][0]["id"]
                status, body = session.call("host_test_pcb_probe", {"document_path": board, "action": "save"}, token, timeout=120.0)
                session.check("board_saved", status == 200, body)
                status, body = session.call("host_test_document_action", {"document_path": sheet, "action": "save"}, token, timeout=60.0)
                session.check("sheet_saved", status == 200, body)
    finally:
        session.end(quit_cleanly=False)
    results.append(session.finish())

    session = session_for("reopen")
    try:
        if saved.get("board") and saved.get("sheet") and session.launch(host_test=True):
            call, query = tools(session)
            board, sheet = open_documents(session, call, project)
            if board and sheet:
                found = sorted(o["id"] for o in query(board, filter={"ids": saved["board"]}))
                session.check("board_objects_keep_their_ids", found == saved["board"], {"saved": saved["board"], "found": found})
                unions = [o for o in query(board, filter={"kinds": ["union"]}) if o["name"] == "saved marks"]
                session.check("union_found_by_name", len(unions) == 1 and unions[0]["object_count"] == 6, unions)
                note = query(sheet, filter={"ids": [saved["sheet"]]})
                session.check("sheet_note_keeps_its_id", len(note) == 1 and note[0]["text"] == "saved note", note)
    finally:
        session.end(quit_cleanly=False)
    results.append(session.finish())
    return 1 if any(results) else 0


def edits_on_board(session: HostSession, call: Callable[..., tuple[int, dict[str, Any]]], query: Callable[..., list[dict[str, Any]]], board: str) -> None:
    every = query(board)
    baseline = sorted(o["id"] for o in every)
    unlocked_comps = [o for o in every if o["kind"] == "component" and not o.get("locked")]
    component = unlocked_comps[0] if unlocked_comps else next(o for o in every if o["kind"] == "component")
    unlocked_comp_ids = {o["id"] for o in unlocked_comps}
    pad = next(o for o in every if o["kind"] == "pad" and o["parent"] in unlocked_comp_ids and not o.get("locked"))

    def refused(name: str, operation: str, body: dict[str, Any], *phrases: str) -> None:
        status, response = call(operation, {"document_path": board, **body})
        message = response.get("message", "")
        session.check(f"board_refuses_{name}", status in (400, 409) and all(phrase in message for phrase in phrases), response)

    shapes = board_shapes("MECHANICAL13", "@marks", 100, 1500, "MECH")
    bad = [
        {"kind": "track", "layer": "MECHANICAL13", "start": {"x": 0, "y": 0}, "end": {"x": 0, "y": 0}, "line_width": 0},
        {"kind": "arc", "layer": "MECHANICAL13", "center": {"x": 0, "y": 0}, "radius": 10, "start_angle": 0, "end_angle": 400, "line_width": 1},
        {"kind": "track", "layer": "No Such Layer", "start": {"x": 0, "y": 0}, "end": {"x": 1, "y": 0}, "line_width": 1},
        {"kind": "track", "layer": "Multi Layer", "start": {"x": 0, "y": 0}, "end": {"x": 1, "y": 0}, "line_width": 1},
        {"kind": "track", "layer": "TOP", "union": "@nothing", "start": {"x": 0, "y": 0}, "end": {"x": 1, "y": 0}, "line_width": 1},
        {"kind": "pad", "layer": "TOP"},
        {"kind": "fill", "layer": "TOP", "corner1": {"x": 0, "y": 0}, "corner2": {"x": 5, "y": 5}, "text": "x"},
        {"kind": "track", "layer": "MID30", "start": {"x": 0, "y": 0}, "end": {"x": 1, "y": 0}, "line_width": 1},
        {"kind": "union", "name": " padded "},
    ]
    refused("bad_objects", "create_objects", {"objects": bad}, *[f"objects[{i}]" for i in range(len(bad))], "layer stack has no MID30", "one line of text")
    refused("union_name_twice", "create_objects", {"objects": [{"kind": "union", "name": "twice"}, {"kind": "union", "name": "twice"}]}, "more than one union")
    refused("layer_delete", "delete_objects", {"ids": ["TOP"]}, "cannot delete a layer")
    in_footprint = next((o for o in every if o["kind"] in ("track", "arc", "fill", "region") and o["parent"] in unlocked_comp_ids and not o.get("locked")), None)
    refused("unknown_id", "delete_objects", {"ids": ["{00000000-0000-0000-0000-000000000001}"]}, "no object")
    session.check("board_refusals_change_nothing", sorted(o["id"] for o in query(board)) == baseline)

    def undo() -> None:
        status, body = session.call("host_test_pcb_probe", {"document_path": board, "action": "undo"}, read_token(), timeout=120.0)
        session.check("board_undo_answered", status == 200, body)

    # Update a component-owned pad directly on the board (size + solder_mask_expansion + tenting), then Undo.
    pad_old_w = pad["width"]
    pad_old_sm = pad["solder_mask_expansion"]
    pad_old_tt = pad["tenting_top"]
    status, pad_upd = call(
        "update_objects",
        {
            "document_path": board,
            "changes": [
                {
                    "id": pad["id"],
                    "set": {"width": round(pad_old_w + 5.0, 4), "solder_mask_expansion": round(pad_old_sm + 2.0, 4), "tenting_top": not pad_old_tt},
                    "expect": {"width": pad_old_w, "solder_mask_expansion": pad_old_sm, "tenting_top": pad_old_tt},
                }
            ],
        },
    )
    updated_pad = pad_upd.get("updated", [{}])[0] if status == 200 else {}
    session.check(
        "board_component_pad_updated",
        status == 200
        and abs(updated_pad.get("width", 0) - (pad_old_w + 5.0)) < 0.05
        and abs(updated_pad.get("solder_mask_expansion", 0) - (pad_old_sm + 2.0)) < 0.05
        and updated_pad.get("tenting_top") is (not pad_old_tt)
        and any("diverges from its source footprint library" in n for n in pad_upd.get("notes", [])),
        pad_upd,
    )
    undo()
    pad_after_undo = query(board, filter={"ids": [pad["id"]]})
    session.check(
        "board_component_pad_update_undone",
        len(pad_after_undo) == 1
        and abs(pad_after_undo[0].get("width", 0) - pad_old_w) < 0.05
        and pad_after_undo[0].get("tenting_top") is pad_old_tt,
        pad_after_undo,
    )

    if session.check("board_a_footprint_drawing", in_footprint is not None):
        assert in_footprint is not None
        status, fp_del = call("delete_objects", {"document_path": board, "ids": [in_footprint["id"]]})
        session.check(
            "board_component_child_deleted",
            status == 200
            and query(board, filter={"ids": [in_footprint["id"]]}) == []
            and any("diverges from its source footprint library" in n for n in fp_del.get("notes", [])),
            fp_del,
        )
        undo()
        session.check("board_component_child_delete_undone", len(query(board, filter={"ids": [in_footprint["id"]]})) == 1)

    created_body = {"objects": [{"kind": "union", "ref": "marks", "name": "marks"}, *shapes]}
    status, dry = call("create_objects", {"document_path": board, **created_body, "dry_run": True})
    session.check("board_dry_run_changes_nothing", status == 200 and dry["dry_run"] and all(o["id"] == "" for o in dry["created"]) and sorted(o["id"] for o in query(board)) == baseline, dry)

    status, made = call("create_objects", {"document_path": board, **created_body})
    created = made.get("created", []) if status == 200 else []
    union = next((o for o in created if o["kind"] == "union"), {})
    session.check("board_created", status == 200 and len(created) == 7 and union.get("name") == "marks" and union.get("object_count") == 6 and made["document_modified"], made)
    session.check("board_created_reads_back_exactly", not shape_mismatches(created, shapes) and all(o.get("union") == union.get("id") and o.get("layer") == "MECHANICAL13" for o in created if o["kind"] != "union"),
                  shape_mismatches(created, shapes))
    members = sorted(o["id"] for o in query(board, filter={"unions": [union.get("id", "")]}) if o["kind"] != "union")
    session.check("board_union_lists_its_members", members == sorted(o["id"] for o in created if o["kind"] != "union"))
    session.check("board_ids_are_guids", all(o["id"].startswith("{") for o in created if o["kind"] != "union") and union.get("id", "").startswith("union:"))

    undo()
    session.check("board_one_undo_removes_the_call", sorted(o["id"] for o in query(board)) == baseline)

    status, made = call("create_objects", {"document_path": board, **created_body})
    created = made.get("created", []) if status == 200 else []
    union = next((o for o in created if o["kind"] == "union"), {})
    track = next((o for o in created if o["kind"] == "track"), {})
    refused("stale_expect", "update_objects", {"changes": [{"id": union.get("id", ""), "set": {"name": "renamed"}, "expect": {"name": "wrong"}}]}, "not the expected")
    status, updated = call("update_objects", {"document_path": board, "changes": [{"id": union.get("id", ""), "set": {"name": "renamed"}, "expect": {"name": "marks"}}]})
    # Altium's Undo does not record a union rename, so no Undo follows one here.
    session.check("board_union_renamed", status == 200 and updated["updated"][0]["name"] == "renamed" and any("outside Undo" in note for note in updated["notes"]), updated)

    def union_named(name: str) -> dict[str, Any]:
        return next((o for o in query(board, filter={"kinds": ["union"]}) if o["name"] == name), {})

    union = union_named("renamed")
    status, other = call("create_objects", {"document_path": board, "objects": [{"kind": "union", "name": "other"}]})
    other_id = other["created"][0]["id"] if status == 200 else ""
    status, moved = call("update_objects", {"document_path": board, "changes": [{"id": track.get("id", ""), "set": {"union": other_id}, "expect": {"union": union.get("id", "")}}]})
    session.check("board_member_moved", status == 200 and moved["updated"][0].get("union") == other_id and moved["updated"][0]["id"] == track.get("id"), moved)
    undo()
    back = query(board, filter={"ids": [track.get("id", "")]})
    session.check("board_undo_reverts_a_move", len(back) == 1 and back[0].get("union") == union_named("renamed").get("id"), back)
    union, other_id = union_named("renamed"), union_named("other").get("id", "")
    status, moved = call("update_objects", {"document_path": board, "changes": [{"id": track.get("id", ""), "set": {"union": other_id}, "expect": {"union": union.get("id", "")}}]})
    status, out = call("update_objects", {"document_path": board, "changes": [{"id": track.get("id", ""), "set": {"union": ""}, "expect": {"union": other_id}}]})
    session.check("board_member_out_of_any_union", status == 200 and "union" not in out["updated"][0], out)

    rest = [o["id"] for o in created if o["kind"] not in ("union", "track")]
    status, gone = call("delete_objects", {"document_path": board, "ids": [union.get("id", "")]})
    left = query(board, filter={"ids": rest})
    session.check("board_deleting_a_union_keeps_its_members", status == 200 and len(gone["deleted"]) == 1 and len(left) == len(rest) and all("union" not in o for o in left), gone)
    undo()
    restored = union_named("renamed")
    session.check("board_undo_brings_a_union_back", bool(restored) and sorted(o["id"] for o in query(board, filter={"unions": [restored.get("id", "")]}) if o["kind"] != "union") == sorted(rest), restored)
    status, gone = call("delete_objects", {"document_path": board, "ids": [restored.get("id", "")]})
    status, dry = call("delete_objects", {"document_path": board, "ids": rest + [track.get("id", "")], "dry_run": True})
    session.check("board_delete_dry_run_changes_nothing", status == 200 and len(dry["deleted"]) == len(rest) + 1 and len(query(board, filter={"ids": rest})) == len(rest), dry)
    status, gone = call("delete_objects", {"document_path": board, "ids": rest + [track.get("id", "")]})
    session.check("board_members_deleted", status == 200 and query(board, filter={"ids": rest}) == [], gone)
    undo()
    session.check("board_undo_brings_them_back", sorted(o["id"] for o in query(board, filter={"ids": rest})) == sorted(rest))

    copper = board_shapes("TOP", "", 100, 2500, "COPPER")
    status, made = call("create_objects", {"document_path": board, "objects": copper})
    session.check("board_copper_reads_back_exactly", status == 200 and not shape_mismatches(made["created"], copper) and all(o["layer"] == "TOP" for o in made["created"]), made)
    disabled = next((o["id"] for o in query(board, filter={"kinds": ["layer"]}) if o["layer_kind"] == "mechanical" and not o["enabled"]), "")
    if session.check("board_a_disabled_layer", bool(disabled)):
        status, made = call("create_objects", {"document_path": board, "objects": board_shapes(disabled, "", 100, 3500, "OFF")[:1]})
        enabled = [o.get("enabled") for o in query(board, filter={"kinds": ["layer"], "ids": [disabled]})]
        session.check("board_drawing_enables_the_layer", status == 200 and any(disabled in note for note in made["notes"]) and enabled == [True], {"made": made, "enabled": enabled})


def compiled_design(call: Callable[..., tuple[int, dict[str, Any]]], project: Path) -> dict[str, Any]:
    """The compiled components and each net's pins: what sheet markup must not change."""
    status, review = call("review_live_design", {"project_path": str(project), "sections": ["components", "nets"]})
    if status != 200:
        return {}
    return {
        "components": sorted(item["physical_designator"] for item in review["components"]),
        "nets": {net["name"]: sorted(f"{pin['physical_part_designator']}.{pin['pin_number']}" for pin in net["pins"]) for net in review["nets"]},
    }


def edits_on_sheet(session: HostSession, call: Callable[..., tuple[int, dict[str, Any]]], query: Callable[..., list[dict[str, Any]]], sheet: str) -> None:
    every = query(sheet)
    baseline = sorted(o["id"] for o in every)
    components = [o for o in every if o["kind"] == "component"]
    single = next((c for c in components if c["part_count"] <= 1), None)
    wire = next((o for o in every if o["kind"] == "wire"), None)

    def refused(name: str, operation: str, body: dict[str, Any], *phrases: str) -> None:
        status, response = call(operation, {"document_path": sheet, **body})
        message = response.get("message", "")
        session.check(f"sheet_refuses_{name}", status in (400, 409) and all(phrase in message for phrase in phrases), response)

    def undo() -> None:
        status, body = session.call("host_test_document_action", {"document_path": sheet, "action": "undo"}, read_token(), timeout=60.0)
        session.check("sheet_undo_answered", status == 200, body)

    markup = [
        {"kind": "note", "corner1": {"x": 500, "y": 500}, "corner2": {"x": 2500, "y": 1500}, "text": "first line\nsecond line"},
        {"kind": "line", "start": {"x": 500, "y": 300}, "end": {"x": 1500, "y": 300}},
        {"kind": "polyline", "points": [{"x": 500, "y": 200}, {"x": 1000, "y": 250}, {"x": 1500, "y": 200}], "arrow": True},
    ]
    refused("bad_objects", "create_objects", {"objects": [{"kind": "pad", "layer": "TOP"}, {"kind": "note", "corner1": {"x": 0, "y": 0}, "corner2": {"x": 0, "y": 10}, "text": "x"}]}, "objects[0]", "objects[1]")
    if components:
        comment = next((o for o in every if o["kind"] == "parameter" and o["parent"] == components[0]["id"] and o["name"].lower() == "comment"), None)
        if comment:
            refused("comment_delete", "delete_objects", {"ids": [comment["id"]]}, "Comment")
    if wire:
        refused("wire_bad_field", "update_objects", {"changes": [{"id": wire["id"], "set": {"value": "x"}, "expect": {"value": ""}}]}, "cannot be changed here")
    session.check("sheet_refusals_change_nothing", sorted(o["id"] for o in query(sheet)) == baseline)

    status, dry = call("create_objects", {"document_path": sheet, "objects": markup, "dry_run": True})
    session.check("sheet_dry_run_changes_nothing", status == 200 and all(o["id"] == "" for o in dry["created"]) and sorted(o["id"] for o in query(sheet)) == baseline, dry)
    status, made = call("create_objects", {"document_path": sheet, "objects": markup})
    created = made.get("created", []) if status == 200 else []
    by_kind = {o["kind"]: o for o in created}
    session.check("sheet_markup_reads_back", len(created) == 3 and all(o["id"] for o in created)
                  and by_kind.get("note", {}).get("corner1") == {"x": 500, "y": 500} and by_kind["note"].get("corner2") == {"x": 2500, "y": 1500}
                  and by_kind["note"].get("text", "").replace("\r\n", "\n") == "first line\nsecond line"
                  and by_kind.get("line", {}).get("start") == {"x": 500, "y": 300} and by_kind["line"].get("end") == {"x": 1500, "y": 300}
                  and by_kind.get("polyline", {}).get("points") == markup[2]["points"] and by_kind["polyline"].get("arrow") is True, created)
    undo()
    session.check("sheet_one_undo_removes_the_call", sorted(o["id"] for o in query(sheet)) == baseline)
    status, made = call("create_objects", {"document_path": sheet, "objects": markup})
    created = made.get("created", []) if status == 200 else []

    if single:
        status, added = call("create_objects", {"document_path": sheet, "objects": [{"kind": "parameter", "parent": single["id"], "name": "AgentMonkeyTest", "value": "one"}]})
        parameter = added["created"][0] if status == 200 else {}
        session.check("sheet_parameter_created", parameter.get("parent") == single["id"] and parameter.get("value") == "one" and parameter.get("hidden") is True, added)
        status, changed = call("update_objects", {"document_path": sheet, "changes": [
            {"id": parameter.get("id", ""), "set": {"value": "two", "hidden": False}, "expect": {"value": "one", "hidden": True}},
            {"id": single["id"], "set": {"description": "changed by Agent Monkey"}, "expect": {"description": single["description"]}},
        ]})
        rows = {o["id"]: o for o in changed.get("updated", [])} if status == 200 else {}
        session.check("sheet_parameter_and_component_updated", rows.get(parameter.get("id"), {}).get("value") == "two" and rows[parameter["id"]].get("hidden") is False
                      and rows.get(single["id"], {}).get("description") == "changed by Agent Monkey", changed)
        undo()
        now = {o["id"]: o for o in query(sheet, filter={"ids": [parameter.get("id", ""), single["id"]]})}
        session.check("sheet_undo_reverts_an_update", now.get(parameter.get("id"), {}).get("value") == "one" and now[parameter["id"]].get("hidden") is True
                      and now.get(single["id"], {}).get("description") == single["description"], now)
        twice = [{"kind": "parameter", "parent": single["id"], "name": "AgentMonkeyTwice", "value": "a"}, {"kind": "parameter", "parent": single["id"], "name": "AGENTMONKEYTWICE", "value": "b"}]
        refused("parameter_twice", "create_objects", {"objects": twice}, "more than one parameter")
        status, gone = call("delete_objects", {"document_path": sheet, "ids": [parameter.get("id", "")]})
        session.check("sheet_parameter_deleted", status == 200 and query(sheet, filter={"ids": [parameter.get("id", "")]}) == [], gone)

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in components:
        if c["part_count"] > 1 and "?" not in c["designator"]:
            groups.setdefault((c["designator"], c["lib_reference"]), []).append(c)
    parts = next((group for group in groups.values() if len(group) > 1), None)
    if parts:
        refused("one_part_only", "update_objects", {"changes": [{"id": parts[0]["id"], "set": {"description": "x"}, "expect": {"description": parts[0]["description"]}}]}, "parts")
    session.result["sheet_multi_part_checked"] = bool(parts)

    status, gone = call("delete_objects", {"document_path": sheet, "ids": [o["id"] for o in created]})
    session.check("sheet_markup_deleted", status == 200 and len(gone["deleted"]) == 3 and query(sheet, filter={"ids": [o["id"] for o in created]}) == [], gone)
    undo()
    session.check("sheet_undo_brings_them_back", len(query(sheet, filter={"ids": [o["id"] for o in created]})) == 3)


def run_selection(args: argparse.Namespace) -> int:
    """show_objects and get_selection on a fixture's board and sheet, and create_document; nothing is saved."""
    session = HostSession(args, "selection")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    before = {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}
    project = copy / project_name

    def call(operation: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return session.call(operation, body, token, timeout=300.0)

    def objects(document: str, **fields: Any) -> list[dict[str, Any]]:
        status, page = call("query_objects", {"document_path": document, "limit": 500, **fields})
        return page.get("objects", []) if status == 200 else []

    try:
        if session.launch(host_test=True):
            status, body = call("open_project", {"project_path": str(project)})
            if session.check("open_project", status == 200, body):
                status, body = call("list_project_documents", {"project_path": str(project)})
                paths = [d["path"] for d in body.get("documents", [])] if status == 200 else []
                board = next((p for p in paths if p.lower().endswith(".pcbdoc")), "")
                sheet = next((p for p in paths if p.lower().endswith(".schdoc")), "")
                if session.check("board_and_sheet_found", bool(board and sheet), paths):
                    # Board: a component and its pads.
                    component = objects(board, filter={"kinds": ["component"]})[0]
                    pads = [o["id"] for o in objects(board, filter={"parents": [component["id"]], "kinds": ["pad"]})]
                    wanted = [component["id"], *pads]
                    status, shown = call("show_objects", {"document_path": board, "ids": [*wanted, "NOT-AN-ID"]})
                    session.check("board_show", status == 200 and shown["shown"] == wanted and shown["not_found"] == ["NOT-AN-ID"], shown)
                    status, selected = call("get_selection", {"document_path": board, "units": "mm"})
                    ids = {o["id"] for o in selected.get("objects", [])} if status == 200 else set()
                    session.check("board_selection_has_the_shown", set(wanted) <= ids and selected["document"]["kind"] == "board" and selected["document"]["units"] == "mm", {"wanted": wanted, "selected": sorted(ids)})
                    status, current = call("get_selection", {})
                    session.check("selection_defaults_to_current_board", status == 200 and same_path(current["document"]["path"], board), current)
                    status, made = call("create_objects", {"document_path": board, "objects": [{"kind": "union", "ref": "u", "name": "shown"}, {"kind": "track", "layer": "MECHANICAL13", "union": "@u", "start": {"x": 100, "y": 100}, "end": {"x": 600, "y": 100}, "line_width": 10}]})
                    union = next((o for o in made.get("created", []) if o["kind"] == "union"), {}) if status == 200 else {}
                    track = next((o for o in made.get("created", []) if o["kind"] == "track"), {}) if status == 200 else {}
                    status, shown = call("show_objects", {"document_path": board, "ids": [union.get("id", "")]})
                    status2, selected = call("get_selection", {"document_path": board})
                    session.check("board_union_shows_its_members", status == 200 and shown["shown"] == [union.get("id")] and status2 == 200 and track.get("id") in {o["id"] for o in selected["objects"]}, {"shown": shown, "selected": selected})
                    # Sheet: a component and a net label.
                    picks = [o for o in objects(sheet, filter={"kinds": ["component"]})[:1]] + [o for o in objects(sheet, filter={"kinds": ["net_label"]})[:1]]
                    status, shown = call("show_objects", {"document_path": sheet, "ids": [o["id"] for o in picks]})
                    session.check("sheet_show", status == 200 and shown["shown"] == [o["id"] for o in picks] and picks, shown)
                    status, selected = call("get_selection", {"document_path": sheet})
                    session.check("sheet_selection_has_the_shown", status == 200 and {o["id"] for o in picks} <= {o["id"] for o in selected["objects"]} and selected["document"]["kind"] == "sheet", selected)
                    # A new sheet.
                    name = "Agent Monkey notes.SchDoc"
                    status, dry = call("create_document", {"project_path": str(project), "file_name": name, "dry_run": True})
                    session.check("document_dry_run", status == 200 and dry["dry_run"] and not Path(dry["document_path"]).exists(), dry)
                    status, made = call("create_document", {"project_path": str(project), "file_name": name})
                    new = made.get("document_path", "") if status == 200 else ""
                    status2, listed = call("list_project_documents", {"project_path": str(project)})
                    session.check("document_created", bool(new) and made["project_modified"] and any(same_path(d["path"], new) for d in listed.get("documents", [])) and not Path(new).exists(), made)
                    status, note = call("create_objects", {"document_path": new, "objects": [{"kind": "note", "corner1": {"x": 500, "y": 500}, "corner2": {"x": 3000, "y": 2000}, "text": "notes"}]})
                    session.check("document_takes_objects", status == 200 and [o["kind"] for o in objects(new)] == ["note"], note)
                    status, again = call("create_document", {"project_path": str(project), "file_name": name})
                    session.check("document_name_taken_refused", status == 409 and "already" in again.get("message", ""), again)
                    status, bad = call("create_document", {"project_path": str(project), "file_name": "bad/name.SchDoc"})
                    session.check("document_bad_name_refused", status == 400, bad)
    finally:
        session.end(quit_cleanly=False)
    after = {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}
    session.check("files_unchanged", after == before, sorted(name for name in after if after.get(name) != before.get(name)))
    return session.finish()


HANDLE_UNION = "agent-monkey handle probe"
EMPTY_GUID = "{00000000-0000-0000-0000-000000000000}"


def handle_stats(objects: list[dict[str, Any]]) -> dict[str, Any]:
    """Per kind: how many objects, how many have a handle, an example, and handles shared by several objects."""
    kinds: dict[str, dict[str, Any]] = {}
    for o in objects:
        row = kinds.setdefault(o["kind"], {"objects": 0, "with_guid": 0, "with_handle": 0, "with_unique_id": 0, "example": None})
        row["objects"] += 1
        row["with_guid"] += bool(o["guid"]) and o["guid"] != EMPTY_GUID
        row["with_handle"] += bool(o["handle"])
        row["with_unique_id"] += bool(o["unique_id"])
        if row["example"] is None:
            row["example"] = {"guid": o["guid"], "handle": o["handle"], "unique_id": o["unique_id"]}
    guids = [o["guid"] for o in objects if o["guid"] and o["guid"] != EMPTY_GUID]
    return {"kinds": kinds, "objects": len(objects), "guids": len(guids), "distinct_guids": len(set(guids))}


def run_handle_probe(args: argparse.Namespace) -> int:
    """Measures Altium's primitive handle (IPCB_Primitive.GetState_Handle) as an object id.

    Session 1: every object's handle, and the probe's six objects through a move, its Undo and a removal's Undo.
    Session 2, another copy: every handle again, then six objects drawn and saved. Session 3, a fresh Altium:
    every handle once more, and the saved six. Findings are in findings.json; checks only require answers.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = Path(args.out) if args.out else EXTENSION_ROOT / "artifacts" / "host-tests" / f"handle-probe-{stamp}"
    token = read_token()
    _, folder, project_name = project_source(args.project)
    findings: dict[str, Any] = {}
    results: list[int] = []

    def session_for(step: str) -> HostSession:
        run_args = argparse.Namespace(**vars(args))
        run_args.out = str(root / step)
        return HostSession(run_args, "handle-probe")

    def probe(session: HostSession, name: str, board: str, action: str, **fields: Any) -> list[dict[str, Any]]:
        status, body = session.call("host_test_pcb_probe", {"document_path": board, "action": action, **fields}, token, timeout=300.0)
        session.check(f"{name}_answered", status == 200, body)
        return body.get("objects", []) if status == 200 else []

    def open_board(session: HostSession, project: Path) -> str:
        status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
        if not session.check("open_project", status == 200, body):
            return ""
        status, body = session.call("list_project_documents", {"project_path": str(project)}, token)
        board = next((d["path"] for d in body.get("documents", []) if d["path"].lower().endswith(".pcbdoc")), "") if status == 200 else ""
        session.check("board_found", bool(board), body)
        return board

    def handles(objects: list[dict[str, Any]]) -> list[str]:
        return sorted(o["guid"] for o in objects)

    def by_shape(objects: list[dict[str, Any]]) -> dict[tuple[Any, ...], str]:
        # Before and after a move the bounds differ, so match by kind and order of x.
        return {(o["kind"], index): o["guid"] for index, o in enumerate(sorted(objects, key=lambda o: (o["kind"], o["x1"], o["y1"])))}

    session = session_for("edit")
    copy = copy_project(session, folder)
    before = {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}
    first_all: list[dict[str, Any]] = []
    try:
        if session.launch(host_test=True):
            board = open_board(session, copy / project_name)
            if board:
                first_all = probe(session, "all", board, "all")
                findings["session1_all"] = handle_stats(first_all)
                drawn = probe(session, "draw", board, "draw", layer=PCB_PROBE_LAYER, union_name=HANDLE_UNION, grouping="messages")
                moved = probe(session, "move", board, "move", union_name=HANDLE_UNION, grouping="messages")
                probe(session, "undo_move", board, "undo", union_name=HANDLE_UNION)
                after_undo = probe(session, "find_after_undo", board, "find", union_name=HANDLE_UNION)
                probe(session, "remove", board, "remove", union_name=HANDLE_UNION, grouping="messages")
                restored = probe(session, "undo_remove", board, "undo", union_name=HANDLE_UNION)
                findings["drawn"] = [{"kind": o["kind"], "guid": o["guid"], "handle": o["handle"]} for o in drawn]
                findings["edits"] = {
                    "drawn_have_guids": all(o["guid"] and o["guid"] != EMPTY_GUID for o in drawn),
                    "drawn_distinct": len(set(handles(drawn))) == len(drawn),
                    "moved_objects_moved": [o["x1"] for o in sorted(moved, key=lambda o: o["kind"])] != [o["x1"] for o in sorted(drawn, key=lambda o: o["kind"])],
                    "same_after_move": by_shape(moved) == by_shape(drawn),
                    "same_after_undo_of_move": by_shape(after_undo) == by_shape(drawn),
                    "same_after_undo_of_remove": handles(restored) == handles(drawn),
                    "after_undo_of_remove": handles(restored),
                }
    finally:
        session.end(quit_cleanly=False)
    after = {name: digest for name, digest in file_hashes(copy).items() if not name.lower().endswith(".htm")}
    session.check("files_unchanged", after == before, sorted(name for name in after if after.get(name) != before.get(name)))
    session.result["findings"] = findings.get("edits", {})
    results.append(session.finish())

    session = session_for("save")
    copy = copy_project(session, folder)
    project = copy / project_name
    second_all: list[dict[str, Any]] = []
    saved: list[dict[str, Any]] = []
    try:
        if session.launch(host_test=True):
            board = open_board(session, project)
            if board:
                second_all = probe(session, "all", board, "all")
                saved = probe(session, "draw", board, "draw", layer=PCB_PROBE_LAYER, union_name=HANDLE_UNION, grouping="messages")
                status, body = session.call("host_test_pcb_probe", {"document_path": board, "action": "save"}, token, timeout=120.0)
                session.check("saved", status == 200, body)
    finally:
        session.end(quit_cleanly=False)
    results.append(session.finish())

    session = session_for("reopen")
    try:
        if saved and session.launch(host_test=True):
            board = open_board(session, project)
            if board:
                third_all = probe(session, "all", board, "all")
                reopened = probe(session, "find", board, "find", union_name=HANDLE_UNION)
                fixture_first = handles(first_all)
                fixture_second = handles(second_all)
                saved_handles = set(handles(saved))
                fixture_third = sorted(h for h in handles(third_all) if h not in saved_handles)
                findings["sessions"] = {
                    "fixture_same_in_two_fresh_sessions": fixture_first == fixture_second,
                    "fixture_same_after_save_and_reopen": fixture_second == fixture_third,
                    "drawn_same_after_save_and_reopen": handles(reopened) == sorted(saved_handles),
                    "saved": sorted(saved_handles),
                    "after_reopen": handles(reopened),
                    "fixture_handles_differing_between_sessions": len(set(fixture_first) ^ set(fixture_second)),
                }
                findings["session3_all"] = handle_stats(third_all)
    finally:
        session.end(quit_cleanly=False)
    session.result["findings"] = findings.get("sessions", {})
    results.append(session.finish())

    (root / "findings.json").write_text(json.dumps(findings, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in findings.items() if key in ("edits", "sessions", "session1_all")}, indent=2))
    print(f"findings: {root / 'findings.json'}")
    return 1 if any(results) else 0


def run_schlib(args: argparse.Namespace) -> int:
    """Create a live .SchLib, author a multi-part symbol via @ref, update, delete, and verify readback."""
    label, folder, project_name = project_source(args.project)
    session = HostSession(args, f"schlib-{label}")
    token = read_token()
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("open_project", status == 200, body):
                return session.finish()
            status, created = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "AgentTest.SchLib", "kind": "schlib"},
                token,
                timeout=60.0,
            )
            if not session.check("create_schlib", status == 200 and created.get("kind") == "schlib", created):
                return session.finish()
            lib_path = created["document_path"]
            status, batch = session.call(
                "create_objects",
                {
                    "document_path": lib_path,
                    "units": "mil",
                    "objects": [
                        {
                            "kind": "pin",
                            "ref": "p1",
                            "parent": "@sym",
                            "location": {"x": -300, "y": 100},
                            "length": 200,
                            "rotation": 180,
                            "designator": "1",
                            "name": "VIN",
                            "electrical_type": "POWER",
                        },
                        {
                            "kind": "rectangle",
                            "parent": "@sym",
                            "corner1": {"x": -300, "y": -200},
                            "corner2": {"x": 300, "y": 200},
                            "color": "#800000",
                            "area_color": "#FFFFB0",
                            "filled": True,
                        },
                        {
                            "kind": "symbol",
                            "ref": "sym",
                            "name": "AGENT_LDO",
                            "designator": "U",
                            "comment": "3V3",
                            "description": "Host test LDO",
                            "part_count": 2,
                            "component_kind": "STANDARD",
                        },
                        {
                            "kind": "parameter",
                            "parent": "@p1",
                            "name": "PinNote",
                            "value": "InputSupply",
                            "hidden": True,
                        },
                        {
                            "kind": "footprint_link",
                            "parent": "@sym",
                            "model_name": "SOT-23-3",
                            "is_current": True,
                        },
                    ],
                },
                token,
                timeout=60.0,
            )
            session.check("schlib_batch_created", status == 200 and len(batch.get("created", [])) == 5, batch)
            if status == 200:
                status, queried = session.call("query_objects", {"document_path": lib_path, "units": "mil"}, token, timeout=60.0)
                objs = queried.get("objects", []) if status == 200 else []
                syms = [o for o in objs if o.get("kind") == "symbol"]
                pins = [o for o in objs if o.get("kind") == "pin"]
                fps = [o for o in objs if o.get("kind") == "footprint_link"]
                session.check("placeholder_replaced", len(syms) == 1 and syms[0].get("name") == "AGENT_LDO", syms)
                session.check("designator_normalized", bool(syms) and syms[0].get("designator") == "U?", syms)
                session.check("pin_hotspot_computed", bool(pins) and pins[0].get("hotspot") == {"x": -500.0, "y": 100.0}, pins)
                session.check("footprint_link_readback", len(fps) == 1 and fps[0].get("model_name") == "SOT-23-3", fps)
                if pins:
                    pid = pins[0]["id"]
                    status, upd = session.call(
                        "update_objects",
                        {
                            "document_path": lib_path,
                            "changes": [{"id": pid, "set": {"name": "VDD"}, "expect": {"name": "VIN"}}],
                        },
                        token,
                        timeout=60.0,
                    )
                    session.check("pin_updated", status == 200 and upd["updated"][0]["name"] == "VDD", upd)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_pcblib(args: argparse.Namespace) -> int:
    """Create a live .PcbLib, author a footprint with pads/silkscreen/keepout/3D body via @ref, update, and verify readback."""
    label, folder, project_name = project_source(args.project)
    session = HostSession(args, f"pcblib-{label}")
    token = read_token()
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("open_project", status == 200, body):
                return session.finish()
            status, created = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "AgentTest.PcbLib", "kind": "pcblib"},
                token,
                timeout=60.0,
            )
            if not session.check("create_pcblib", status == 200 and created.get("kind") == "pcblib", created):
                return session.finish()
            lib_path = created["document_path"]
            status, batch = session.call(
                "create_objects",
                {
                    "document_path": lib_path,
                    "units": "mm",
                    "objects": [
                        {"kind": "footprint", "ref": "fp", "name": "AGENT_R0603", "description": "Host test 0603", "height": 0.55},
                        {
                            "kind": "pad",
                            "parent": "@fp",
                            "layer": "TOP",
                            "location": {"x": -0.8, "y": 0.0},
                            "designator": "1",
                            "width": 0.9,
                            "height": 0.95,
                            "shape": "ROUNDED_RECTANGLE",
                            "corner_radius": 0.1,
                        },
                        {
                            "kind": "pad",
                            "parent": "@fp",
                            "layer": "TOP",
                            "location": {"x": 0.8, "y": 0.0},
                            "designator": "2",
                            "width": 0.9,
                            "height": 0.95,
                            "shape": "ROUNDED_RECTANGLE",
                            "corner_radius": 0.1,
                        },
                        {
                            "kind": "region",
                            "parent": "@fp",
                            "layer": "TOP",
                            "points": [
                                {"x": -0.3, "y": -0.3},
                                {"x": 0.3, "y": -0.3},
                                {"x": 0.3, "y": 0.3},
                                {"x": -0.3, "y": 0.3},
                            ],
                            "region_kind": "COPPER",
                            "is_keepout": True,
                        },
                        {
                            "kind": "body_3d",
                            "parent": "@fp",
                            "layer": "MECHANICAL13",
                            "points": [
                                {"x": -0.8, "y": -0.4},
                                {"x": 0.8, "y": -0.4},
                                {"x": 0.8, "y": 0.4},
                                {"x": -0.8, "y": 0.4},
                            ],
                            "standoff_height": 0.0,
                            "overall_height": 0.55,
                            "identifier": "BODY",
                        },
                    ],
                },
                token,
                timeout=60.0,
            )
            session.check("pcblib_batch_created", status == 200 and len(batch.get("created", [])) == 5, batch)
            if status == 200:
                status, queried = session.call("query_objects", {"document_path": lib_path, "units": "mm"}, token, timeout=60.0)
                objs = queried.get("objects", []) if status == 200 else []
                fps = [o for o in objs if o.get("kind") == "footprint"]
                pads = [o for o in objs if o.get("kind") == "pad"]
                regions = [o for o in objs if o.get("kind") == "region"]
                bodies = [o for o in objs if o.get("kind") == "body_3d"]
                session.check("placeholder_replaced", len(fps) == 1 and fps[0].get("name") == "AGENT_R0603", fps)
                session.check("pads_readback", len(pads) == 2 and pads[0].get("shape") == "ROUNDED_RECTANGLE", pads)
                session.check("body3d_readback", len(bodies) == 1 and bool(bodies[0].get("color")) and isinstance(bodies[0].get("location"), dict), bodies)
                if session.check("pcblib_has_region_and_body", bool(regions and bodies), objs):
                    new_reg_pts = [{"x": -0.4, "y": -0.4}, {"x": 0.4, "y": -0.4}, {"x": 0.4, "y": 0.4}, {"x": -0.4, "y": 0.4}]
                    body_loc = bodies[0]["location"]
                    moved_loc = {"x": round(body_loc["x"] + 0.5, 4), "y": round(body_loc["y"] + 0.25, 4)}
                    status, upd = session.call(
                        "update_objects",
                        {
                            "document_path": lib_path,
                            "units": "mm",
                            "changes": [
                                {"id": regions[0]["id"], "set": {"points": new_reg_pts}, "expect": {"points": regions[0]["points"]}},
                                {
                                    "id": bodies[0]["id"],
                                    "set": {"color": "#336699", "location": moved_loc},
                                    "expect": {"color": bodies[0]["color"], "location": body_loc},
                                },
                            ],
                        },
                        token,
                        timeout=60.0,
                    )
                    upd_by_id = {o["id"]: o for o in upd.get("updated", [])} if status == 200 else {}
                    upd_body = upd_by_id.get(bodies[0]["id"], {})
                    upd_loc = upd_body.get("location", {})
                    session.check(
                        "pcblib_region_points_and_body_updated",
                        status == 200
                        and len(upd_by_id.get(regions[0]["id"], {}).get("points", [])) == 4
                        and abs(upd_by_id[regions[0]["id"]]["points"][0]["x"] - (-0.4)) < 0.05
                        and upd_body.get("color", "").upper() == "#336699"
                        and abs(upd_loc.get("x", 0) - moved_loc["x"]) < 0.05
                        and abs(upd_loc.get("y", 0) - moved_loc["y"]) < 0.05,
                        upd,
                    )
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_sch_authoring(args: argparse.Namespace) -> int:
    """Test direct in-sheet component synthesis, sheet parameters, wiring, pin edits, and annotate_schematics."""
    label, folder, project_name = project_source(args.project)
    session = HostSession(args, f"sch-authoring-{label}")
    token = read_token()
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, body = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("open_project", status == 200, body):
                return session.finish()
            status, created = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "AgentSynth.SchDoc", "kind": "sheet"},
                token,
                timeout=60.0,
            )
            if not session.check("create_sheet", status == 200, created):
                return session.finish()
            sheet_path = created["document_path"]
            status, synth = session.call(
                "create_objects",
                {
                    "document_path": sheet_path,
                    "units": "mil",
                    "objects": [
                        {"kind": "parameter", "name": "SheetRev", "value": "A", "hidden": True},
                        {
                            "kind": "component",
                            "ref": "u1",
                            "location": {"x": 2000, "y": 2000},
                            "lib_reference": "SYNTH_LDO",
                            "designator": "U?",
                            "comment": "3V3",
                            "pins_moveable": True,
                        },
                        {
                            "kind": "rectangle",
                            "parent": "@u1",
                            "corner1": {"x": 1800, "y": 1800},
                            "corner2": {"x": 2200, "y": 2200},
                            "filled": True,
                        },
                        {
                            "kind": "pin",
                            "parent": "@u1",
                            "location": {"x": 1800, "y": 2000},
                            "length": 200,
                            "rotation": 180,
                            "designator": "1",
                            "name": "IN",
                            "electrical_type": "INPUT",
                        },
                        {
                            "kind": "pin",
                            "parent": "@u1",
                            "location": {"x": 2200, "y": 2000},
                            "length": 200,
                            "rotation": 0,
                            "designator": "2",
                            "name": "OUT",
                            "electrical_type": "OUTPUT",
                        },
                        {"kind": "wire", "points": [{"x": 1600, "y": 2000}, {"x": 1400, "y": 2000}]},
                        {"kind": "net_label", "location": {"x": 1400, "y": 2000}, "text": "VIN_3V3"},
                    ],
                },
                token,
                timeout=60.0,
            )
            session.check("direct_in_sheet_synth", status == 200 and len(synth.get("created", [])) == 7, synth)
            if status == 200:
                created_objs = synth.get("created", [])
                rect_obj = next((o for o in created_objs if o.get("kind") == "rectangle"), None)
                pin_obj = next((o for o in created_objs if o.get("kind") == "pin"), None)
                if session.check("sch_synth_has_rect_and_pin", bool(rect_obj and pin_obj), created_objs):
                    assert rect_obj is not None and pin_obj is not None
                    status, child_upd = session.call(
                        "update_objects",
                        {
                            "document_path": sheet_path,
                            "units": "mil",
                            "changes": [
                                {
                                    "id": rect_obj["id"],
                                    "set": {"corner2": {"x": 2300, "y": 2300}, "color": "#0000FF"},
                                    "expect": {"corner2": rect_obj["corner2"], "color": rect_obj["color"]},
                                },
                                {
                                    "id": pin_obj["id"],
                                    "set": {"symbol_outer": "DOT", "locked": True},
                                    "expect": {"symbol_outer": "", "locked": False},
                                },
                            ],
                        },
                        token,
                        timeout=60.0,
                    )
                    by_id = {o["id"]: o for o in child_upd.get("updated", [])} if status == 200 else {}
                    session.check(
                        "sheet_child_rect_and_pin_updated",
                        status == 200
                        and by_id.get(rect_obj["id"], {}).get("corner2") == {"x": 2300, "y": 2300}
                        and by_id.get(pin_obj["id"], {}).get("symbol_outer") == "DOT"
                        and by_id.get(pin_obj["id"], {}).get("locked") is True,
                        child_upd,
                    )
                    status, locked_refuse = session.call(
                        "update_objects",
                        {
                            "document_path": sheet_path,
                            "units": "mil",
                            "changes": [{"id": pin_obj["id"], "set": {"name": "BLOCKED"}, "expect": {"name": pin_obj["name"]}}],
                        },
                        token,
                        timeout=60.0,
                    )
                    session.check("sheet_locked_pin_refused", status == 409 and "locked" in locked_refuse.get("message", "").lower(), locked_refuse)
                    status, unlock_upd = session.call(
                        "update_objects",
                        {
                            "document_path": sheet_path,
                            "units": "mil",
                            "changes": [{"id": pin_obj["id"], "set": {"locked": False, "symbol_outer": ""}, "expect": {"locked": True, "symbol_outer": "DOT"}}],
                        },
                        token,
                        timeout=60.0,
                    )
                    unlocked_pin = unlock_upd.get("updated", [{}])[0] if status == 200 else {}
                    session.check(
                        "sheet_pin_unlocked_and_symbol_cleared",
                        status == 200 and unlocked_pin.get("locked") is False and not unlocked_pin.get("symbol_outer"),
                        unlock_upd,
                    )
            status, ann = session.call(
                "annotate_schematics",
                {"project_path": str(project), "sheets": [sheet_path]},
                token,
                timeout=60.0,
            )
            session.check("annotate_assigned", status == 200 and len(ann.get("assigned", [])) >= 1, ann)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_pcb_authoring(args: argparse.Namespace) -> int:
    session = HostSession(args, "pcb-authoring")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("project_open", status == 200, opened):
                return session.finish()
            status, created = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "AgentLayout.PcbDoc", "kind": "board"},
                token,
                timeout=60.0,
            )
            if not session.check("create_board", status == 200, created):
                return session.finish()
            board_path = created["document_path"]
            status, batch = session.call(
                "create_objects",
                {
                    "document_path": board_path,
                    "units": "mm",
                    "objects": [
                        {
                            "kind": "board_outline",
                            "points": [{"x": 0, "y": 0}, {"x": 50, "y": 0}, {"x": 50, "y": 30}, {"x": 0, "y": 30}],
                        },
                        {
                            "kind": "component",
                            "ref": "r1",
                            "designator": "R1",
                            "comment": "10k",
                            "footprint": "SYNTH_0603",
                            "location": {"x": 15, "y": 15},
                        },
                        {
                            "kind": "pad",
                            "parent": "@r1",
                            "layer": "TOP",
                            "designator": "1",
                            "location": {"x": -0.8, "y": 0},
                            "width": 0.9,
                            "height": 0.9,
                            "net": "VIN",
                        },
                        {
                            "kind": "track",
                            "layer": "TOP",
                            "net": "VIN",
                            "start": {"x": 14.2, "y": 15},
                            "end": {"x": 25, "y": 15},
                            "line_width": 0.3,
                        },
                        {
                            "kind": "via",
                            "net": "VIN",
                            "location": {"x": 25, "y": 15},
                            "diameter": 0.8,
                            "hole": 0.4,
                        },
                        {
                            "kind": "polygon",
                            "layer": "BOTTOM",
                            "net": "GND",
                            "name": "GND_BOT",
                            "points": [{"x": 2, "y": 2}, {"x": 48, "y": 2}, {"x": 48, "y": 28}, {"x": 2, "y": 28}],
                        },
                    ],
                },
                token,
                timeout=60.0,
            )
            session.check("pcb_batch_create", status == 200 and len(batch.get("created", [])) == 6, batch)
            synth_pad = next((o for o in batch.get("created", []) if o.get("kind") == "pad"), {})
            pad_loc = synth_pad.get("location", {})
            session.check(
                "synth_pad_component_relative_position",
                abs(pad_loc.get("x", 0) - 14.2) < 0.05 and abs(pad_loc.get("y", 0) - 15.0) < 0.05,
                synth_pad,
            )
            status, repour = session.call(
                "repour_polygons",
                {"document_path": board_path, "polygons": ["GND_BOT"]},
                token,
                timeout=60.0,
            )
            session.check("repour_polygon", status == 200 and repour.get("repoured_count") == 1, repour)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_verification(args: argparse.Namespace) -> int:
    session = HostSession(args, "verification")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("project_open", status == 200, opened):
                return session.finish()
            status, docs = session.call("list_project_documents", {"project_path": str(project)}, token)
            boards = [d["path"] for d in docs.get("documents", []) if d.get("kind") == "PCB"] if status == 200 else []
            if session.check("board_present", bool(boards), docs):
                board_path = boards[0]
                status, rules = session.call("manage_design_rules", {"document_path": board_path, "action": "list"}, token)
                session.check("list_rules", status == 200 and isinstance(rules.get("rules"), list), rules)
                status, created_rule = session.call(
                    "manage_design_rules",
                    {
                        "document_path": board_path,
                        "action": "create",
                        "units": "mil",
                        "rule": {"name": "AM_Test_Clearance", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 8.0},
                    },
                    token,
                )
                session.check("create_rule", status == 200 and len(created_rule.get("rules", [])) == 1, created_rule)
                status, drc = session.call("run_drc", {"document_path": board_path, "limit": 50}, token, timeout=120.0)
                session.check("run_drc", status == 200 and "total_violations" in drc, drc)
                status, unrouted = session.call("get_unrouted", {"document_path": board_path, "limit": 50}, token)
                session.check("get_unrouted", status == 200 and "total_unrouted" in unrouted, unrouted)
            status, pset = session.call(
                "manage_project_parameters",
                {"project_path": str(project), "action": "set", "parameters": [{"name": "AM_Rev", "value": "A1"}]},
                token,
            )
            session.check("set_project_param", status == 200 and any(p["name"] == "AM_Rev" and p["value"] == "A1" for p in pset.get("parameters", [])), pset)
            status, vcreate = session.call(
                "manage_project_variants",
                {"project_path": str(project), "action": "create_variant", "variant_name": "AM_DNP_Test"},
                token,
            )
            session.check("create_variant", status == 200 and any(v["description"] == "AM_DNP_Test" for v in vcreate.get("variants", [])), vcreate)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_visual(args: argparse.Namespace) -> int:
    session = HostSession(args, "visual")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    project = copy / project_name
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("project_open", status == 200, opened):
                return session.finish()
            status, docs = session.call("list_project_documents", {"project_path": str(project)}, token)
            sheets = [d["path"] for d in docs.get("documents", []) if d.get("kind") == "SCH"] if status == 200 else []
            boards = [d["path"] for d in docs.get("documents", []) if d.get("kind") == "PCB"] if status == 200 else []
            if sheets:
                out_png = copy / "capture_sheet.png"
                status, cap = session.call(
                    "capture_view",
                    {"document_path": sheets[0], "mode": "vector", "max_width": 800, "max_height": 600, "output_path": str(out_png)},
                    token,
                    timeout=60.0,
                )
                session.check("capture_sheet", status == 200 and cap.get("bytes", 0) > 100 and out_png.exists(), cap)
            if boards:
                out_png = copy / "capture_board.png"
                status, cap = session.call(
                    "capture_view",
                    {"document_path": boards[0], "mode": "auto", "max_width": 800, "max_height": 600, "output_path": str(out_png)},
                    token,
                    timeout=60.0,
                )
                session.check("capture_board", status == 200 and cap.get("bytes", 0) > 100 and out_png.exists(), cap)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_multiboard(args: argparse.Namespace) -> int:
    session = HostSession(args, "multiboard")
    token = read_token()
    fixture_dir = FIXTURES / "multiboard_minimal"
    copy = copy_project(session, fixture_dir)
    project = copy / "MultiBoardDemo.PrjMbd"
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("mb_project_open", status == 200, opened):
                return session.finish()
            status, mbs = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "System.MbsDoc", "kind": "mbs"},
                token,
                timeout=60.0,
            )
            session.check("create_mbs", status == 200, mbs)
            if status == 200:
                status, q = session.call("query_objects", {"document_path": mbs["document_path"]}, token, timeout=60.0)
                session.check("query_mbs", status == 200 and q.get("document", {}).get("kind") == "mbs", q)
            status, mba = session.call(
                "create_document",
                {"project_path": str(project), "file_name": "Assembly.MbaDoc", "kind": "mba"},
                token,
                timeout=60.0,
            )
            session.check("create_mba", status == 200, mba)
            if status == 200:
                status, q = session.call("query_objects", {"document_path": mba["document_path"], "units": "mm"}, token, timeout=60.0)
                session.check("query_mba", status == 200 and q.get("document", {}).get("kind") == "mba", q)
    finally:
        # Authoring suites intentionally leave newly created/edited documents unsaved in memory.
        session.end(quit_cleanly=False)
    return session.finish()


def run_design_rules(args: argparse.Namespace) -> int:
    """Comprehensive headless hidden-desktop verification for manage_design_rules,
    manage_pcb_classes, manage_drc_options, UTF-8 rule bundle export/import,
    dry_run/delete verification, and fresh-session save/reopen persistence."""
    session = HostSession(args, "design-rules")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    project = copy / project_name
    board_path = ""
    saved_ok = False
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("project_open", status == 200, opened):
                return session.finish()
            status, docs = session.call("list_project_documents", {"project_path": str(project)}, token)
            boards = [d["path"] for d in docs.get("documents", []) if d.get("kind") == "PCB"] if status == 200 else []
            if not session.check("has_pcb_document", bool(boards), docs):
                return session.finish()
            board_path = boards[0]

            # Discover real board nets & layers via get_routing_context so tests use genuine fixture names.
            status, rctx = session.call(
                "get_routing_context",
                {"document_path": board_path, "units": "mil", "include_rules": True, "refresh": False},
                token,
                timeout=60.0,
            )
            if not session.check("routing_context", status == 200 and len(rctx.get("nets", [])) >= 4, rctx):
                return session.finish()
            net_names = [n["name"] for n in rctx.get("nets", []) if n.get("name")]
            n0, n1, n2, n3 = net_names[0], net_names[1], net_names[2], net_names[3]

            # 1. manage_pcb_classes: list, create/update Net & Layer classes, Diff Pair & Diff Pair class, refusals.
            status, cl_list = session.call("manage_pcb_classes", {"document_path": board_path, "action": "list"}, token)
            session.check("classes_list", status == 200 and cl_list.get("type") == "agent_monkey.pcb_classes", cl_list)

            status, cl_pwr = session.call(
                "manage_pcb_classes",
                {
                    "document_path": board_path,
                    "action": "create_class",
                    "pcb_class": {"name": "AM_PWR", "member_kind": "NET", "members": [n0, n1]},
                },
                token,
            )
            pwr_members = (cl_pwr.get("classes") or [{}])[0].get("members", [])
            session.check("create_net_class", status == 200 and n0 in pwr_members and n1 in pwr_members, cl_pwr)

            status, cl_upd = session.call(
                "manage_pcb_classes",
                {
                    "document_path": board_path,
                    "action": "update_class",
                    "pcb_class": {"name": "AM_PWR", "member_kind": "NET", "add_members": [n2], "remove_members": [n1]},
                },
                token,
            )
            upd_members = (cl_upd.get("classes") or [{}])[0].get("members", [])
            session.check("update_net_class", status == 200 and n0 in upd_members and n2 in upd_members and n1 not in upd_members, cl_upd)

            # Layer class create + remove_members using display-name alias ("Top Layer" -> "TOP").
            status_lc1, lc1 = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "create_class", "pcb_class": {"name": "AM_LAYERS", "member_kind": "LAYER", "members": ["TOP", "BOTTOM"]}},
                token,
            )
            status_lc2, lc2 = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "update_class", "target": "AM_LAYERS", "pcb_class": {"member_kind": "LAYER", "remove_members": ["Top Layer"]}},
                token,
            )
            lc2_members = (lc2.get("classes") or [{}])[0].get("members", [])
            session.check("layer_class_alias_remove", status_lc1 == 200 and status_lc2 == 200 and "TOP" not in lc2_members and "BOTTOM" in lc2_members, {"lc1": lc1, "lc2": lc2})
            session.call("manage_pcb_classes", {"document_path": board_path, "action": "delete_class", "target": "AM_LAYERS", "pcb_class": {"member_kind": "LAYER"}}, token)

            status, dp_cr = session.call(
                "manage_pcb_classes",
                {
                    "document_path": board_path,
                    "action": "create_diff_pair",
                    "diff_pair": {"name": "AM_TEST_DP", "positive_net": n1, "negative_net": n3},
                },
                token,
            )
            dp_rec = (dp_cr.get("diff_pairs") or [{}])[0]
            session.check("create_diff_pair", status == 200 and dp_rec.get("name") == "AM_TEST_DP" and dp_rec.get("positive_net") == n1 and dp_rec.get("negative_net") == n3, dp_cr)

            # Conflicting net already claimed by AM_TEST_DP must be refused.
            st_dp_conf, dp_conf = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "create_diff_pair", "diff_pair": {"name": "AM_CONF_DP", "positive_net": n1, "negative_net": n0}},
                token,
            )
            session.check("refuse_conflicting_diff_pair_net", 400 <= st_dp_conf < 500, dp_conf)

            status, dp_cls = session.call(
                "manage_pcb_classes",
                {
                    "document_path": board_path,
                    "action": "create_class",
                    "pcb_class": {"name": "AM_DP_90", "member_kind": "DIFFERENTIAL_PAIR", "members": ["AM_TEST_DP"]},
                },
                token,
            )
            session.check("create_diff_pair_class", status == 200 and "AM_TEST_DP" in (dp_cls.get("classes") or [{}])[0].get("members", []), dp_cls)

            # Negative refusals on classes / diff pairs (must be 4xx, never modal).
            st_bad_dp, bad_dp = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "create_diff_pair", "diff_pair": {"name": "AM_BAD_DP", "positive_net": n0, "negative_net": n0}},
                token,
            )
            session.check("refuse_same_net_diff_pair", 400 <= st_bad_dp < 500, bad_dp)

            st_bad_super, bad_super = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "delete_class", "target": "All Nets"},
                token,
            )
            session.check("refuse_delete_super_class", 400 <= st_bad_super < 500, bad_super)

            st_bad_mk, bad_mk = session.call(
                "manage_pcb_classes",
                {"document_path": board_path, "action": "delete_class", "target": "AM_PWR", "pcb_class": {"member_kind": "BOGUS_KIND"}},
                token,
            )
            session.check("refuse_invalid_class_member_kind_filter", 400 <= st_bad_mk < 500, bad_mk)

            # 2. Core routing rules: per-layer WIDTH, merged-bounds refusal, per-layer DIFF PAIR, VIA STYLE, CLEARANCE MATRIX.
            status, w_cr = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "create",
                    "units": "mil",
                    "rule": {
                        "name": "AM_PerLayer_Width",
                        "rule_kind": "WIDTH",
                        "scope1": "InNetClass('AM_PWR')",
                        "priority": 1,
                        "min_width": 8.0,
                        "preferred_width": 12.0,
                        "max_width": 30.0,
                        "layer_values": [
                            {"layer": "TOP", "min_width": 10.0, "preferred_width": 15.0, "max_width": 35.0},
                            {"layer": "BOTTOM", "min_width": 6.0, "preferred_width": 9.0, "max_width": 25.0},
                        ],
                    },
                },
                token,
            )
            w_rec = (w_cr.get("rules") or [{}])[0]
            w_layers = {lv["layer"]: lv for lv in w_rec.get("layer_values", [])}
            session.check(
                "per_layer_width_create",
                status == 200
                and abs(w_layers.get("TOP", {}).get("preferred_width", 0) - 15.0) < 0.05
                and abs(w_layers.get("BOTTOM", {}).get("preferred_width", 0) - 9.0) < 0.05
                and any("PCB:Undo" in n for n in w_cr.get("notes", [])),
                w_cr,
            )

            # Partial-update bound inversion against existing preferred_width (including non-TOP layer) must be refused!
            st_inv, inv_body = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "update",
                    "units": "mil",
                    "rule": {"name": "AM_PerLayer_Width", "min_width": 11.0},
                },
                token,
            )
            session.check("refuse_partial_bound_inversion", 400 <= st_inv < 500, inv_body)

            # Invalid setting key, invalid enum, and rule_kind change on update must be refused upfront.
            st_bad_set, bad_set = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "update", "rule": {"name": "AM_PerLayer_Width", "settings": {"nonexistent_key": 1}}},
                token,
            )
            st_bad_kind, bad_kind = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "update", "target": "AM_PerLayer_Width", "rule": {"rule_kind": "CLEARANCE"}},
                token,
            )
            session.check("refuse_invalid_setting_and_kind_change", 400 <= st_bad_set < 500 and 400 <= st_bad_kind < 500, {"bad_set": bad_set, "bad_kind": bad_kind})

            status, dp_rule = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "create",
                    "units": "mil",
                    "rule": {
                        "name": "AM_DiffPair_90",
                        "rule_kind": "DIFFERENTIAL_PAIRS_ROUTING",
                        "scope1": "InDifferentialPairClass('AM_DP_90')",
                        "min_width": 4.0,
                        "preferred_width": 5.0,
                        "max_width": 7.0,
                        "min_gap": 4.5,
                        "preferred_gap": 5.5,
                        "max_gap": 8.0,
                        "layer_values": [
                            {"layer": "TOP", "min_width": 4.5, "preferred_width": 5.5, "max_width": 7.5, "min_gap": 5.0, "preferred_gap": 6.0, "max_gap": 9.0},
                            {"layer": "BOTTOM", "min_width": 4.0, "preferred_width": 4.8, "max_width": 6.5, "min_gap": 4.5, "preferred_gap": 5.2, "max_gap": 7.5},
                        ],
                        "settings": {"max_uncoupled_length": 25.0},
                    },
                },
                token,
            )
            dpr = (dp_rule.get("rules") or [{}])[0]
            dp_layers = {lv["layer"]: lv for lv in dpr.get("layer_values", [])}
            session.check(
                "per_layer_diff_pair_create",
                status == 200
                and abs(dp_layers.get("TOP", {}).get("preferred_gap", 0) - 6.0) < 0.05
                and abs(dp_layers.get("BOTTOM", {}).get("preferred_gap", 0) - 5.2) < 0.05
                and abs(dpr.get("settings", {}).get("max_uncoupled_length", 0) - 25.0) < 0.1,
                dp_rule,
            )

            status, via_cr = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "create",
                    "units": "mil",
                    "rule": {
                        "name": "AM_Via_Orig",
                        "rule_kind": "ROUTING_VIA_STYLE",
                        "scope1": "All",
                        "comment": "Line 1\nLine 2 multi-line comment",
                        "min_hole": 8.0,
                        "preferred_hole": 10.0,
                        "max_hole": 24.0,
                        "min_diameter": 18.0,
                        "preferred_diameter": 22.0,
                        "max_diameter": 45.0,
                        "settings": {"via_style": "THRU_HOLE"},
                    },
                },
                token,
            )
            vrec = (via_cr.get("rules") or [{}])[0]
            session.check(
                "via_style_create",
                status == 200 and abs(vrec.get("preferred_hole", 0) - 10.0) < 0.05 and vrec.get("settings", {}).get("via_style") == "THRU_HOLE",
                via_cr,
            )

            # Rename via target + rule.name AND update preferred dimensions.
            status, via_upd = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "update",
                    "target": "AM_Via_Orig",
                    "units": "mil",
                    "rule": {"name": "AM_Via_Test", "preferred_hole": 12.0, "preferred_diameter": 24.0},
                },
                token,
            )
            vurec = (via_upd.get("rules") or [{}])[0]
            session.check("via_style_rename_and_update", status == 200 and vurec.get("name") == "AM_Via_Test" and abs(vurec.get("preferred_hole", 0) - 12.0) < 0.05, via_upd)

            status, cl_mat = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "create",
                    "units": "mil",
                    "rule": {
                        "name": "AM_Clearance_Matrix",
                        "rule_kind": "CLEARANCE",
                        "scope1": "All",
                        "scope2": "All",
                        "clearance": 6.0,
                        "settings": {"ignore_pad_to_pad": True, "is_matrix": True},
                        "clearance_matrix": [
                            {"object1": "TRACK", "object2": "POLY", "clearance": 12.0},
                            {"object1": "VIA", "object2": "SMD_PAD", "clearance": 9.0},
                        ],
                    },
                },
                token,
            )
            cmrec = (cl_mat.get("rules") or [{}])[0]
            cm_cells = {(c["object1"], c["object2"]): c["clearance"] for c in cmrec.get("clearance_matrix", [])}
            tr_poly = cm_cells.get(("TRACK", "POLY"), cm_cells.get(("POLY", "TRACK"), 0))
            via_smd = cm_cells.get(("SMD_PAD", "VIA"), cm_cells.get(("VIA", "SMD_PAD"), 0))
            session.check(
                "clearance_matrix_create",
                status == 200 and cmrec.get("settings", {}).get("is_matrix") is True and abs(tr_poly - 12.0) < 0.05 and abs(via_smd - 9.0) < 0.05,
                cl_mat,
            )

            # 3. Rule priorities + reorder (verify exact priority numbers 1 and 2) + invalid scope expression refusal.
            status, cl_a = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "rule": {"name": "AM_Cl_A", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 7.0}},
                token,
            )
            status2, cl_b = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "rule": {"name": "AM_Cl_B", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 8.0, "priority": 1}},
                token,
            )
            session.check("priority_create_two_rules", status == 200 and status2 == 200 and (cl_b.get("rules") or [{}])[0].get("priority") == 1, {"a": cl_a, "b": cl_b})

            status, reord = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "reorder", "rule_kind": "CLEARANCE", "rule_order": ["AM_Cl_A", "AM_Cl_B"]},
                token,
            )
            reord_by_name = {r["name"]: r["priority"] for r in reord.get("rules", [])}
            session.check(
                "reorder_clearance_rules",
                status == 200 and reord_by_name.get("AM_Cl_A") == 1 and reord_by_name.get("AM_Cl_B") == 2,
                reord,
            )

            st_bad_q, bad_q = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "rule": {"name": "AM_BadQuery", "rule_kind": "CLEARANCE", "scope1": "InNet(((", "scope2": "All", "clearance": 6.0}},
                token,
            )
            session.check("refuse_invalid_scope_query", 400 <= st_bad_q < 500, bad_q)

            # 4. DFM, Pour, Mask, Routing, Fanout & High-Speed typed codecs with value readback verification.
            typed_specs = [
                ("AM_PolyConn", "POLYGON_CONNECT_STYLE", {"settings": {"connect_style": "RELIEF", "relief_air_gap": 10.0, "relief_conductor_width": 12.0, "relief_entries": 4, "relief_angle": "45", "via_connect_style": "DIRECT"}}),
                ("AM_SolderMask", "SOLDER_MASK_EXPANSION", {"settings": {"expansion": 4.0, "expansion_bottom": 3.5, "use_separate_expansions": True, "tenting_top": True}}),
                ("AM_PasteMask", "PASTE_MASK_EXPANSION", {"settings": {"use_percent": True, "percent": -10.0}}),
                ("AM_H2H", "HOLE_TO_HOLE_CLEARANCE", {"clearance": 15.0, "settings": {"allow_stacked_micro_vias": False}}),
                ("AM_BoardEdge", "BOARD_OUTLINE_CLEARANCE", {"clearance": 20.0}),
                ("AM_Annular", "MINIMUM_ANNULAR_RING", {"settings": {"min_annular_ring": 5.0}}),
                ("AM_Sliver", "MINIMUM_SOLDER_MASK_SLIVER", {"settings": {"min_solder_mask_sliver": 4.0}}),
                ("AM_SilkMask", "SILK_TO_SOLDER_MASK_CLEARANCE", {"clearance": 5.0, "settings": {"clearance_to_exposed_copper": True}}),
                ("AM_SilkSilk", "SILK_TO_SILK_CLEARANCE", {"clearance": 6.0}),
                ("AM_HoleSize", "MAX_MIN_HOLE_SIZE", {"min_hole": 8.0, "max_hole": 200.0, "settings": {"absolute_values": True}}),
                ("AM_RouteLayers", "ROUTING_LAYERS", {"routing_layers": {"TOP": True, "BOTTOM": False}}),
                ("AM_CornerStyle", "ROUTING_CORNER_STYLE", {"settings": {"style": "45", "min_setback": 5.0, "max_setback": 20.0}}),
                ("AM_MatchedLen", "MATCHED_LENGTHS", {"settings": {"tolerance": 50.0, "style": "45", "amplitude": 25.0, "gap": 15.0}}),
                ("AM_MaxMinLen", "MAX_MIN_LENGTH", {"settings": {"min_length": 100.0, "max_length": 5000.0}}),
                ("AM_CompClear", "COMPONENT_CLEARANCE", {"settings": {"gap": 10.0, "vertical_gap": 15.0, "collision_check_mode": "FULL"}}),
                ("AM_Height", "MAX_MIN_HEIGHT", {"settings": {"min_height": 0.0, "preferred_height": 100.0, "max_height": 500.0}}),
                ("AM_ShortOk", "SHORT_CIRCUIT", {"settings": {"allowed": True}}),
                ("AM_Creepage", "CREEPAGE", {"settings": {"check_distance": 40.0, "apply_to_polygon_pour": True}}),
                ("AM_Fanout", "FANOUT_CONTROL", {"settings": {"fanout_style": "STAGGERED", "fanout_direction": "OUT_ONLY", "bga_fanout_via_mode": "CENTERED"}}),
            ]
            typed_failures = []
            created_by_name: dict[str, dict[str, Any]] = {}
            for rname, rkind, extra in typed_specs:
                rule_payload: dict[str, Any] = {"name": rname, "rule_kind": rkind, "scope1": "All"}
                if rkind in ("CLEARANCE", "HOLE_TO_HOLE_CLEARANCE", "COMPONENT_CLEARANCE", "CREEPAGE", "SHORT_CIRCUIT", "SILK_TO_SOLDER_MASK_CLEARANCE", "SILK_TO_SILK_CLEARANCE"):
                    rule_payload["scope2"] = "All"
                rule_payload.update(extra)
                st, res = session.call("manage_design_rules", {"document_path": board_path, "action": "create", "units": "mil", "rule": rule_payload}, token)
                if st != 200 or not res.get("rules"):
                    typed_failures.append({"name": rname, "kind": rkind, "status": st, "res": res})
                else:
                    created_by_name[rname] = res["rules"][0]
            session.check("typed_dfm_pour_mask_highspeed_codecs", len(typed_failures) == 0, typed_failures)

            # Verify readback values across multiple typed codecs (pour per-type, mask, paste, DFM, routing layers, fanout, creepage).
            poly_s = created_by_name.get("AM_PolyConn", {}).get("settings", {})
            sm_s = created_by_name.get("AM_SolderMask", {}).get("settings", {})
            pm_s = created_by_name.get("AM_PasteMask", {}).get("settings", {})
            fo_s = created_by_name.get("AM_Fanout", {}).get("settings", {})
            cr_s = created_by_name.get("AM_Creepage", {}).get("settings", {})
            rl_m = created_by_name.get("AM_RouteLayers", {}).get("routing_layers", {})
            session.check(
                "typed_codec_readback_values",
                poly_s.get("connect_style") == "RELIEF"
                and poly_s.get("via_connect_style") == "DIRECT"
                and rl_m.get("TOP") is True
                and rl_m.get("BOTTOM") is False
                and abs(sm_s.get("expansion", 0) - 4.0) < 0.05
                and sm_s.get("tenting_top") is True
                and abs(pm_s.get("percent", 0) - (-10.0)) < 0.05
                and abs(created_by_name.get("AM_H2H", {}).get("clearance", 0) - 15.0) < 0.05
                and abs(created_by_name.get("AM_HoleSize", {}).get("max_hole", 0) - 200.0) < 0.05
                and fo_s.get("fanout_style") == "STAGGERED"
                and fo_s.get("fanout_direction") == "OUT_ONLY"
                and fo_s.get("bga_fanout_via_mode") == "CENTERED"
                and abs(cr_s.get("check_distance", 0) - 40.0) < 0.05,
                {"poly": poly_s, "sm": sm_s, "pm": pm_s, "fo": fo_s, "cr": cr_s, "rl": rl_m},
            )

            # 5. Universal raw_parameters read/write + protected key refusal.
            status, raw_list = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "list", "units": "mil", "rule_kinds": ["CLEARANCE"], "include_raw_parameters": True},
                token,
            )
            session.check("raw_parameters_readback", status == 200 and any(bool(r.get("raw_parameters")) for r in raw_list.get("rules", [])), raw_list)

            status, raw_cr = session.call(
                "manage_design_rules",
                {
                    "document_path": board_path,
                    "action": "create",
                    "units": "mil",
                    "include_raw_parameters": True,
                    "rule": {
                        "name": "AM_RawViaCount",
                        "rule_kind": "MAXIMUM_VIA_COUNT",
                        "scope1": "All",
                        "raw_parameters": {"LIMIT": "6"},
                    },
                },
                token,
            )
            raw_rec = (raw_cr.get("rules") or [{}])[0]
            session.check("raw_parameters_write", status == 200 and raw_rec.get("settings", {}).get("limit") == 6, raw_cr)

            st_prot, prot_res = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "update", "rule": {"name": "AM_RawViaCount", "raw_parameters": {"UNIQUEID": "BAD"}}},
                token,
            )
            session.check("refuse_protected_raw_parameter", 400 <= st_prot < 500, prot_res)

            # 6. manage_drc_options (including empty TRuleSet round-trip!) + live run_drc verification.
            status, drc_get = session.call("manage_drc_options", {"document_path": board_path, "action": "get"}, token)
            session.check("drc_options_get", status == 200 and isinstance(drc_get.get("options", {}).get("batch_rules"), list), drc_get)

            status_empty, drc_empty = session.call(
                "manage_drc_options",
                {"document_path": board_path, "action": "update", "online_rules": []},
                token,
            )
            session.check(
                "drc_options_empty_ruleset",
                status_empty == 200 and drc_empty.get("options", {}).get("online_rules") == [],
                drc_empty,
            )

            status, drc_upd = session.call(
                "manage_drc_options",
                {
                    "document_path": board_path,
                    "action": "update",
                    "max_violation_count": 750,
                    "enable_batch_rules": ["CLEARANCE", "WIDTH"],
                    "enable_online_rules": ["CLEARANCE"],
                },
                token,
            )
            dopts = drc_upd.get("options", {})
            session.check(
                "drc_options_update",
                status == 200 and dopts.get("max_violation_count") == 750 and "CLEARANCE" in dopts.get("batch_rules", []) and "CLEARANCE" in dopts.get("online_rules", []),
                drc_upd,
            )

            # Live DRC reacts to a deliberately tightened clearance rule.
            status, drc_base = session.call("run_drc", {"document_path": board_path, "rule_kinds": ["CLEARANCE"], "limit": 500}, token, timeout=120.0)
            base_v = drc_base.get("total_violations", 0)
            status_t, _ = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "rule": {"name": "AM_Tight_50mil", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 50.0, "priority": 1}},
                token,
            )
            status_d2, drc_tight = session.call("run_drc", {"document_path": board_path, "rule_kinds": ["CLEARANCE"], "limit": 500}, token, timeout=120.0)
            tight_v = drc_tight.get("total_violations", 0)
            session.call("manage_design_rules", {"document_path": board_path, "action": "delete", "target": "AM_Tight_50mil"}, token)
            session.check("drc_reacts_to_rule_edit", status == 200 and status_t == 200 and status_d2 == 200 and tight_v > base_v, {"base": base_v, "tight": tight_v})

            # 7. Bulk UTF-8 rule bundle export/import (multi-line comment + restored field values + binary OLE refusal).
            rul_path = str(copy / "exported_rules.RUL")
            status, exp = session.call("manage_design_rules", {"document_path": board_path, "action": "export_rul", "file_path": rul_path}, token)
            session.check("export_rul", status == 200 and Path(rul_path).is_file() and Path(rul_path).stat().st_size > 100, exp)

            session.call("manage_design_rules", {"document_path": board_path, "action": "delete", "target": "AM_Via_Test"}, token)
            status, imp = session.call("manage_design_rules", {"document_path": board_path, "action": "import_rul", "file_path": rul_path, "units": "mil"}, token, timeout=60.0)
            imp_by_name = {r["name"]: r for r in imp.get("rules", [])}
            restored_via = imp_by_name.get("AM_Via_Test", {})
            session.check(
                "import_rul_restores_deleted_rule_and_values",
                status == 200
                and abs(restored_via.get("preferred_hole", 0) - 12.0) < 0.05
                and "Line 2" in restored_via.get("comment", ""),
                {"status": status, "restored_via": restored_via, "notes": imp.get("notes")},
            )

            ole_path = copy / "fake_binary.RUL"
            ole_path.write_bytes(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 32)
            st_ole, ole_res = session.call("manage_design_rules", {"document_path": board_path, "action": "import_rul", "file_path": str(ole_path)}, token)
            session.check("refuse_binary_ole_rul", 400 <= st_ole < 500, ole_res)

            # 8. Dry-run non-mutation + delete verification (Altium's PCB:Undo tracks geometric primitives, not IPCB_Rule objects).
            status_dr, dry_res = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "dry_run": True, "rule": {"name": "AM_DryRun_Rule", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 9.0}},
                token,
            )
            status_l1, after_dry = session.call("manage_design_rules", {"document_path": board_path, "action": "list", "rule_kinds": ["CLEARANCE"]}, token)
            dry_names = [r["name"] for r in after_dry.get("rules", [])]
            session.check("dry_run_create_leaves_rules_unchanged", status_dr == 200 and dry_res.get("dry_run") is True and status_l1 == 200 and "AM_DryRun_Rule" not in dry_names, {"dry": dry_res, "after": dry_names})

            status_c, _ = session.call(
                "manage_design_rules",
                {"document_path": board_path, "action": "create", "units": "mil", "rule": {"name": "AM_Temp_Delete", "rule_kind": "CLEARANCE", "scope1": "All", "scope2": "All", "clearance": 9.0}},
                token,
            )
            status_d, del_res = session.call("manage_design_rules", {"document_path": board_path, "action": "delete", "target": "AM_Temp_Delete"}, token)
            status_l2, after_del = session.call("manage_design_rules", {"document_path": board_path, "action": "list", "rule_kinds": ["CLEARANCE"]}, token)
            del_names = [r["name"] for r in after_del.get("rules", [])]
            session.check("delete_rule_removes_target", status_c == 200 and status_d == 200 and status_l2 == 200 and "AM_Temp_Delete" not in del_names, {"del": del_res, "after": del_names})

            # 9. Save modified board so a fresh session verifies disk persistence!
            status, saved = session.call("save_documents", {"document_paths": [board_path]}, token, timeout=60.0)
            saved_ok = session.check("save_board_for_persistence", status == 200, saved)
    finally:
        session.end(quit_cleanly=False)

    first_code = session.finish()
    if first_code != 0 or not saved_ok or not board_path:
        return first_code

    # 10. Second fresh hidden Altium session: reopen saved copy & confirm persistence!
    reopen = HostSession(args, "design-rules-reopen")
    try:
        if reopen.launch(host_test=True):
            status, opened = reopen.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if reopen.check("reopen_project", status == 200, opened):
                status, rl = reopen.call("manage_design_rules", {"document_path": board_path, "action": "list", "units": "mil"}, token)
                by_name = {r["name"]: r for r in rl.get("rules", [])}
                w_layers = {lv["layer"]: lv for lv in by_name.get("AM_PerLayer_Width", {}).get("layer_values", [])}
                reopen.check(
                    "persisted_per_layer_width",
                    status == 200
                    and abs(w_layers.get("TOP", {}).get("preferred_width", 0) - 15.0) < 0.05
                    and abs(w_layers.get("BOTTOM", {}).get("preferred_width", 0) - 9.0) < 0.05,
                    by_name.get("AM_PerLayer_Width"),
                )
                persisted_via = by_name.get("AM_Via_Test", {})
                persisted_mat = by_name.get("AM_Clearance_Matrix", {})
                p_cells = {(c["object1"], c["object2"]): c["clearance"] for c in persisted_mat.get("clearance_matrix", [])}
                p_tr_poly = p_cells.get(("TRACK", "POLY"), p_cells.get(("POLY", "TRACK"), 0))
                reopen.check(
                    "persisted_via_and_matrix_rules",
                    abs(persisted_via.get("preferred_hole", 0) - 12.0) < 0.05 and abs(p_tr_poly - 12.0) < 0.05,
                    {"via": persisted_via, "matrix": persisted_mat},
                )

                status, cl = reopen.call("manage_pcb_classes", {"document_path": board_path, "action": "list"}, token)
                cls_names = [c["name"] for c in cl.get("classes", [])]
                dp_names = [d["name"] for d in cl.get("diff_pairs", [])]
                reopen.check("persisted_classes_and_diff_pair", status == 200 and "AM_PWR" in cls_names and "AM_DP_90" in cls_names and "AM_TEST_DP" in dp_names, cl)

                status, dopts = reopen.call("manage_drc_options", {"document_path": board_path, "action": "get"}, token)
                reopen.check("persisted_drc_options", status == 200 and dopts.get("options", {}).get("max_violation_count") == 750, dopts)
    finally:
        reopen.end(quit_cleanly=False)
    return reopen.finish()


def run_layer_stack(args: argparse.Namespace) -> int:
    """Comprehensive headless hidden-desktop verification for enriched get_layer_stack,
    read-only Simbeor evaluate_impedance (forward/reverse/sweeps/custom/solder-mask/.sls),
    manage_layer_stack (profiles, traces, compute_impedance, settings, layers, exports,
    load_stackup round-trip, render_diagram over HTTP & MCP, materials, templates), and save/reopen."""
    session = HostSession(args, "layer-stack")
    token = read_token()
    _, folder, project_name = project_source(args.project)
    copy = copy_project(session, folder)
    project = copy / project_name
    board_path = ""
    created_profile_id = ""
    saved_ok = False
    try:
        if session.launch(host_test=True):
            status, opened = session.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if not session.check("project_open", status == 200, opened):
                return session.finish()
            status, docs = session.call("list_project_documents", {"project_path": str(project)}, token)
            boards = [d["path"] for d in docs.get("documents", []) if d.get("kind") == "PCB"] if status == 200 else []
            if not session.check("has_pcb_document", bool(boards), docs):
                return session.finish()
            board_path = boards[0]

            # 1. Enriched get_layer_stack readback (including materials & templates).
            status, ls = session.call(
                "get_layer_stack",
                {
                    "document_path": board_path,
                    "units": "mm",
                    "include_impedance": True,
                    "include_drill_pairs": True,
                    "include_pin_pairs": True,
                    "include_lsm_details": True,
                    "include_materials": True,
                    "include_templates": True,
                },
                token,
                timeout=60.0,
            )
            layers = ls.get("layers") or []
            session.check(
                "get_layer_stack_enriched",
                status == 200 and ls.get("units") == "mm" and ls.get("copper_layer_count", 0) >= 2 and len(layers) >= 3,
                {"status": status, "copper": ls.get("copper_layer_count"), "layers": len(layers), "warnings": ls.get("warnings")},
            )
            copper_names = [
                str(l.get("name") or "")
                for l in layers
                if str(l.get("kind") or "").lower() in ("signal", "plane") and l.get("name")
            ]
            alt_layer = copper_names[1] if len(copper_names) >= 2 else "BOTTOM"

            # 2. evaluate_impedance: forward, multi-layer batch_sweeps, solder-mask sensitivity,
            #    reverse_width, reverse_gap, custom_stackup, and .sls export.
            sls_path = str(session.out / "eval_diff90.sls")
            status, ev_fwd = session.call(
                "evaluate_impedance",
                {
                    "mode": "forward",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "TOP",
                    "is_diff_pair": True,
                    "trace_width": 0.15,
                    "diff_pair_gap": 0.127,
                    "target_ohm": 90.0,
                    "use_solder_mask": True,
                    "export_simbeor_solution_path": sls_path,
                    "batch_sweeps": [
                        {"label": "narrow", "trace_width": 0.12},
                        {"label": "wide", "trace_width": 0.20},
                        {"label": "alt_layer_se", "layer": alt_layer, "is_diff_pair": False, "trace_width": 0.15},
                    ],
                },
                token,
                timeout=60.0,
            )
            solved_fwd = ev_fwd.get("solved") or {}
            sweeps = ev_fwd.get("sweep_results") or []
            z0 = (sweeps[0].get("solved") or {}).get("z_diff_ohm", 0) if len(sweeps) >= 1 else 0
            z1 = (sweeps[1].get("solved") or {}).get("z_diff_ohm", 0) if len(sweeps) >= 2 else 0
            z2 = (sweeps[2].get("solved") or {}).get("z_ohm", 0) if len(sweeps) >= 3 else 0
            session.check(
                "evaluate_impedance_forward_and_sweeps",
                status == 200
                and ev_fwd.get("supported") is True
                and solved_fwd.get("z_diff_ohm", 0) > 20.0
                and solved_fwd.get("propagation_delay_ns_per_m", 0) > 1.0
                and len(sweeps) == 3
                and sweeps[0].get("supported") is True
                and sweeps[1].get("supported") is True
                and sweeps[2].get("supported") is True
                and z0 > z1
                and z2 > 10.0,
                ev_fwd,
            )
            session.check("evaluate_impedance_sls_exported", Path(sls_path).is_file() and Path(sls_path).stat().st_size > 0, {"sls_path": sls_path})

            # Solder-mask sensitivity: disabling solder mask on BOTH TOP and BOTTOM outer layers must shift Zdiff measurably.
            status, ev_nomask = session.call(
                "evaluate_impedance",
                {
                    "mode": "forward",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "TOP",
                    "is_diff_pair": True,
                    "trace_width": 0.15,
                    "diff_pair_gap": 0.127,
                    "use_solder_mask": False,
                },
                token,
                timeout=60.0,
            )
            status_bm, ev_bot_mask = session.call(
                "evaluate_impedance",
                {
                    "mode": "forward",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "BOTTOM",
                    "is_diff_pair": True,
                    "trace_width": 0.15,
                    "diff_pair_gap": 0.127,
                    "use_solder_mask": True,
                },
                token,
                timeout=60.0,
            )
            status_bn, ev_bot_nomask = session.call(
                "evaluate_impedance",
                {
                    "mode": "forward",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "BOTTOM",
                    "is_diff_pair": True,
                    "trace_width": 0.15,
                    "diff_pair_gap": 0.127,
                    "use_solder_mask": False,
                },
                token,
                timeout=60.0,
            )
            z_with_mask = solved_fwd.get("z_diff_ohm", 0)
            z_no_mask = (ev_nomask.get("solved") or {}).get("z_diff_ohm", 0)
            z_bot_mask = (ev_bot_mask.get("solved") or {}).get("z_diff_ohm", 0)
            z_bot_nomask = (ev_bot_nomask.get("solved") or {}).get("z_diff_ohm", 0)
            session.check(
                "evaluate_impedance_solder_mask_sensitivity",
                status == 200 and ev_nomask.get("supported") is True and abs(z_no_mask - z_with_mask) > 0.25
                and status_bm == 200 and status_bn == 200 and abs(z_bot_nomask - z_bot_mask) > 0.25,
                {"top_coated": z_with_mask, "top_uncoated": z_no_mask, "bot_coated": z_bot_mask, "bot_uncoated": z_bot_nomask},
            )

            status, ev_rev_w = session.call(
                "evaluate_impedance",
                {
                    "mode": "reverse_width",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "TOP",
                    "is_diff_pair": False,
                    "target_ohm": 50.0,
                },
                token,
                timeout=60.0,
            )
            session.check(
                "evaluate_impedance_reverse_width",
                status == 200 and ev_rev_w.get("supported") is True and abs((ev_rev_w.get("solved") or {}).get("z_ohm", 0) - 50.0) < 2.0,
                ev_rev_w,
            )

            status, ev_rev_g = session.call(
                "evaluate_impedance",
                {
                    "mode": "reverse_gap",
                    "units": "mm",
                    "document_path": board_path,
                    "layer": "TOP",
                    "is_diff_pair": True,
                    "trace_width": 0.10,
                    "target_ohm": 90.0,
                },
                token,
                timeout=60.0,
            )
            session.check(
                "evaluate_impedance_reverse_gap",
                status == 200 and ev_rev_g.get("supported") is True and (ev_rev_g.get("solved") or {}).get("diff_pair_gap", 0) > 0,
                ev_rev_g,
            )

            status, ev_custom = session.call(
                "evaluate_impedance",
                {
                    "mode": "forward",
                    "units": "mm",
                    "layer": "TOP",
                    "ref_bottom_layer": "GND",
                    "is_diff_pair": True,
                    "trace_width": 0.15,
                    "diff_pair_gap": 0.15,
                    "use_solder_mask": True,
                    "solder_mask_thickness_between_traces": 0.025,
                    "solder_mask_thickness_on_top_of_traces": 0.015,
                    "custom_stackup": [
                        {"kind": "solder_mask", "name": "TopMask", "thickness": 0.025, "dielectric_constant": 3.8, "loss_tangent": 0.02},
                        {"kind": "signal", "name": "TOP", "thickness": 0.035},
                        {"kind": "dielectric", "name": "Prepreg", "thickness": 0.10, "dielectric_constant": 4.05, "loss_tangent": 0.015},
                        {"kind": "plane", "name": "GND", "thickness": 0.035},
                    ],
                },
                token,
                timeout=60.0,
            )
            session.check(
                "evaluate_impedance_custom_stackup",
                status == 200 and ev_custom.get("supported") is True and (ev_custom.get("solved") or {}).get("z_diff_ohm", 0) > 40.0,
                ev_custom,
            )

            # 3. manage_layer_stack catalogs (list_materials, list_templates).
            st_mat, mat_res = session.call("manage_layer_stack", {"document_path": board_path, "action": "list_materials"}, token, timeout=60.0)
            st_tpl, tpl_res = session.call("manage_layer_stack", {"document_path": board_path, "action": "list_templates"}, token, timeout=60.0)
            session.check("manage_list_materials_and_templates", st_mat == 200 and st_tpl == 200, {"mat": st_mat, "tpl": st_tpl})

            # 4. manage_layer_stack: dry_run, create/update/delete profile, update trace, compute, update_layer.
            status, dry_p = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "create_impedance_profile",
                    "units": "mm",
                    "dry_run": True,
                    "name": "AM_Diff90",
                    "profile_type": "DIFFERENTIAL",
                    "target_ohm": 90.0,
                    "tolerance_percent": 10.0,
                },
                token,
            )
            session.check("manage_create_profile_dry_run", status == 200 and dry_p.get("dry_run") is True and dry_p.get("applied") is False, dry_p)

            status, cr_p = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "create_impedance_profile",
                    "units": "mm",
                    "name": "AM_Diff90",
                    "profile_type": "DIFFERENTIAL",
                    "target_ohm": 90.0,
                    "tolerance_percent": 10.0,
                },
                token,
                timeout=60.0,
            )
            prof_rec = cr_p.get("profile") or {}
            created_profile_id = str(prof_rec.get("id") or "")
            session.check(
                "manage_create_profile_live",
                status == 200 and cr_p.get("applied") is True and bool(created_profile_id) and abs(prof_rec.get("target_ohm", 0) - 90.0) < 0.1,
                cr_p,
            )

            # Create a temporary profile, update it, and delete it to cover update/delete lifecycle.
            status, cr_tmp = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "create_impedance_profile",
                    "units": "mm",
                    "name": "AM_Temp50",
                    "profile_type": "SINGLE",
                    "target_ohm": 50.0,
                    "tolerance_percent": 10.0,
                },
                token,
                timeout=60.0,
            )
            tmp_id = str((cr_tmp.get("profile") or {}).get("id") or "")
            if tmp_id:
                st_up, up_tmp = session.call(
                    "manage_layer_stack",
                    {
                        "document_path": board_path,
                        "action": "update_impedance_profile",
                        "units": "mm",
                        "profile": tmp_id,
                        "target_ohm": 55.0,
                    },
                    token,
                    timeout=60.0,
                )
                st_del, del_tmp = session.call(
                    "manage_layer_stack",
                    {
                        "document_path": board_path,
                        "action": "delete_impedance_profile",
                        "profile": tmp_id,
                    },
                    token,
                    timeout=60.0,
                )
                session.check(
                    "manage_update_and_delete_profile",
                    st_up == 200 and st_del == 200 and abs(((up_tmp.get("profile") or {}).get("target_ohm", 0)) - 55.0) < 0.1,
                    {"update": up_tmp, "delete": del_tmp},
                )
            else:
                session.check("manage_update_and_delete_profile", False, cr_tmp)

            if created_profile_id:
                status, upd_tr = session.call(
                    "manage_layer_stack",
                    {
                        "document_path": board_path,
                        "action": "update_trace_impedance",
                        "units": "mm",
                        "profile": created_profile_id,
                        "layer": "TOP",
                        "enabled": True,
                        "calc_mode": "TRACE_WIDTH",
                        "diff_pair_gap": 0.127,
                    },
                    token,
                    timeout=60.0,
                )
                session.check("manage_update_trace_impedance", status == 200 and upd_tr.get("applied") is True, upd_tr)

            status, comp = session.call(
                "manage_layer_stack",
                {"document_path": board_path, "action": "compute_impedance", "units": "mm"},
                token,
                timeout=60.0,
            )
            session.check("manage_compute_impedance", status == 200 and comp.get("applied") is True and len(comp.get("profiles", [])) >= 1, comp)

            # Update an existing layer property (TOP copper thickness) and verify readback.
            status, upd_l = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "update_layer",
                    "units": "mm",
                    "layer": "TOP",
                    "thickness": 0.035,
                },
                token,
                timeout=60.0,
            )
            session.check("manage_update_layer", status == 200 and upd_l.get("applied") is True, upd_l)

            # 5. Render both transmission_line and board_stackup diagrams over HTTP and verify MCP native image block.
            if created_profile_id:
                tl_png = str(session.out / "tl_cross_section.png")
                status, diag_tl = session.call(
                    "manage_layer_stack",
                    {
                        "document_path": board_path,
                        "action": "render_diagram",
                        "diagram_kind": "transmission_line",
                        "profile": created_profile_id,
                        "layer": "TOP",
                        "width": 640,
                        "height": 420,
                        "output_path": tl_png,
                        "include_base64": True,
                    },
                    token,
                    timeout=60.0,
                )
                session.check(
                    "manage_render_tl_diagram",
                    status == 200 and bool(diag_tl.get("image_base64")) and Path(tl_png).is_file() and Path(tl_png).read_bytes().startswith(b"\x89PNG"),
                    {"status": status, "w": diag_tl.get("image_width"), "h": diag_tl.get("image_height"), "bytes": diag_tl.get("image_bytes")},
                )

            st_png = str(session.out / "board_stackup.png")
            status, diag_st = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "render_diagram",
                    "diagram_kind": "board_stackup",
                    "height": 600,
                    "output_path": st_png,
                    "include_base64": True,
                },
                token,
                timeout=60.0,
            )
            session.check(
                "manage_render_board_stackup_diagram",
                status == 200 and bool(diag_st.get("image_base64")) and Path(st_png).is_file() and Path(st_png).read_bytes().startswith(b"\x89PNG"),
                {"status": status, "w": diag_st.get("image_width"), "h": diag_st.get("image_height")},
            )

            mcp_status, mcp_diag = session.mcp(
                "tools/call",
                {
                    "name": "manage_layer_stack",
                    "arguments": {
                        "document_path": board_path,
                        "action": "render_diagram",
                        "diagram_kind": "board_stackup",
                        "height": 480,
                    },
                },
                token,
                timeout=60.0,
            )
            mcp_res = (mcp_diag.get("result") or {}) if isinstance(mcp_diag, dict) else {}
            mcp_content = mcp_res.get("content") or []
            mcp_img_b64 = mcp_content[0].get("data", "") if len(mcp_content) >= 1 and isinstance(mcp_content[0], dict) else ""
            mcp_png_ok = False
            if mcp_img_b64:
                try:
                    import base64
                    mcp_png_ok = base64.b64decode(mcp_img_b64).startswith(b"\x89PNG")
                except Exception:
                    mcp_png_ok = False
            mcp_struct = mcp_res.get("structuredContent") or {}
            session.check(
                "mcp_render_diagram_image_block",
                mcp_status == 200
                and mcp_res.get("isError") is False
                and len(mcp_content) >= 2
                and mcp_content[0].get("type") == "image"
                and mcp_content[0].get("mimeType") == "image/png"
                and mcp_png_ok
                and "image_base64" not in mcp_struct,
                {"status": mcp_status, "isError": mcp_res.get("isError"), "types": [c.get("type") for c in mcp_content if isinstance(c, dict)]},
            )

            # 6. Exports: stackup (.stackup), XML, CSV, Simbeor .sls, plus load_stackup round-trip.
            stackup_path = str(session.out / "exported.stackup")
            xml_path = str(session.out / "stackup.xml")
            csv_path = str(session.out / "stackup.csv")
            sls_prof_path = str(session.out / "profile_export.sls")
            st_stk, ex_stk = session.call("manage_layer_stack", {"document_path": board_path, "action": "export_stackup", "export_format": "stackup", "output_path": stackup_path}, token, timeout=60.0)
            st_xml, ex_xml = session.call("manage_layer_stack", {"document_path": board_path, "action": "export_stackup", "export_format": "xml_ext", "output_path": xml_path}, token, timeout=60.0)
            st_csv, ex_csv = session.call("manage_layer_stack", {"document_path": board_path, "action": "export_stackup", "export_format": "csv", "output_path": csv_path}, token, timeout=60.0)
            st_sls = 200
            ex_sls: Any = {"skipped": True}
            if created_profile_id:
                st_sls, ex_sls = session.call("manage_layer_stack", {"document_path": board_path, "action": "export_stackup", "export_format": "simbeor", "profile": created_profile_id, "output_path": sls_prof_path}, token, timeout=60.0)
            session.check(
                "manage_exports_stackup_xml_csv_sls",
                st_stk == 200 and st_xml == 200 and st_csv == 200 and st_sls == 200
                and Path(stackup_path).is_file() and Path(xml_path).is_file() and Path(csv_path).is_file()
                and (not created_profile_id or Path(sls_prof_path).is_file()),
                {"stackup": ex_stk, "xml": ex_xml, "csv": ex_csv, "sls": ex_sls},
            )

            # Round-trip load_stackup from the exported XML .stackup file.
            st_load, load_res = session.call(
                "manage_layer_stack",
                {"document_path": board_path, "action": "load_stackup", "file_path": stackup_path},
                token,
                timeout=60.0,
            )
            session.check("manage_load_stackup_roundtrip", st_load == 200 and load_res.get("applied") is True, load_res)

            # Update roughness settings (after load_stackup so it persists into reopen check).
            status, upd_set = session.call(
                "manage_layer_stack",
                {
                    "document_path": board_path,
                    "action": "update_stackup_settings",
                    "units": "mm",
                    "roughness": {"model": "MODIFIED_HAMMERSTAD", "surface_roughness_mm": 0.001, "roughness_factor_percent": 2.0},
                },
                token,
                timeout=60.0,
            )
            session.check("manage_update_roughness", status == 200 and (upd_set.get("roughness") or {}).get("model") == "MODIFIED_HAMMERSTAD", upd_set)

            # 7. Negative fast-fails: missing file (404) & binary OLE file (400) without popping any modal.
            st_neg, neg_res = session.call(
                "manage_layer_stack",
                {"document_path": board_path, "action": "load_stackup", "file_path": str(session.out / "does_not_exist.stackup")},
                token,
            )
            session.check("negative_missing_stackup_404", st_neg == 404, neg_res)

            bad_ole = session.out / "corrupt_ole.stackup"
            bad_ole.write_bytes(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1\x00\x00\x00\x00")
            st_ole, ole_res = session.call(
                "manage_layer_stack",
                {"document_path": board_path, "action": "load_stackup", "file_path": str(bad_ole)},
                token,
            )
            session.check("negative_binary_ole_stackup_400", st_ole == 400, ole_res)

            # Save and verify persistence in a second fresh hidden Altium session.
            status, saved = session.call("save_documents", {"document_paths": [board_path]}, token, timeout=60.0)
            saved_ok = session.check("save_board_for_reopen", status == 200, saved)
    finally:
        session.end(quit_cleanly=False)

    first_code = session.finish()
    if first_code != 0 or not saved_ok:
        return first_code

    reopen_args = argparse.Namespace(**vars(args))
    if getattr(args, "out", None):
        reopen_args.out = str(Path(args.out) / "reopen")
    reopen = HostSession(reopen_args, "layer-stack-reopen")
    try:
        if reopen.launch(host_test=True):
            status, opened = reopen.call("open_project", {"project_path": str(project)}, token, timeout=150.0)
            if reopen.check("reopen_project", status == 200, opened):
                status, ls2 = reopen.call("get_layer_stack", {"document_path": board_path, "units": "mm", "include_lsm_details": True}, token, timeout=60.0)
                prof_names = [p.get("name") for p in ls2.get("impedance_profiles", [])]
                reopen.check(
                    "persisted_profile_and_roughness",
                    status == 200
                    and "AM_Diff90" in prof_names
                    and (ls2.get("roughness") or {}).get("model") == "MODIFIED_HAMMERSTAD",
                    {"profiles": prof_names, "roughness": ls2.get("roughness")},
                )
    finally:
        reopen.end(quit_cleanly=False)
    return reopen.finish()


def run_project_lifecycle(args: argparse.Namespace) -> int:
    session = HostSession(args, "project-lifecycle")
    token = read_token()
    try:
        if session.launch(host_test=True):
            proj_dir = session.out / "project" / "lifecycle_demo"
            proj_dir.mkdir(parents=True, exist_ok=True)
            proj_name = "LifecycleDemo.PrjPcb"
            proj_path = str(proj_dir / proj_name)
            main_sch = str(proj_dir / "Main.SchDoc")
            scratch_sch = str(proj_dir / "Scratch.SchDoc")
            main_pcb = str(proj_dir / "Main.PcbDoc")

            # 1. Create empty project & focus_project on 0-doc project via DM_SetAsCurrentProject().
            st, created = session.call(
                "create_project",
                {"folder_path": str(proj_dir), "file_name": proj_name, "kind": "pcb_project"},
                token,
                timeout=60.0,
            )
            if not session.check("create_empty_project", st == 200 and Path(proj_path).is_file(), created):
                return session.finish()

            st, focused = session.call("focus_project", {"project_path": proj_path}, token, timeout=30.0)
            session.check(
                "focus_empty_project",
                st == 200
                and focused.get("project", {}).get("is_focused") is True
                and focused.get("focused_document_path") == "",
                focused,
            )

            # 2. Create documents & verify dirty/open counts in list_projects and list_project_documents.
            st1, d1 = session.call("create_document", {"project_path": proj_path, "file_name": "Main.SchDoc", "kind": "sheet"}, token, timeout=60.0)
            st2, d2 = session.call("create_document", {"project_path": proj_path, "file_name": "Scratch.SchDoc", "kind": "sheet"}, token, timeout=60.0)
            st3, d3 = session.call("create_document", {"project_path": proj_path, "file_name": "Main.PcbDoc", "kind": "board"}, token, timeout=60.0)
            if not session.check("create_documents", st1 == 200 and st2 == 200 and st3 == 200, {"d1": d1, "d2": d2, "d3": d3}):
                return session.finish()

            st, plist = session.call("list_projects", {}, token)
            proj_entry = next((p for p in plist.get("projects", []) if p.get("path", "").lower() == proj_path.lower()), None)
            session.check(
                "list_projects_dirty_counts",
                st == 200
                and proj_entry is not None
                and proj_entry.get("is_modified") is True
                and proj_entry.get("open_document_count", 0) >= 3
                and proj_entry.get("modified_document_count", 0) >= 3,
                proj_entry or plist,
            )

            st, pdocs = session.call("list_project_documents", {"project_path": proj_path}, token)
            session.check(
                "list_project_documents_project_modified",
                st == 200 and pdocs.get("project_modified") is True and len(pdocs.get("documents", [])) >= 3,
                pdocs,
            )

            # 3. close_project default unsaved_changes: "refuse" returns 409 unsaved_documents and keeps project open.
            st, refused = session.call("close_project", {"project_path": proj_path}, token)
            msg = str(refused.get("message", "")) if isinstance(refused, dict) else str(refused)
            session.check(
                "close_project_refuses_dirty_409",
                st == 409
                and isinstance(refused, dict)
                and refused.get("code") == "unsaved_documents"
                and "Main.SchDoc" in msg
                and "LifecycleDemo.PrjPcb" in msg,
                {"status": st, "body": refused},
            )
            st, plist_after_refuse = session.call("list_projects", {}, token)
            session.check(
                "project_still_open_after_refuse",
                st == 200 and any(p.get("path", "").lower() == proj_path.lower() for p in plist_after_refuse.get("projects", [])),
                plist_after_refuse,
            )

            # 4. save_documents(all_open: true) saves all dirty project + docs cleanly.
            st, saved_all = session.call("save_documents", {"all_open": True}, token, timeout=60.0)
            session.check(
                "save_documents_all_open",
                st == 200 and len(saved_all.get("saved", [])) >= 4 and len(saved_all.get("warnings", [])) == 0,
                saved_all,
            )
            st, plist_clean = session.call("list_projects", {}, token)
            proj_clean = next((p for p in plist_clean.get("projects", []) if p.get("path", "").lower() == proj_path.lower()), None)
            session.check(
                "list_projects_clean_after_save_all",
                st == 200
                and proj_clean is not None
                and proj_clean.get("is_modified") is False
                and proj_clean.get("modified_document_count") == 0,
                proj_clean or plist_clean,
            )

            # 5. compile_project compiles headlessly without modals and returns counts/violations (both force and smart quiet).
            st, compiled = session.call(
                "compile_project",
                {"project_path": proj_path, "force": True, "include_violations": True, "max_violations": 50},
                token,
                timeout=60.0,
            )
            session.check(
                "compile_project_headless",
                st == 200
                and compiled.get("compiled") is True
                and compiled.get("forced") is True
                and compiled.get("logical_document_count", 0) >= 3
                and isinstance(compiled.get("violations"), list),
                compiled,
            )
            st, compiled_smart = session.call(
                "compile_project",
                {"project_path": proj_path, "force": False, "include_violations": True, "max_violations": 50},
                token,
                timeout=60.0,
            )
            session.check(
                "compile_project_smart_quiet",
                st == 200
                and compiled_smart.get("compiled") is True
                and compiled_smart.get("forced") is False
                and isinstance(compiled_smart.get("violations"), list),
                compiled_smart,
            )

            # 6. close_documents (specific + project_path mode) & open_document.
            st, closed_one = session.call("close_documents", {"document_paths": [main_pcb]}, token, timeout=30.0)
            session.check(
                "close_documents_specific",
                st == 200 and any(p.lower() == main_pcb.lower() for p in closed_one.get("closed_documents", [])),
                closed_one,
            )
            st, closed_again = session.call("close_documents", {"document_paths": [main_pcb]}, token, timeout=30.0)
            session.check(
                "close_documents_already_closed",
                st == 200 and any(p.lower() == main_pcb.lower() for p in closed_again.get("already_closed", [])),
                closed_again,
            )
            st, opened_bg = session.call("open_document", {"document_path": main_pcb, "focus": False}, token, timeout=60.0)
            session.check(
                "open_document_background",
                st == 200
                and opened_bg.get("was_already_open") is False
                and opened_bg.get("focused") is False
                and opened_bg.get("project_path", "").lower() == proj_path.lower(),
                opened_bg,
            )
            st, closed_proj_docs = session.call("close_documents", {"project_path": proj_path}, token, timeout=30.0)
            session.check(
                "close_documents_project_mode",
                st == 200 and len(closed_proj_docs.get("closed_documents", [])) >= 3,
                closed_proj_docs,
            )
            st, plist_tabs_closed = session.call("list_projects", {}, token)
            proj_tabs_closed = next((p for p in plist_tabs_closed.get("projects", []) if p.get("path", "").lower() == proj_path.lower()), None)
            session.check(
                "project_still_open_with_zero_open_docs",
                st == 200 and proj_tabs_closed is not None and proj_tabs_closed.get("open_document_count") == 0,
                proj_tabs_closed or plist_tabs_closed,
            )

            # 7. open_document(Scratch.SchDoc) -> remove_document(close_if_open: true) -> 0 Free Documents, file intact on disk.
            st, opened_scratch = session.call("open_document", {"document_path": scratch_sch, "focus": True}, token, timeout=30.0)
            session.check("open_scratch_before_remove", st == 200 and opened_scratch.get("focused") is True, opened_scratch)

            st, removed = session.call(
                "remove_document",
                {"project_path": proj_path, "document_path": scratch_sch, "close_if_open": True, "unsaved_changes": "refuse"},
                token,
                timeout=30.0,
            )
            session.check(
                "remove_document_closes_and_detaches",
                st == 200
                and removed.get("was_open") is True
                and removed.get("closed_document") is True
                and removed.get("file_deleted_on_disk") is False
                and Path(scratch_sch).is_file(),
                removed,
            )
            st, sess_after_remove = session.call("get_session", {}, token)
            session.check(
                "zero_leaked_free_documents_after_remove",
                st == 200 and sess_after_remove.get("free_document_count") == 0,
                sess_after_remove,
            )
            session.call("save_documents", {"project_path": proj_path}, token, timeout=30.0)

            # 7b. Open detached Scratch.SchDoc as a standalone Free Document, verify get_session reports it,
            #     and close it via close_documents(all_free_documents: true) -> free_document_count == 0.
            st, opened_free = session.call("open_document", {"document_path": scratch_sch, "focus": True}, token, timeout=30.0)
            session.check(
                "open_standalone_free_document",
                st == 200 and opened_free.get("project_path", "") == "",
                opened_free,
            )
            st, sess_with_free = session.call("get_session", {}, token)
            free_paths = [p.lower() for p in sess_with_free.get("free_document_paths", [])] if isinstance(sess_with_free, dict) else []
            session.check(
                "session_reports_free_document",
                st == 200
                and sess_with_free.get("free_document_count", 0) >= 1
                and scratch_sch.lower() in free_paths,
                sess_with_free,
            )
            st, closed_free = session.call("close_documents", {"all_free_documents": True}, token, timeout=30.0)
            session.check(
                "close_all_free_documents",
                st == 200 and any(p.lower() == scratch_sch.lower() for p in closed_free.get("closed_documents", [])),
                closed_free,
            )
            st, sess_free_cleared = session.call("get_session", {}, token)
            session.check(
                "free_document_count_zero_after_close_all_free",
                st == 200 and sess_free_cleared.get("free_document_count") == 0,
                sess_free_cleared,
            )

            # 7c. Create a brand-new never-saved document (!File.Exists(path)) and discard it cleanly
            #     via close_documents(unsaved_changes: "discard") with zero modal dialogs.
            never_saved_sch = str(proj_dir / "NeverSaved.SchDoc")
            st_ns, created_ns = session.call(
                "create_document",
                {"project_path": proj_path, "file_name": "NeverSaved.SchDoc", "kind": "sheet"},
                token,
                timeout=60.0,
            )
            session.check(
                "create_never_saved_document",
                st_ns == 200 and not Path(never_saved_sch).exists(),
                created_ns,
            )
            st_cd, closed_ns = session.call(
                "close_documents",
                {"document_paths": [never_saved_sch], "unsaved_changes": "discard"},
                token,
                timeout=30.0,
            )
            session.check(
                "discard_never_saved_document_no_modal",
                st_cd == 200
                and any(p.lower() == never_saved_sch.lower() for p in closed_ns.get("closed_documents", []))
                and any(p.lower() == never_saved_sch.lower() for p in closed_ns.get("discarded_documents", []))
                and not Path(never_saved_sch).exists(),
                closed_ns,
            )
            # Detach the never-saved source entry so the project stays clean for subsequent steps.
            session.call(
                "remove_document",
                {"project_path": proj_path, "document_path": never_saved_sch, "close_if_open": True},
                token,
                timeout=30.0,
            )
            session.call("save_documents", {"project_path": proj_path}, token, timeout=30.0)

            # 8. Edit Main.SchDoc (make dirty) -> close_project(unsaved_changes: "discard") -> reopen confirms discard.
            st, _ = session.call("open_document", {"document_path": main_sch, "focus": True}, token, timeout=30.0)
            st_add, added_discard = session.call(
                "create_objects",
                {
                    "document_path": main_sch,
                    "units": "mil",
                    "objects": [
                        {"kind": "note", "corner1": {"x": 200, "y": 200}, "corner2": {"x": 900, "y": 500}, "text": "DISCARD_ME_NOTE"}
                    ],
                },
                token,
                timeout=30.0,
            )
            session.check("dirty_doc_for_discard_test", st_add == 200, added_discard)

            st, closed_discard = session.call(
                "close_project",
                {"project_path": proj_path, "unsaved_changes": "discard"},
                token,
                timeout=60.0,
            )
            session.check(
                "close_project_discard_no_modal",
                st == 200
                and any(p.lower() == proj_path.lower() for p in closed_discard.get("closed_projects", []))
                and any(p.lower() == main_sch.lower() for p in closed_discard.get("discarded_documents", [])),
                closed_discard,
            )
            st, sess_after_discard = session.call("get_session", {}, token)
            session.check(
                "open_project_count_zero_after_discard_close",
                st == 200 and sess_after_discard.get("open_project_count") == 0,
                sess_after_discard,
            )

            # Reopen and verify DISCARD_ME_NOTE did NOT persist.
            st, reopened1 = session.call("open_project", {"project_path": proj_path}, token, timeout=60.0)
            session.check("reopen_after_discard", st == 200, reopened1)
            st, q1 = session.call("query_objects", {"document_path": main_sch, "filter": {"kinds": ["note"]}}, token, timeout=30.0)
            notes1 = [o.get("text", "") for o in q1.get("objects", [])] if isinstance(q1, dict) else []
            session.check("discarded_edit_not_persisted", st == 200 and "DISCARD_ME_NOTE" not in notes1, notes1)

            # 9. Edit Main.SchDoc -> close_project(unsaved_changes: "save") -> reopen confirms saved edit persisted!
            st_add2, added_save = session.call(
                "create_objects",
                {
                    "document_path": main_sch,
                    "units": "mil",
                    "objects": [
                        {"kind": "note", "corner1": {"x": 200, "y": 600}, "corner2": {"x": 900, "y": 900}, "text": "PERSIST_ME_NOTE"}
                    ],
                },
                token,
                timeout=30.0,
            )
            session.check("dirty_doc_for_save_close_test", st_add2 == 200, added_save)

            st, closed_save = session.call(
                "close_project",
                {"project_path": proj_path, "unsaved_changes": "save"},
                token,
                timeout=60.0,
            )
            session.check(
                "close_project_save_no_modal",
                st == 200
                and any(p.lower() == proj_path.lower() for p in closed_save.get("closed_projects", []))
                and any(p.lower() == main_sch.lower() for p in closed_save.get("saved_documents", [])),
                closed_save,
            )
            st, sess_after_save_close = session.call("get_session", {}, token)
            session.check(
                "open_project_count_zero_after_save_close",
                st == 200 and sess_after_save_close.get("open_project_count") == 0,
                sess_after_save_close,
            )

            # Reopen and verify PERSIST_ME_NOTE persisted cleanly!
            st, reopened2 = session.call("open_project", {"project_path": proj_path}, token, timeout=60.0)
            session.check("reopen_after_save_close", st == 200, reopened2)
            st, q2 = session.call("query_objects", {"document_path": main_sch, "filter": {"kinds": ["note"]}}, token, timeout=30.0)
            notes2 = [o.get("text", "") for o in q2.get("objects", [])] if isinstance(q2, dict) else []
            session.check("saved_edit_persisted_across_close_reopen", st == 200 and "PERSIST_ME_NOTE" in notes2, notes2)

            # Cleanly close all open projects at the end.
            st, closed_all = session.call("close_project", {"all": True, "unsaved_changes": "discard"}, token, timeout=60.0)
            session.check("close_project_all_cleanup", st == 200, closed_all)
    finally:
        session.end(quit_cleanly=True)
    return session.finish()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_monkey_host")
    sub = parser.add_subparsers(dest="command", required=True)
    tests: dict[str, Callable[[argparse.Namespace], int]] = {
        "smoke": run_smoke,
        "read-tools": run_read_tools,
        "mcp": run_mcp,
        "compile-probe": run_compile_probe,
        "review": run_review,
        "unsaved-edit": run_unsaved_edit,
        "panel": run_panel,
        "netlist": run_netlist,
        "pcb-probe": run_pcb_probe,
        "handle-probe": run_handle_probe,
        "objects": run_objects,
        "edits": run_edits,
        "selection": run_selection,
        "schlib": run_schlib,
        "pcblib": run_pcblib,
        "sch-authoring": run_sch_authoring,
        "pcb-authoring": run_pcb_authoring,
        "verification": run_verification,
        "design-rules": run_design_rules,
        "layer-stack": run_layer_stack,
        "visual": run_visual,
        "multiboard": run_multiboard,
        "project-lifecycle": run_project_lifecycle,
    }
    for name, help_text in (
        ("smoke", "start Altium hidden, check the server answers, end Altium"),
        ("read-tools", "drive the session and sheet read tools against a disposable copy of the hierarchical fixture"),
        ("mcp", "drive the tools over MCP, and with --clients every tool through Claude Code and Codex"),
        ("compile-probe", "try each compile strategy on disposable project copies, each in a fresh Altium"),
        ("review", "review_live_design on disposable project copies; saves each full review"),
        ("unsaved-edit", "check that a review sees an edit that is only in memory"),
        ("panel", "open the Agent Monkey panel, check its tabs and what they show, and save a picture of it"),
        ("netlist", "get_netlist on disposable project copies: against the full review and the sheets, filters, size"),
        ("pcb-probe", "measure drawing on a live board: groupings and Undo, focus, removal, copper on a net, save and reopen"),
        ("handle-probe", "measure Altium's primitive handle as an object id: unique, and through a move, Undo, save and reopen"),
        ("objects", "query_objects on a fixture's board and sheets, against the query tools it replaces: ids, parents, filters, units"),
        ("edits", "create_objects, update_objects and delete_objects on a fixture's board and sheet: refusals, dry runs, Undo; then save and reopen"),
        ("selection", "show_objects and get_selection on a fixture's board and sheet, and create_document"),
        ("schlib", "create a .SchLib, author a multi-part symbol with graphics/pins/footprint_link via @ref, update and read back"),
        ("pcblib", "create a .PcbLib, author a footprint with pads/keepout/3D body via @ref, and verify readback"),
        ("sch-authoring", "direct in-sheet synthesis, sheet parameters, wiring, and annotate_schematics"),
        ("pcb-authoring", "create a .PcbDoc, board outline, component synthesis, net-assigned tracks/vias/polygons, and repour_polygons"),
        ("verification", "manage_design_rules, run_drc, get_unrouted, manage_project_parameters, and manage_project_variants"),
        ("design-rules", "comprehensive manage_design_rules (69 kinds, priority, per-layer, matrix, raw_parameters, UTF-8 rule bundle), manage_pcb_classes, manage_drc_options, dry_run/delete, and save/reopen persistence"),
        ("layer-stack", "comprehensive get_layer_stack enrichment, Simbeor evaluate_impedance (forward/reverse/sweeps/custom/.sls), manage_layer_stack (profiles/traces/compute/exports/PNG diagrams/roughness), and save/reopen persistence"),
        ("visual", "capture_view on a fixture's schematic and board with PNG verification"),
        ("multiboard", "open synthetic .PrjMbd, create and query .MbsDoc and .MbaDoc documents"),
        ("project-lifecycle", "full non-modal project and document lifecycle: focus empty project, dirty counts, close refuse/discard/save, save_documents all_open, compile_project, open_document, close_documents, remove_document without Free Document leaks"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--altium-root", required=True)
        command.add_argument("--timeout", type=float, default=240.0)
        command.add_argument("--out", default="")
        command.add_argument("--keep-copies", action="store_true", help="keep the disposable project copies after a passing run")
        if name == "smoke":
            command.add_argument("--hold", type=float, default=0.0, help="keep Altium serving this many seconds after the checks")
        if name in ("compile-probe", "review", "unsaved-edit", "netlist"):
            command.add_argument("--projects", default=",".join(FIXTURE_PROJECTS), help="fixture names or .PrjPcb paths, comma-separated")
            if name in ("compile-probe", "unsaved-edit"):
                command.add_argument("--strategies", default="", help="comma-separated compile strategies")
        if name in ("pcb-probe", "handle-probe", "objects", "edits", "selection", "schlib", "pcblib", "sch-authoring", "pcb-authoring", "verification", "design-rules", "layer-stack", "visual"):
            command.add_argument("--project", default="rt_super_c1", help="a fixture name or a .PrjPcb path")
        if name == "mcp":
            command.add_argument("--clients", action="store_true", help="also run Claude Code and Codex against the session (uses model tokens)")
    args = parser.parse_args(argv)
    code = tests[args.command](args)
    if code == 0 and not args.keep_copies:
        remove_copies()
    return code
