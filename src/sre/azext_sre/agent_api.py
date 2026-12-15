# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Rules for every call to an agent's own API, shared by the generated data-plane CLI commands (data_plane.py)
and custom.py's _data_plane_request: when a request is sent again and how long it waits first, how the API's error
bodies read, and what an error tells the user, including the roles a 403 needs."""

import json
import time

from azure.cli.core.azclierror import (
    AzCLIError, AzureInternalError, AzureResponseError, BadRequestError, CLIError, ForbiddenError,
    ResourceNotFoundError, UnauthorizedError)
from azure.core.exceptions import AzureError
from knack.log import get_logger

from .roles import role_names

logger = get_logger(__name__)

# What the agent's API answers while its gateway can't reach the agent, as for a minute or two after it starts.
GATEWAY_STATUSES = (502, 503, 504)
# The statuses after which a request is sent again: throttling and the gateway errors. Never a 500, which the API
# answers bad OData with.
RETRY_STATUSES = (429, *GATEWAY_STATUSES)
# The waits before each new try. When the service sends Retry-After, its wait is used instead, up to MAX_RETRY_AFTER.
RETRY_DELAYS = (5, 10, 20)
MAX_RETRY_AFTER = 60
# Requests that are safe to send again after any of RETRY_STATUSES.
IDEMPOTENT_METHODS = ("GET", "PUT", "DELETE")
# Any other request, such as a POST that starts a thread or sends a message, could start the agent twice, so it's sent
# again only after one of these answers with Retry-After. A 429 or 503 says the service didn't take the request on,
# while a 502 or 504 can come back after the agent got it.
NOT_TAKEN_STATUSES = (429, 503)


class DataPlaneRouteUnavailableError(CLIError):
    """The agent endpoint does not serve the requested API route."""


def replace_message(error, message):
    """Change error's message in place and return it, keeping its type and everything else on it, such as the
    .response that callers check and the recommendations Azure CLI prints. Azure CLI shows an AzCLIError's error_msg,
    an azure-core error's message, and str() of any other error, which comes from its args."""
    error.args = (message,)
    if isinstance(error, AzCLIError):
        error.error_msg = message
    elif isinstance(error, AzureError):
        error.message = message
    return error


def retry_delay(method, response, retries):
    """Seconds to wait before sending the request again after this error response, or None to give up."""
    status = getattr(response, "status_code", None)
    if retries >= len(RETRY_DELAYS) or status not in RETRY_STATUSES:
        return None
    retry_after = response.headers.get("Retry-After")
    if method.upper() not in IDEMPOTENT_METHODS and not (retry_after and status in NOT_TAKEN_STATUSES):
        return None
    try:
        return min(max(float(retry_after), 0), MAX_RETRY_AFTER)
    except (TypeError, ValueError):
        return RETRY_DELAYS[retries]


def send(request, method, retry=True):
    """Run request(), which sends one request to the agent's API and raises an error that carries the response for
    an error status, until it succeeds or retry_delay gives up, with a warning before each new try.

    A gateway error can come back for a delete the agent carried out, so a DELETE sent again after one, which then
    gets 404, has succeeded; that returns None."""
    retries = 0
    gateway_error = None
    while True:
        try:
            return request()
        except Exception as ex:  # pylint: disable=broad-except
            response = getattr(ex, "response", None)
            status = getattr(response, "status_code", None)
            if status == 404 and method.upper() == "DELETE" and gateway_error:
                logger.warning(
                    "The agent's API answered %s to the delete, and the item was gone when the CLI tried again, so "
                    "it's deleted.", gateway_error)
                return None
            delay = retry_delay(method, response, retries) if retry and response is not None else None
            if delay is None:
                raise
            logger.warning("The agent's API answered %s; trying again in %s seconds.", status, f"{delay:g}")
            time.sleep(delay)
            retries += 1
            if status in GATEWAY_STATUSES:
                gateway_error = status


def service_message(text):
    """The agent API's own message from any of its five JSON error shapes, or None for an empty body."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    try:
        body = json.loads(text)
    except ValueError:
        return text[:500]
    if isinstance(body, str):
        return body
    if not isinstance(body, dict):
        return text[:500]
    error = body.get("error")
    if isinstance(error, str):
        return error
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        code = error.get("code")
        return f"{code}: {error['message']}" if isinstance(code, str) and code else error["message"]
    if isinstance(body.get("message"), str):
        return body["message"]
    # RFC 9457 problem details
    parts = [part for part in (body.get("title"), body.get("detail")) if isinstance(part, str) and part]
    errors = body.get("errors")
    if isinstance(errors, dict):
        for field, messages in errors.items():
            for message in messages if isinstance(messages, list) else [messages]:
                parts.append(f"{field}: {message}")
    return " ".join(parts) or text[:500]


def read_error(response):
    """(status, the API's own message or None, whether the body is a web page) for an error response, from azure-core
    in the generated CLI commands or from requests in custom.py."""
    content_type = response.headers.get("Content-Type")
    page = isinstance(content_type, str) and "html" in content_type.lower()
    try:
        text = response.text() if callable(response.text) else response.text
    except Exception:  # pylint: disable=broad-except
        text = None
    return response.status_code, None if page else service_message(text), page


def refuse_web_page(content_type, method, path):
    """Fail on a successful answer that holds the agent web app's page instead of data, as the agent's API gives for a
    GET on a route it doesn't have."""
    if isinstance(content_type, str) and "html" in content_type.lower():
        raise DataPlaneRouteUnavailableError(
            f"The agent doesn't support '{method} {path}' (it returned a web page, not data).")


def forbidden_message(roles, needs="This CLI command"):
    """What a 403 tells the user: the role or roles that would have worked, and how to grant the first one."""
    names = role_names(roles, "SRE Agent ")
    one = len(roles) == 1
    what = f"the {names} role on the agent" if one else f"one of these roles on the agent: {names}"
    return (f"The agent refused the request (403). {needs} needs {what}. Someone who can assign roles on the agent can "
            f"grant {'it' if one else 'one'}, for example with 'az sre access grant -g <group> --agent-name <agent> "
            f"--assignee <you> --role {roles[0]}'. A new role can take a few minutes to apply.")


def page_message(agent_url_given):
    """The error for a 500 with the agent's web page instead of an error body."""
    return ("The agent's API failed (500) and answered with its web page instead of an error. Try again, and if it "
            "keeps failing, " + ("ask the agent's owner to check it." if agent_url_given
                                 else "check the agent with 'az sre agent show'."))


def general_error(status, message, page, roles=None, agent_url_given=False):
    """(error class, text) for an error from the agent's API that no CLI command explains better.

    roles are the roles a 403 names. agent_url_given says whether the user named the agent with --agent-url, and so
    may have no access to its ARM resource, which changes the hints."""
    if status == 401:
        return UnauthorizedError, "The agent's API didn't accept your sign-in (401). Run 'az login' and try again."
    detail = message or "no details"
    if status == 403:
        if roles:
            return ForbiddenError, forbidden_message(roles)
        return ForbiddenError, f"The agent refused the request (403): {detail}. Your SRE Agent role may not allow it."
    if status == 404:
        if message is None:
            return CLIError, (
                "The agent's API answered 404 with no details, which it does while the agent is stopped or still "
                "starting. " + ("Try again in a minute, or ask the agent's owner to start it." if agent_url_given else
                                "Check its runningState with 'az sre agent show', start it with 'az sre agent start', "
                                "or try again in a minute."))
        return ResourceNotFoundError, f"The agent's API answered 404: {message}"
    if status in GATEWAY_STATUSES:
        return AzureInternalError, (f"The agent's API isn't answering ({status}: {detail}). If the agent was just "
                                    "started, it can take a minute or two to answer.")
    if status == 500 and page:
        return AzureInternalError, page_message(agent_url_given)
    if status == 400:
        return BadRequestError, f"The agent rejected the request (400): {detail}"
    if status >= 500:
        return AzureInternalError, f"The agent's API failed ({status}): {detail}"
    return AzureResponseError, f"The agent's API answered {status}: {detail}"
