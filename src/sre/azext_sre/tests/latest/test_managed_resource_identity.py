"""Offline managed-resource identity tests through the real Azure CLI."""

import copy
import io
import json
import logging
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from azure.cli.core import get_default_cli
from azure.cli.core.extension import DevExtension
from knack.util import CLIError

# More requests than any test sends. A loop in a CLI command that doesn't stop would otherwise spin on the fake's
# answers, which repeat, until something killed the run; past this, the test fails instead. It's an Exception,
# unlike the agent API fake's _RunawayLoop, since AAZ's LRO poller sends a long-running operation's requests on a
# thread of its own, and gives the CLI command only an Exception that one raises.
MAX_REQUESTS = 1000


class ManagedResourceIdentityCliTests(unittest.TestCase):
    SYSTEM_PRINCIPAL = "11111111-1111-1111-1111-111111111111"
    UAMI_PRINCIPAL = "22222222-2222-2222-2222-222222222222"
    OTHER_PRINCIPAL = "33333333-3333-3333-3333-333333333333"
    SUBSCRIPTION = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    OTHER_SUBSCRIPTION = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    UAMI_ID = (
        f"/subscriptions/{SUBSCRIPTION}/resourceGroups/identity-rg"
        "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/runtime"
    )
    OTHER_UAMI_ID = UAMI_ID.rsplit("/", 1)[0] + "/other"
    SCOPE = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/monitored-rg"
    AGENT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/agent-rg/providers/Microsoft.App/agents/testagent"
    OPERATION_PATH = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.App/locations/eastus2/sreAgentOperationStatuses/op"
    LOCATION_PATH = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.App/locations/eastus2/sreAgentOperationResults/op"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        config_dir = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, {
            "AZURE_CONFIG_DIR": config_dir,
            "AZURE_CORE_COLLECT_TELEMETRY": "no",
            "AZURE_CORE_USE_COMMAND_INDEX": "no",
            "AZURE_CORE_ONLY_SHOW_ERRORS": "no",
            "AZURE_EXTENSION_USE_DYNAMIC_INSTALL": "no",
        }))
        stack.enter_context(patch("azure.cli.core._config.GLOBAL_CONFIG_DIR", config_dir))
        extension = DevExtension("sre", str(Path(__file__).resolve().parents[3]))
        stack.enter_context(patch.object(extension, "get_metadata", return_value={"version": "1.0.0b1"}))
        stack.enter_context(patch("azure.cli.core.extension.get_extensions", return_value=[extension]))
        stack.enter_context(patch("azure.cli.core.MainCommandsLoader._load_modules", return_value=[]))
        stack.enter_context(patch("azure.cli.core.util.handle_version_update"))
        stack.enter_context(patch("azure.cli.core.util.show_updates_available"))
        # Below both azure-core's Session.request and send_raw_request's Session.send. Only the
        # agent update that saves its managed resources, its status and the agent it leaves reach Azure.
        stack.enter_context(patch(
            "requests.adapters.HTTPAdapter.send", lambda adapter, request, **kwargs: self._arm(request)))
        stack.enter_context(patch(
            "azure.cli.core._profile.Profile.get_raw_token",
            return_value=(("Bearer", "fake-token", {}), self.SUBSCRIPTION, "tenant")))
        # The agent update is a generated AAZ operation, which signs in and finds the subscription its own way.
        token = SimpleNamespace(token="fake-token", expires_on=4102444800)
        credential = SimpleNamespace(get_token=lambda *a, **k: token, get_token_info=lambda *a, **k: token)
        stack.enter_context(patch(
            "azure.cli.core.aaz._command_ctx.AAZCommandCtx.get_login_credential", return_value=credential))
        stack.enter_context(patch(
            "azure.cli.core.commands.client_factory.get_subscription_id", return_value=self.SUBSCRIPTION))
        stack.enter_context(patch("time.sleep"))
        stack.enter_context(patch("azext_sre.custom._cli_invoke", self._nested_command))
        self.agent = {
            "identity": {
                "type": "SystemAssigned, UserAssigned",
                "principalId": self.SYSTEM_PRINCIPAL,
                "userAssignedIdentities": {
                    self.OTHER_UAMI_ID: {"principalId": self.OTHER_PRINCIPAL},
                    self.UAMI_ID: {
                        "principalId": self.UAMI_PRINCIPAL,
                        "clientId": "44444444-4444-4444-4444-444444444444",
                    },
                },
            },
            "properties": {
                "knowledgeGraphConfiguration": {"identity": self.UAMI_ID},
                "actionConfiguration": {"identity": "system", "mode": "Review"},
            },
        }
        self.runtime_configuration = copy.deepcopy(self.agent["properties"])
        self.assignments = []
        self.role_commands = []
        self.failing_role_deletes = set()
        self.next_assignment_id = 0
        self.agent_updates = []
        self.forbid_agent_updates = False
        self.operation_outcome = "Succeeded"
        self.operation = None
        # The header the agent update's 202 gives its operation in: Azure-AsyncOperation, which the live check's 202
        # had, along with Location, or only Location, which no run recorded.
        self.operation_header = "Azure-AsyncOperation"
        # How many status checks fail with 503 before one gets through, as a gateway's can.
        self.failing_status_checks = 0
        # The paths of the status checks.
        self.status_checks = []
        # When set, the operation stays InProgress until the event is set.
        self.update_gate = None
        self.unexpected_requests = []
        self.request_count = 0

    def tearDown(self):
        self.assertEqual(self.unexpected_requests, [], "A CLI command made a request the fake doesn't model.")
        # Only the managed resources change, unless a test says so.
        properties = copy.deepcopy(self.agent["properties"])
        properties.get("knowledgeGraphConfiguration", {}).pop("managedResources", None)
        self.assertEqual(properties, self.runtime_configuration)

    @staticmethod
    def _reply(request, status, payload=None, headers=None):
        response = requests.Response()
        response.status_code = status
        response.reason = {200: "OK", 202: "Accepted", 400: "Bad Request", 403: "Forbidden", 409: "Conflict",
                           503: "Service Unavailable"}[status]
        response._content = json.dumps(payload).encode() if payload is not None else b""
        # azure-core's transport, which the generated agent update uses, reads raw.
        response.raw = io.BytesIO(response._content)
        response.headers["Content-Type"] = "application/json"
        response.headers.update(headers or {})
        response.url = request.url
        response.request = request
        response.encoding = "utf-8"
        return response

    def _agent_resource(self):
        return {"id": self.AGENT_ID, "name": "testagent", "type": "Microsoft.App/agents", **copy.deepcopy(self.agent)}

    def _arm(self, request):
        """The agent's ARM PATCH, its operation's status, and the agent, which AAZ's poller reads once the operation
        has ended. The 202 and the statuses follow a live check's. A 202 with only Location, and a status check that
        fails first, which no run recorded, are there for the tests that ask for them. The operation's last status
        repeats."""
        self.request_count += 1
        if self.request_count > MAX_REQUESTS:
            raise AssertionError(f"A CLI command sent more than {MAX_REQUESTS} requests.")
        url = urlsplit(request.url)
        if url.hostname == "management.azure.com" and request.method == "PATCH" and url.path == self.AGENT_ID:
            return self._update_agent(request)
        if url.hostname == "management.azure.com" and request.method == "GET" and url.path == self.AGENT_ID:
            return self._reply(request, 200, self._agent_resource())
        if (url.hostname == "management.azure.com" and request.method == "GET"
                and url.path in (self.OPERATION_PATH, self.LOCATION_PATH)):
            self.status_checks.append(url.path)
            if self.failing_status_checks:
                self.failing_status_checks -= 1
                return self._reply(request, 503, {"error": {"code": "ServiceUnavailable", "message": "Try again."}})
            statuses, configuration = self.operation
            if self.update_gate is not None and not self.update_gate.is_set():
                self.update_gate.wait(0.01)
                status = "InProgress"
            else:
                status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
            if status != "InProgress":
                self.operation = None
                if status == "Succeeded":
                    self.agent["properties"]["knowledgeGraphConfiguration"] = configuration
            if url.path == self.LOCATION_PATH:
                # A Location answers 202 until the operation ends, then with the agent.
                if status == "InProgress":
                    return self._reply(request, 202, headers={"Location": request.url, "Retry-After": "15"})
                return self._reply(request, 200, self._agent_resource())
            payload = {"status": status}
            if status == "Failed":
                payload["error"] = {"code": "InternalServerError", "message": "Something went wrong."}
            return self._reply(request, 200, payload)
        self.unexpected_requests.append(f"{request.method} {request.url}")
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def _update_agent(self, request):
        if self.forbid_agent_updates:
            return self._reply(request, 403, {"error": {
                "code": "AuthorizationFailed",
                "message": "The client 'someone@contoso.com' does not have authorization to perform action "
                           f"'Microsoft.App/agents/write' over scope '{self.AGENT_ID}'."}})
        if self.operation is not None:
            return self._reply(request, 409, {"error": {
                "code": "OperationConflict", "message": "Agent 'testagent' is currently being provisioned."}})
        configuration = json.loads(request.body)["properties"]["knowledgeGraphConfiguration"]
        self.agent_updates.append(copy.deepcopy(configuration))
        identity = configuration.get("identity") or ""
        attached = self.agent["identity"].get("userAssignedIdentities") or {}
        if not (identity.casefold() == "system" and self.agent["identity"].get("principalId")
                or any(key.casefold() == identity.casefold() for key in attached)):
            return self._reply(request, 400, {"error": {
                "code": "InvalidIdentity",
                "message": f"The identity value '{identity}' of 'KnowledgeGraphConfiguration' is invalid: "
                           "the referenced managed identity must be set in the agent."}})
        scopes = []
        for scope in configuration.get("managedResources") or []:
            if scope.casefold() not in {kept.casefold() for kept in scopes}:
                scopes.append(scope)
        self.operation = (["InProgress", self.operation_outcome], {"identity": identity, "managedResources": scopes})
        path = self.LOCATION_PATH if self.operation_header == "Location" else self.OPERATION_PATH
        return self._reply(request, 202, headers={
            self.operation_header: f"https://management.azure.com{path}?api-version=2026-01-01", "Retry-After": "15"})

    def _managed_resources(self):
        return self.agent["properties"].get("knowledgeGraphConfiguration", {}).get("managedResources")

    @staticmethod
    def _listed_assignments(output):
        """The role assignments 'managed-resource list' printed, without their managedResource flags."""
        return [{key: value for key, value in item.items() if key != "managedResource"}
                for item in json.loads(output) if "roleDefinitionName" in item]

    def _add_assignment(self, principal, role, scope):
        self.next_assignment_id += 1
        assignment = {
            "id": f"assignment-{self.next_assignment_id}",
            "principalId": principal,
            "principalType": "ServicePrincipal",
            "roleDefinitionName": role,
            "scope": scope,
        }
        self.assignments.append(assignment)
        return copy.deepcopy(assignment)

    def _nested_command(self, cli_ctx, *args, **kwargs):
        del cli_ctx, kwargs
        self.assertNotEqual(args[:1], ("ad",), f"Microsoft Graph command: {args}")
        if args[:3] == ("sre", "identity", "show"):
            return copy.deepcopy(self.agent["identity"])
        if args[:3] == ("sre", "agent", "show"):
            return {"id": self.AGENT_ID, "name": "testagent", **copy.deepcopy(self.agent)}
        if args[:2] == ("account", "show"):
            subscription = args[args.index("--subscription") + 1]
            self.assertIn(subscription, ("target-sub", self.SUBSCRIPTION))
            return {"id": self.SUBSCRIPTION}
        self.assertEqual(args[:2], ("role", "assignment"), f"Unexpected command: {args}")
        self.assertNotIn("--assignee", args, f"--assignee resolves through Microsoft Graph: {args}")
        self.role_commands.append(args)
        flags = [arg for arg in args[3:] if arg == "--all"]
        pairs = [arg for arg in args[3:] if arg != "--all"]
        options = dict(zip(pairs[0::2], pairs[1::2]))
        principal = options["--assignee-object-id"]
        action = args[2]
        if action == "list":
            self.assertEqual(options.get("--fill-principal-name"), "false", f"Graph names: {args}")
            if "--all" in flags:
                subscription_scope = f"/subscriptions/{self.SUBSCRIPTION}"
                matches = [
                    assignment for assignment in self.assignments
                    if assignment["scope"] == subscription_scope
                    or assignment["scope"].startswith(subscription_scope + "/")
                ]
            else:
                matches = [
                    assignment for assignment in self.assignments
                    if assignment["scope"] == options["--scope"]
                    and assignment["roleDefinitionName"] == options.get("--role", assignment["roleDefinitionName"])
                ]
            return copy.deepcopy([a for a in matches if a["principalId"] == principal])
        role, scope = options["--role"], options["--scope"]
        if action == "create":
            self.assertEqual(options.get("--assignee-principal-type"), "ServicePrincipal")
            return self._add_assignment(principal, role, scope)
        self.assertEqual(action, "delete")
        if role in self.failing_role_deletes:
            raise CLIError(f"(AuthorizationFailed) The client can't delete the '{role}' role assignment.")
        self.assignments[:] = [
            assignment for assignment in self.assignments
            if (assignment["principalId"], assignment["roleDefinitionName"], assignment["scope"])
            != (principal, role, scope)
        ]
        return None

    def _invoke(self, action, *arguments, succeeds=True):
        cli = get_default_cli()
        output, errors = io.StringIO(), io.StringIO()
        capture = logging.StreamHandler(errors)
        capture.setLevel(logging.WARNING)
        with redirect_stdout(output), redirect_stderr(errors), \
                patch.object(logging.getLogger("cli"), "handlers", [capture]):
            try:
                code = cli.invoke([
                    "sre", "managed-resource", action,
                    "--agent-name", "testagent", "--resource-group", "agent-rg",
                    *arguments,
                ], out_file=output)
            except SystemExit as ex:
                code = ex.code
        if succeeds:
            self.assertEqual(code, 0, errors.getvalue())
        else:
            self.assertNotEqual(code, 0, "An invalid identity/scope was accepted.")
        return output.getvalue(), errors.getvalue()

    def _scope_arguments(self, action):
        return [] if action == "list" else ["--scope", self.SCOPE]

    def test_default_sami_grant_list_revoke_ignores_runtime_uami(self):
        output, _ = self._invoke("grant", "--scope", self.SCOPE)
        granted = json.loads(output)
        self.assertEqual(
            {(item["principalId"], item["roleDefinitionName"], item["scope"]) for item in granted},
            {
                (self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE),
                (self.SYSTEM_PRINCIPAL, "Monitoring Contributor", self.SCOPE),
            },
        )
        self.assertCountEqual(self.assignments, granted)
        for arguments in ([], ["--identity", "system"]):
            with self.subTest(arguments=arguments):
                output, _ = self._invoke("list", *arguments)
                self.assertCountEqual(self._listed_assignments(output), granted)
        output, _ = self._invoke("revoke", "--scope", self.SCOPE)
        self.assertEqual(output.strip(), "")
        self.assertEqual(self.assignments, [])

    def test_granting_again_returns_existing_assignments_without_create(self):
        first = json.loads(self._invoke("grant", "--scope", self.SCOPE)[0])
        self.role_commands.clear()
        second = json.loads(self._invoke("grant", "--scope", self.SCOPE)[0])
        self.assertCountEqual(second, first)
        self.assertEqual(len(self.assignments), 2)
        self.assertEqual([command[2] for command in self.role_commands], ["list", "list"])

    def test_roles_override_the_default_pair(self):
        self._add_assignment(self.SYSTEM_PRINCIPAL, "Monitoring Contributor", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        roles = ["Reader", "Monitoring Reader", "Contributor"]
        output, _ = self._invoke("grant", "--scope", self.SCOPE, "--roles", *roles)
        self.assertEqual(
            {(item["principalId"], item["roleDefinitionName"], item["scope"]) for item in json.loads(output)},
            {(self.SYSTEM_PRINCIPAL, role, self.SCOPE) for role in roles},
        )
        self._invoke("revoke", "--scope", self.SCOPE, "--roles", *roles)
        self.assertEqual(self.assignments, preserved)

    def test_uami_grant_list_revoke_preserves_unrelated_assignments(self):
        for principal, role, scope in (
            (self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE),
            (self.OTHER_PRINCIPAL, "Monitoring Contributor", self.SCOPE),
            (self.UAMI_PRINCIPAL, "Owner", self.SCOPE),
            (self.UAMI_PRINCIPAL, "Reader", f"/subscriptions/{self.SUBSCRIPTION}"),
            (self.UAMI_PRINCIPAL, "Monitoring Contributor", self.SCOPE + "/providers/Microsoft.Storage/storageAccounts/store"),
            (self.UAMI_PRINCIPAL, "Reader", f"/subscriptions/{self.OTHER_SUBSCRIPTION}"),
            (self.UAMI_PRINCIPAL, "Reader", "/providers/Microsoft.Management/managementGroups/other-mg"),
        ):
            self._add_assignment(principal, role, scope)
        preserved = copy.deepcopy(self.assignments)

        output, _ = self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        granted = json.loads(output)
        self.assertEqual(
            {(item["principalId"], item["roleDefinitionName"], item["scope"]) for item in granted},
            {
                (self.UAMI_PRINCIPAL, "Reader", self.SCOPE),
                (self.UAMI_PRINCIPAL, "Monitoring Contributor", self.SCOPE),
            },
        )
        output, _ = self._invoke("list", "--identity", self.UAMI_ID)
        self.assertCountEqual(self._listed_assignments(output), [preserved[2], preserved[3], preserved[4], *granted])
        self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self.assignments, preserved)

    def test_another_attached_uami_can_be_selected_instead_of_runtime_identity(self):
        output, _ = self._invoke("grant", "--identity", self.OTHER_UAMI_ID, "--scope", self.SCOPE)
        granted = json.loads(output)
        self.assertEqual({item["principalId"] for item in granted}, {self.OTHER_PRINCIPAL})
        self.assertCountEqual(self.assignments, granted)
        output, _ = self._invoke("list", "--identity", self.OTHER_UAMI_ID)
        self.assertCountEqual(self._listed_assignments(output), granted)
        self._invoke("revoke", "--identity", self.OTHER_UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self.assignments, [])

    def test_uami_only_agent_with_several_uamis_requires_explicit_selection(self):
        self.agent["identity"].pop("principalId")
        self.agent["identity"]["type"] = "UserAssigned"
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        output, _ = self._invoke("list", "--identity", self.UAMI_ID)
        granted = self._listed_assignments(output)
        self.assertEqual({item["principalId"] for item in granted}, {self.UAMI_PRINCIPAL})
        self.assertEqual(len(granted), 2)
        for action in ("grant", "list", "revoke"):
            with self.subTest(action=action):
                _, errors = self._invoke(action, *self._scope_arguments(action), succeeds=False)
                self.assertIn("no system-assigned identity and has 2 user-assigned identities", errors)
                self.assertIn(self.UAMI_ID, errors)
                self.assertEqual(self.assignments, granted)
        self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self.assignments, [])

    def test_uami_only_agent_with_one_uami_uses_it_by_default(self):
        # As in a lab, where the agent's runtime configuration named that identity too.
        self.agent["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {
            self.UAMI_ID: self.agent["identity"]["userAssignedIdentities"][self.UAMI_ID]}}
        output, errors = self._invoke("grant", "--scope", self.SCOPE)
        self.assertEqual({item["principalId"] for item in json.loads(output)}, {self.UAMI_PRINCIPAL})
        self.assertIn(f"user-assigned identity '{self.UAMI_ID}'", errors)
        output, _ = self._invoke("list")
        self.assertCountEqual(self._listed_assignments(output), self.assignments)
        self._invoke("revoke", "--scope", self.SCOPE)
        self.assertEqual(self.assignments, [])
        # Asking for the system-assigned identity still fails.
        _, errors = self._invoke("list", "--identity", "system", succeeds=False)
        self.assertIn("has no system-assigned managed identity", errors)

    def test_identity_selection_is_visible_even_when_list_is_empty(self):
        for arguments, principal, description in (
            ([], self.SYSTEM_PRINCIPAL, "system-assigned"),
            (["--identity", "SYSTEM"], self.SYSTEM_PRINCIPAL, "system-assigned"),
            (["--identity", self.UAMI_ID.upper()], self.UAMI_PRINCIPAL, self.UAMI_ID),
        ):
            with self.subTest(arguments=arguments):
                output, errors = self._invoke("list", *arguments)
                self.assertEqual(json.loads(output), [])
                self.assertIn(principal, errors)
                self.assertIn(description, errors)

    def test_invalid_identity_choices_are_rejected_before_any_role_change(self):
        self._add_assignment(self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        for selector in (
            "", " ", "runtime", "system-assigned", self.UAMI_PRINCIPAL,
            self.SCOPE, self.UAMI_ID + "/child", self.UAMI_ID + "?query=invalid",
        ):
            for action in ("grant", "list", "revoke"):
                with self.subTest(selector=selector, action=action):
                    _, errors = self._invoke(
                        action, "--identity", selector, *self._scope_arguments(action), succeeds=False,
                    )
                    self.assertIn("--identity", errors)
                    self.assertEqual(self.assignments, preserved)

    def test_unassigned_uami_is_rejected_for_all_commands(self):
        self._add_assignment(self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        for action in ("grant", "list", "revoke"):
            with self.subTest(action=action):
                _, errors = self._invoke(
                    action, "--identity", self.UAMI_ID + "-unassigned",
                    *self._scope_arguments(action), succeeds=False,
                )
                self.assertIn("not assigned", errors)
                self.assertEqual(self.assignments, preserved)

    def test_missing_uami_principal_metadata_never_falls_back_to_sami(self):
        self._add_assignment(self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        for metadata in (None, {}, {"clientId": "client-only"}, {"principalId": ""}, {"principalId": 123}):
            self.agent["identity"]["userAssignedIdentities"][self.UAMI_ID] = metadata
            for action in ("grant", "list", "revoke"):
                with self.subTest(metadata=metadata, action=action):
                    _, errors = self._invoke(
                        action, "--identity", self.UAMI_ID, *self._scope_arguments(action), succeeds=False,
                    )
                    self.assertIn("principal ID", errors)
                    self.assertEqual(self.assignments, preserved)

    def test_missing_identity_argument_value_is_rejected_by_cli_parser(self):
        for action in ("grant", "list", "revoke"):
            with self.subTest(action=action):
                _, errors = self._invoke(
                    action, *self._scope_arguments(action), "--identity", succeeds=False,
                )
                self.assertIn("--identity", errors)
                self.assertEqual(self.assignments, [])

    def test_malformed_attached_identity_metadata_is_rejected(self):
        self._add_assignment(self.SYSTEM_PRINCIPAL, "Reader", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        for identity in (None, [], {"userAssignedIdentities": None}, {"userAssignedIdentities": []}):
            self.agent["identity"] = identity
            for action in ("grant", "list", "revoke"):
                with self.subTest(identity=identity, action=action):
                    _, errors = self._invoke(
                        action, "--identity", self.UAMI_ID, *self._scope_arguments(action), succeeds=False,
                    )
                    self.assertIn("Could not read", errors)
                    self.assertEqual(self.assignments, preserved)

    def test_existing_scope_forms_work_with_selected_uami(self):
        for arguments, expected_scope in (
            (["--target-subscription", "target-sub"], f"/subscriptions/{self.SUBSCRIPTION}"),
            (["--target-subscription", "target-sub", "--target-rg", "monitored-rg"], self.SCOPE),
            (["--management-group", "my-mg"], "/providers/Microsoft.Management/managementGroups/my-mg"),
            (["--scope", self.SCOPE + "/providers/Microsoft.Storage/storageAccounts/store"],
             self.SCOPE + "/providers/Microsoft.Storage/storageAccounts/store"),
        ):
            with self.subTest(arguments=arguments):
                self._invoke("grant", "--identity", self.UAMI_ID, *arguments)
                self.assertEqual(
                    {(item["principalId"], item["roleDefinitionName"], item["scope"]) for item in self.assignments},
                    {
                        (self.UAMI_PRINCIPAL, "Reader", expected_scope),
                        (self.UAMI_PRINCIPAL, "Monitoring Contributor", expected_scope),
                    },
                )
                self._invoke("revoke", "--identity", self.UAMI_ID, *arguments)
                self.assertEqual(self.assignments, [])

    def test_invalid_scope_combinations_do_not_change_roles(self):
        self._add_assignment(self.UAMI_PRINCIPAL, "Reader", self.SCOPE)
        preserved = copy.deepcopy(self.assignments)
        for arguments in (
            [],
            ["--scope", self.SCOPE, "--target-subscription", "target-sub"],
            ["--target-rg", "monitored-rg"],
            ["--management-group", "my-mg", "--target-subscription", "target-sub"],
        ):
            for action in ("grant", "revoke"):
                with self.subTest(arguments=arguments, action=action):
                    self._invoke(action, "--identity", self.UAMI_ID, *arguments, succeeds=False)
                    self.assertEqual(self.assignments, preserved)

    def test_grant_lists_the_scope_on_the_managed_resources_page_and_revoke_takes_it_off(self):
        # The knowledge graph reads as the user-assigned identity, as on an agent made in the portal.
        _, errors = self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertNotIn("reads its managed resources", errors)
        output, _ = self._invoke("list", "--identity", self.UAMI_ID)
        self.assertEqual({(item["roleDefinitionName"], item["managedResource"]) for item in json.loads(output)},
                         {("Reader", True), ("Monitoring Contributor", True)})
        self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self._managed_resources(), [])
        self.assertEqual(self.assignments, [])
        # The service replaces the whole configuration, so the identity goes with every list.
        self.assertEqual(self.agent_updates, [{"identity": self.UAMI_ID, "managedResources": [self.SCOPE]},
                                              {"identity": self.UAMI_ID, "managedResources": []}])

    def test_a_grant_as_another_identity_leaves_the_managed_resources_alone(self):
        # The knowledge graph reads as the user-assigned identity; the grant uses the system-assigned one.
        _, errors = self._invoke("grant", "--scope", self.SCOPE)
        self.assertEqual({(item["principalId"], item["roleDefinitionName"]) for item in self.assignments},
                         {(self.SYSTEM_PRINCIPAL, "Reader"), (self.SYSTEM_PRINCIPAL, "Monitoring Contributor")})
        self.assertIsNone(self._managed_resources())
        self.assertEqual(self.agent_updates, [])
        self.assertIn(f"reads its managed resources as user-assigned identity '{self.UAMI_ID}', not as the "
                      "identity used here, so they weren't changed.", errors)
        self.assertIn(f"--identity {self.UAMI_ID}", errors)

    def test_a_revoke_as_another_identity_leaves_the_managed_resources_alone(self):
        # The knowledge graph reads as the user-assigned identity; the revoke uses the system-assigned one.
        self.agent["properties"]["knowledgeGraphConfiguration"]["managedResources"] = [self.SCOPE]
        for role in ("Reader", "Monitoring Contributor"):
            self._add_assignment(self.SYSTEM_PRINCIPAL, role, self.SCOPE)
        _, errors = self._invoke("revoke", "--scope", self.SCOPE)
        self.assertEqual(self.assignments, [])
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertEqual(self.agent_updates, [])
        self.assertIn(f"reads its managed resources as user-assigned identity '{self.UAMI_ID}', not as the "
                      "identity used here, so they weren't changed.", errors)

    def test_a_partial_revoke_keeps_the_scope_listed(self):
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        _, errors = self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE, "--roles", "Reader")
        self.assertEqual([assignment["roleDefinitionName"] for assignment in self.assignments],
                         ["Monitoring Contributor"])
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertIn(f"'{self.SCOPE}' stays on the managed resources of agent 'testagent', because user-assigned "
                      f"identity '{self.UAMI_ID}' still has 'Monitoring Contributor' there.", errors)
        self.assertEqual(len(self.agent_updates), 1)

    def test_a_revoke_that_removes_the_last_roles_takes_the_scope_off(self):
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE, "--roles", "Reader")
        _, errors = self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE,
                                 "--roles", "Monitoring Contributor")
        self.assertEqual(self.assignments, [])
        self.assertEqual(self._managed_resources(), [])
        self.assertNotIn("stays on the managed resources", errors)

    def test_a_revoke_that_fails_part_way_leaves_the_scope_listed(self):
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.failing_role_deletes.add("Monitoring Contributor")
        _, errors = self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE, succeeds=False)
        self.assertIn(f"Removed 'Reader' on '{self.SCOPE}', but removing 'Monitoring Contributor' failed: "
                      "(AuthorizationFailed)", errors)
        self.assertIn("The managed resources of agent 'testagent' weren't changed.", errors)
        self.assertEqual([assignment["roleDefinitionName"] for assignment in self.assignments],
                         ["Monitoring Contributor"])
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertEqual(len(self.agent_updates), 1)

    def test_an_agent_without_a_knowledge_graph_identity_gets_the_granted_one(self):
        # As 'az sre agent create' leaves an agent. The service refuses managed resources without an identity.
        for identity, uami_only in (("system", False), (self.UAMI_ID, True)):
            with self.subTest(identity=identity):
                self.agent["properties"].pop("knowledgeGraphConfiguration", None)
                if uami_only:
                    self.agent["identity"] = {"type": "UserAssigned", "userAssignedIdentities": {
                        self.UAMI_ID: self.agent["identity"]["userAssignedIdentities"][self.UAMI_ID]}}
                self._invoke("grant", "--scope", self.SCOPE)
                self.assertEqual(self.agent["properties"]["knowledgeGraphConfiguration"],
                                 {"identity": identity, "managedResources": [self.SCOPE]})
                self._invoke("revoke", "--scope", self.SCOPE)
                self.assertEqual(self.agent["properties"]["knowledgeGraphConfiguration"],
                                 {"identity": identity, "managedResources": []})

    def test_list_shows_managed_resources_with_and_without_role_assignments(self):
        portal_scope = "/providers/Microsoft.Management/managementGroups/portal-mg"
        self.agent["properties"]["knowledgeGraphConfiguration"]["managedResources"] = [self.SCOPE.upper(), portal_scope]
        listed = self._add_assignment(self.UAMI_PRINCIPAL, "Reader", self.SCOPE)
        unlisted = self._add_assignment(self.UAMI_PRINCIPAL, "Reader", f"/subscriptions/{self.SUBSCRIPTION}")
        output, errors = self._invoke("list", "--identity", self.UAMI_ID)
        self.assertCountEqual(json.loads(output), [
            dict(listed, managedResource=True), dict(unlisted, managedResource=False),
            {"scope": portal_scope, "managedResource": True}])
        self.assertNotIn("reads its managed resources", errors)
        _, errors = self._invoke("list")
        self.assertIn(f"reads its managed resources as user-assigned identity '{self.UAMI_ID}'", errors)
        self.assertEqual(self.agent_updates, [])

    def test_a_listed_scope_or_an_unlisted_revoke_sends_no_agent_update(self):
        self.agent["properties"]["knowledgeGraphConfiguration"]["managedResources"] = [self.SCOPE.upper()]
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        other = f"/subscriptions/{self.SUBSCRIPTION}/resourceGroups/other-rg"
        for role in ("Reader", "Monitoring Contributor"):
            self._add_assignment(self.UAMI_PRINCIPAL, role, other)
        self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", other)
        self.assertEqual(self.agent_updates, [])
        self.assertEqual({assignment["scope"] for assignment in self.assignments}, {self.SCOPE})

    def test_a_failed_or_canceled_agent_update_is_reported_and_running_grant_again_finishes_it(self):
        for outcome, reported in (("Failed", "failed: Something went wrong."),
                                  ("Canceled", "was canceled: no reason given")):
            with self.subTest(outcome=outcome):
                self.operation_outcome = outcome
                _, errors = self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE, succeeds=False)
                self.assertIn(f"The roles on '{self.SCOPE}' were granted, but adding the scope to the managed "
                              f"resources of agent 'testagent' failed: The agent's update {reported}", errors)
                self.assertEqual(len(self.assignments), 2)
                self.assertIsNone(self._managed_resources())
        self.operation_outcome = "Succeeded"
        self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertEqual(len(self.assignments), 2)

    def test_a_grant_waits_for_the_agent_update_however_the_service_reports_it(self):
        # In the live check, the service gave the operation's status as Azure-AsyncOperation. A status check that
        # fails, as a gateway's can, is sent again, and an operation given only as a Location is followed too.
        for header, failing in (("Azure-AsyncOperation", 1), ("Location", 0)):
            with self.subTest(header=header):
                self.agent["properties"]["knowledgeGraphConfiguration"] = {"identity": self.UAMI_ID}
                self.status_checks.clear()
                self.operation_header, self.failing_status_checks = header, failing
                self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
                self.assertEqual(self._managed_resources(), [self.SCOPE])
                path = self.LOCATION_PATH if header == "Location" else self.OPERATION_PATH
                self.assertEqual(self.status_checks, [path] * (2 + failing))

    def _end_agent_updates(self):
        """Let the agent update that a CLI command stopped waiting for end, and the thread of AAZ's poller with it,
        before the fake network goes away."""
        self.update_gate.set()
        for thread in threading.enumerate():
            if thread.name.startswith("AAZLROPoller("):
                thread.join(10)
                self.assertFalse(thread.is_alive())

    def test_a_grant_whose_agent_update_doesnt_end_fails_when_its_wait_does(self):
        # The wait is AGENT_UPDATE_TIMEOUT_SECONDS, 10 minutes; a shorter one keeps the test quick.
        self.update_gate = threading.Event()
        self.addCleanup(self._end_agent_updates)
        with patch("azext_sre.custom.AGENT_UPDATE_TIMEOUT_SECONDS", 0.5):
            _, errors = self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE, succeeds=False)
        self.assertIn(f"The roles on '{self.SCOPE}' were granted, but adding the scope to the managed resources "
                      "of agent 'testagent' failed: The agent's update didn't finish within", errors)
        self.assertEqual(len(self.assignments), 2)
        self.assertIsNone(self._managed_resources())

    def test_a_grant_that_cant_change_the_agent_grants_the_roles_and_warns(self):
        self.forbid_agent_updates = True
        _, errors = self._invoke("grant", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual({item["roleDefinitionName"] for item in self.assignments},
                         {"Reader", "Monitoring Contributor"})
        self.assertIsNone(self._managed_resources())
        self.assertIn(f"The roles on '{self.SCOPE}' were granted, but the scope isn't on the managed resources of "
                      "agent 'testagent', because the signed-in account can't change the agent. Someone with write "
                      "access to the agent can add the scope on the portal's Managed resources page, or run "
                      "'az sre managed-resource grant' again.", errors)

    def test_a_revoke_that_cant_change_the_agent_removes_the_roles_and_warns(self):
        self.agent["properties"]["knowledgeGraphConfiguration"]["managedResources"] = [self.SCOPE]
        for role in ("Reader", "Monitoring Contributor"):
            self._add_assignment(self.UAMI_PRINCIPAL, role, self.SCOPE)
        self.forbid_agent_updates = True
        _, errors = self._invoke("revoke", "--identity", self.UAMI_ID, "--scope", self.SCOPE)
        self.assertEqual(self.assignments, [])
        self.assertEqual(self._managed_resources(), [self.SCOPE])
        self.assertIn(f"The roles on '{self.SCOPE}' were removed, but the scope stays on the managed resources of "
                      "agent 'testagent', because the signed-in account can't change the agent. Someone with write "
                      "access to the agent can remove the scope on the portal's Managed resources page.", errors)
        # Running revoke again would fail with "No matched assignments", so the warning doesn't suggest it.
        self.assertNotIn("again", errors)


if __name__ == "__main__":
    unittest.main()
