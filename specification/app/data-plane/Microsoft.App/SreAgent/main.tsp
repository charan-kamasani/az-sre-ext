import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;

// PROVISIONAL: the service publishes no contract for this API yet. Routes and bodies come from the public API
// reference (https://sre.azure.com/docs/reference/api-reference), the Azure MCP Server (microsoft/mcp,
// tools/Azure.Mcp.Tools.SreAgent) and calls to a running agent; the routes to cancel, rename and delete a thread,
// create an incident, search memory, run scheduled tasks and test connectors aren't in either.
// docs/data-plane-commands.md records what runs against agents showed of the routes' paging, ordering, fields, status
// codes and error bodies, and what is still to confirm live.
// aaz-dev accepts only the {"error": {"code", "message"}} error shape, so every operation declares that one.
// The @info version is a local snapshot label, not a wire api-version. It names the Swagger's version folder, and
// DATA_PLANE_VERSION in scripts/generate_sre_extension.py must match it.

/**
 * The SRE Agent's own API. Lists have no nextLink or total. Invalid OData (an unknown or unsupported filter field,
 * a syntax error, or a negative or non-numeric top or skip) returns 500 with the agent web app's HTML page instead
 * of a 400. Error bodies come in five shapes: RFC 9457 problem details, {"error": "..."}, {"error": {"code",
 * "message"}}, {"message": "..."} and a bare JSON string. Threads, messages, attention items, subagents, incident
 * counts, agent commands, decision results and OBO scopes are open-ended objects, so fields the service adds to them
 * are kept; fields it adds to the lists that hold them, or to an error body, aren't.
 */
@service(#{ title: "SRE Agent data plane (provisional)" })
@info(#{ version: "2026-11-20-preview" })
@server(
  "{agentEndpoint}",
  "The agent's own API.",
  {
    /** The agent's endpoint: properties.agentEndpoint of its Microsoft.App/agents resource. */
    agentEndpoint: url,
  }
)
@useAuth(OAuth2Auth<[
  {
    type: OAuth2FlowType.implicit;
    authorizationUrl: "https://login.microsoftonline.com/common/oauth2/authorize";
    scopes: ["https://azuresre.dev/.default"];
  }
]>)
namespace SreAgent;

// The one error shape aaz-dev accepts. The service description lists the shapes the service really returns.
@error
model ErrorResponse {
  error?: ErrorDetail;
}

model ErrorDetail {
  code?: string;
  message?: string;
}

model CreateThreadRequest {
  startMessage: StartMessage;
}

model StartMessage {
  /** The first message. */
  @minLength(1)
  text: string;

  /** Name of the subagent that answers this message. Later messages without it go to the main agent. The service ignores an unknown name and uses the main agent. */
  @minLength(1)
  agent?: string;
}

model SendMessageRequest {
  /** The message. */
  @minLength(1)
  text: string;

  /** Name of the subagent that answers this message. Later messages without it go to the main agent. The service ignores an unknown name and uses the main agent. */
  @minLength(1)
  agent?: string;
}

model RenameThreadRequest {
  /** The new title, up to 500 characters. */
  @minLength(1)
  @maxLength(500)
  title: string;
}

/** How the agent works on a thread: Review waits for approval before actions such as Azure CLI writes, Autonomous acts without asking, and ReadOnly only reads. */
union ThreadMode {
  "Review",
  "Autonomous",
  "ReadOnly",
}

// On an agent in review mode, Review or ReadOnly; Autonomous returned 400. The service ignores case.
model SetThreadModeRequest {
  /** The thread's new mode. */
  agentMode: ThreadMode;
}

/** An incident to open as a thread. */
model CreateIncidentRequest {
  /** The incident's title. */
  @minLength(1)
  title: string;

  /** What's wrong, for the agent to investigate. */
  @minLength(1)
  description: string;

  /** The incident's ID, such as its number on an incident platform. The thread keeps it as status.incidentStatus.incidentId, which the thread list's incidentId filter matches, and its title starts with "#<id>: ". An ID another incident has isn't refused; the new incident gets its own thread. */
  @minLength(1)
  incidentId?: string;
}

/** A conversation with the agent, including incident investigations. The service fills in the author. */
model Thread {
  @format("uuid") id?: string;
  title?: string;

  /** Where the thread came from, for example Conversation, Incident or ScheduledTask. */
  source?: string;

  createdTimestamp?: utcDateTime;
  modifiedTimestamp?: utcDateTime;
  threadOrigin?: string;
  agentMode?: string;
  incidentDetails?: Record<unknown>;

  /** Holds actionsStatus and incidentStatus. It isn't the run state. */
  status?: Record<unknown>;

  ...Record<unknown>;
}

model ThreadList {
  @pageItems
  value?: Thread[];
}

/** An item waiting on a user, such as an agent command that needs approval. */
model AttentionItem {
  @format("uuid") threadId?: string;
  title?: string;
  source?: string;

  /** For example "Approval, CliExecution", or "Question" when the agent asked a question. */
  pendingOn?: string;

  pendingSince?: utcDateTime;
  reason?: string;
  executionId?: string;

  /** For example azCliExecution. */
  executionType?: string;

  ...Record<unknown>;
}

model AttentionItemList {
  @pageItems
  value?: AttentionItem[];
}

/** A message in a thread. Besides text, a message has one field per kind of content, such as approval (a tool approval), azCliExecution, kubectlExecution, psqlExecution, mcpToolExecution, hookExecution, terminalResult, skillReadResult, fileWriteResult (a file the agent wrote, with its path) and userQuestion (a question the agent asked, with its options and status). */
model Message {
  @format("uuid") id?: string;
  timeStamp?: utcDateTime;

  /** role (User or SREAgent), userId and displayName. */
  author?: Record<unknown>;

  text?: string;
  isComplete?: boolean;

  /** Null on a plain message. Seen on the agent's messages: Reasoning for a reasoning summary, IntermediateUpdate for a note on its way, TrajectoryInsight for an insight it records about the run, and SkillRead for a skill it read. */
  messageType?: string;

  ...Record<unknown>;
}

model MessageList {
  @pageItems
  value?: Message[];

  /** Whether the agent is working on the thread. Seen: Processing, Idle, PendingApproval and Waiting (the agent asked a question). The API reference also lists Completed and Failed, which haven't been seen; a cancelled run ends Idle. */
  state?: string;
}

/** A subagent the main agent can hand work to. */
model Subagent {
  name?: string;
  type?: string;
  properties?: Record<unknown>;
  ...Record<unknown>;
}

/** Incident threads counted by incident status and by investigation status. */
model IncidentCounts {
  /** One entry per incident status. An incident without a status counts under "". */
  incidentStatusCounts?: StatusCount[];

  /** One entry per investigation status. */
  investigationStatusCounts?: StatusCount[];

  ...Record<unknown>;
}

model StatusCount {
  status?: string;
  count?: int32;
  ...Record<unknown>;
}

// The message fields that hold agent commands. Each kind's routes are under /api/v1/{executionType}. In checks that
// sent the kinds in lower case, the action route answered 405 for other execution fields of a message,
// mcpToolExecution and genevaActionExecution, as for a made-up kind (see docs/data-plane-commands.md).
/** The kinds of agent command that can wait for approval in review mode. Waiting azCliExecution and kubectlExecution agent commands were seen; a waiting psqlExecution one is to confirm live. */
union ExecutionType {
  "azCliExecution",
  "kubectlExecution",
  "psqlExecution",
}

/** An agent command, as a message's azCliExecution, kubectlExecution or psqlExecution field holds it. */
model Execution {
  id?: string;

  /** Seen: Pending, Running, PendingAuthorization, Completed, Failed and Cancelled. */
  status?: string;

  command?: string;
  description?: string;
  output?: string;
  error?: string;

  /** What the command needs when its status is PendingAuthorization, such as https://management.core.windows.net/.default. */
  requiredScopes?: string;

  ...Record<unknown>;
}

model ExecutionActionRequest {
  /** run approves the command, cancel rejects it. */
  action: "run" | "cancel";

  /** The caller's object ID. */
  @minLength(1)
  user: string;
}

/** The command's status after the action, with who decided and when. After a run, the status can lag: with the caller's permissions it said Running although the run had finished, so read /status for the result. */
model ExecutionActionResult {
  status?: string;

  /** Seen with status PendingAuthorization after a run with the caller's permissions: additional-scope-required, when the command didn't run. docs/data-plane-commands.md gives the scopes that got it. */
  reason?: string;

  ...Record<unknown>;
}

/** The scope, if any, that the agent's oboScope route gives for x-sreagent-obo-scope, for approving a command waiting for authorization; null in every live check. */
model OboScope {
  /** Null in every live check. */
  scope?: string | null;

  ...Record<unknown>;
}

/** Documents in the agent's memory that match a search. */
model MemorySearchResults {
  /** The matching text, most relevant first. Each match is a piece of a document of up to about 4,000 characters; a small text file's match is the file's whole stored JSON document. */
  results?: string[];

  ...Record<unknown>;
}

/** Whether the agent's memory and its kinds of retrieval are turned on. */
model MemoryStatus {
  enabled?: boolean;
  documentRetrievalEnabled?: boolean;
  trajectoryRetrievalEnabled?: boolean;
  userMemoryRetrievalEnabled?: boolean;
  message?: string;
  ...Record<unknown>;
}

/** A page of the files in the agent's memory. */
model MemoryFiles {
  files?: MemoryFile[];

  /** Gets the next page. Empty on the last page. */
  continuationToken?: string;

  ...Record<unknown>;
}

/** A file in the agent's memory. */
model MemoryFile {
  /** The file's name. A knowledge source's file was named knowledge_, the source's name and an extension, such as .md for a Markdown file, .txt for text and .html for a web page; a name with a dot got one too, as in knowledge_lfdoc.md.bin for a source named lfdoc.md. */
  name?: string;

  /** Whether the indexer has added the file. A new file took about a minute. */
  isIndexed?: boolean;

  /** Why the file isn't indexed. A new file has one until it's indexed. */
  errorReason?: string;

  ...Record<unknown>;
}

/** The indexer that adds documents to the agent's memory. */
model IndexerStatus {
  /** The indexer's health. It reads Running even when no indexing is in progress. */
  status?: string;

  /** The last indexing run: its status, start and end times, and the documents it processed and failed. */
  lastExecution?: Record<unknown>;

  ...Record<unknown>;
}

/** A scheduled task, as the agent's API lists it. */
model ScheduledTask {
  @format("uuid") id?: string;

  /** The task's name. A task created through Azure Resource Manager has its resource's name here. */
  name?: string;

  /** For example Active or Paused. */
  status?: string;

  cronExpression?: string;
  ...Record<unknown>;
}

/** A run of a scheduled task. */
model TaskExecution {
  executionTime?: utcDateTime;

  /** The thread the agent works in. */
  threadId?: string;

  success?: boolean;

  /** False while the agent works on the run. */
  completed?: boolean;

  ...Record<unknown>;
}

model TaskExecutionStarted {
  message?: string;
  execution?: TaskExecution;
  ...Record<unknown>;
}

/** A connector's definition. */
model ConnectorDefinition {
  name?: string;
  type?: string;
  tags?: Record<string>;

  /** The connector's settings. Its dataConnectorType is the connector's type, such as KnowledgeFile for a knowledge source made from a file. */
  properties?: Record<unknown>;

  ...Record<unknown>;
}

/** The result of a connection test. */
model ConnectionTestResult {
  connectorName?: string;
  success?: boolean;

  /** The tools the connector offers. */
  tools?: unknown[];

  /** When the test fails, why. For an MCP connector, it's the log of the connection, many lines long. */
  errorMessage?: string;

  ...Record<unknown>;
}

/** The agent's connection to a connector. */
model ConnectorStatus {
  name?: string;
  type?: string;
  healthy?: boolean;
  message?: string;

  /** For example Connecting or Connected. */
  status?: string;

  ...Record<unknown>;
}

/** A hook as it applies to one thread. */
model ThreadHook {
  name?: string;

  /** For example PreToolUse, PostToolUse or Stop. */
  eventType?: string;

  /** required, always or ondemand. A required hook, such as the five system__ hooks, can't be turned off. */
  activationMode?: string;

  description?: string;

  /** Whether the hook runs in this thread. */
  isActive?: boolean;

  isSystemHook?: boolean;

  /** Whether the hook can be turned on or off. */
  canModify?: boolean;

  ...Record<unknown>;
}

/** A thread's hooks. The list isn't paged. */
model ThreadHooks {
  hooks?: ThreadHook[];
  ...Record<unknown>;
}

/** What the service says it did. */
model ServiceMessage {
  message?: string;
  ...Record<unknown>;
}

// Seen live on 2026-12-09: a permission rule that says ask for RunAzCliWriteCommands made each Azure CLI write a
// record like this, and a decision with the scope the record names worked. GET /api/v1/approvals/{threadId} lists a
// thread's records too, with a record for each attempt to run a command with someone's permissions (all-zero ID,
// status Authorized).
/** A tool approval, as a message's approval field holds it: a tool call the agent waits to make, such as an Azure CLI write under a permission rule that says ask, or one already decided. The message's record shows the decision. */
model ToolApproval {
  @format("uuid") id?: string;
  threadId?: string;

  /** Pending while the agent waits, then Approved or Cancelled. A record with the all-zero ID and status Authorized notes that a command ran with someone's permissions. */
  status?: string;

  description?: string;

  /** The command, for a tool that runs an Azure CLI command. */
  command?: string;

  /** The tool (toolName) and its parameters, each with name, value and whether it's redacted or truncated. */
  display?: Record<unknown>;

  /** The scope a decision must name. */
  oboTokenScope?: string;

  /** What approving it for the thread allows from then on, such as RunAzCliWriteCommands(*az tag *). */
  promotionPattern?: string;

  /** Whether each call needs its own approval, so it can't be allowed for the thread. */
  perInvocationApproval?: boolean;

  createdTimestamp?: utcDateTime;
  decisionTimestamp?: utcDateTime;
  ...Record<unknown>;
}

/** The decision, with who made it. Its decisionTimestamp isn't when the decision was made; the thread's approval records have that. */
model ToolApprovalDecision {
  status?: string;
  decisionMakerName?: string;
  ...Record<unknown>;
}

/** Incidents on the agent's incident platform. */
model IncidentQueryResult {
  /** The incidents as the platform gives them, such as Azure Monitor alerts with id, title, status, priority and createdAt. */
  items?: Record<unknown>[];

  /** Not the number of matching incidents: it counted the incidents up to the end of the page asked for. */
  totalCount?: int32;

  ...Record<unknown>;
}

/** A response plan's filter, as the agent's API returns it. */
model IncidentFilter {
  name?: string;
  type?: string;

  /** The plan's match criteria and settings. */
  properties?: Record<unknown>;

  ...Record<unknown>;
}

/** A live report: a web page the agent wrote, which can query the agent's connectors each time it's opened. */
model LiveReport {
  /** livereport-<GUID>. */
  id?: string;

  /** The agent's name. */
  agentId?: string;

  name?: string;
  description?: string;
  createdAt?: utcDateTime;
  updatedAt?: utcDateTime;
  currentVersionNumber?: int32;

  /** The thread where the agent wrote the report. */
  authoringThreadId?: string;

  hasThumbnail?: boolean;
  ...Record<unknown>;
}

/** A live report, with its current version's HTML. */
model LiveReportWithHtml {
  report?: LiveReport;
  currentHtml?: string;
  ...Record<unknown>;
}

/** A version of a live report, as the agent saved it. */
model LiveReportVersion {
  versionNumber?: int32;
  createdAt?: utcDateTime;

  /** agent for a version the agent saved. */
  createdByUserId?: string;

  name?: string;
  description?: string;
  ...Record<unknown>;
}

/** A version of a live report, with its HTML. */
model LiveReportVersionWithHtml {
  ...LiveReportVersion;
  html?: string;
}

@route("/api/v1/threads")
interface Threads {
  /**
   * List threads, oldest first unless orderby gives another order.
   * @returns The threads.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @list
  @extension("x-ms-pageable", #{ nextLinkName: null })
  @get
  list(
    /** Sort order, as an OData orderby clause such as "modifiedTimestamp desc". Without it the service returns the oldest threads first. */
    @query orderby?: string,

    /** Maximum number of threads to return. */
    @query @pageSize @minValue(0) @maxValue(2147483647) top?: int32,

    /** Number of threads to skip, for paging. */
    @query @offset @minValue(0) @maxValue(2147483647) skip?: int32,

    /** OData filter. Filterable fields include source, title, id, incidentId, incidentStatus, threadOrigin, agentMode, favorite and modelTier, and nested fields such as incidentDetails/investigationStatus. Fields threads don't store, such as status, state, investigationStatus, type and waitReason, return 500. */
    @query filter?: string,
  ): ThreadList | ErrorResponse;

  /**
   * Start a thread. The agent then starts on the first message, and the thread's messages report its state. The Location header holds an internal address; use the body's id.
   * @returns The new thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @post
  create(@body body: CreateThreadRequest): {
    @statusCode statusCode: 201;
    @body body: Thread;
  } | ErrorResponse;

  /**
   * List items waiting on a user across the agent, such as agent commands that need approval. The items are not threads.
   * @returns The items.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @list
  @extension("x-ms-pageable", #{ nextLinkName: null })
  @route("/needsAttention")
  @get
  listNeedsAttention(): AttentionItemList | ErrorResponse;

  /**
   * Count incident threads by incident status and by investigation status. Other threads aren't counted.
   * @returns The counts.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/threadsCountByStatus")
  @get
  countByStatus(
    /** OData filter on the threads to count, as in the thread list. */
    @query filter?: string,
  ): IncidentCounts | ErrorResponse;

  /**
   * Get the thread for an Azure Monitor alert. An ID the agent doesn't know returns 404 with problem details.
   * @returns The thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/byAlertId/{alertId}")
  @get
  getByAlertId(
    /** The alert's ID, a GUID. */
    @path @format("uuid") alertId: string,
  ): Thread | ErrorResponse;

  /**
   * Get a thread. A missing thread returns 404 with problem details.
   * @returns The thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{threadId}")
  @get
  get(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,
  ): Thread | ErrorResponse;

  /**
   * Delete a thread, and the scheduled tasks whose threadId is that thread. A missing thread returns 404.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{threadId}")
  @delete
  delete(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,
  ): NoContentResponse | ErrorResponse;

  /**
   * Stop the agent's current run on a thread. The service discards the reply being written, and the thread's state becomes Idle. A thread the agent isn't working on also gets 202.
   * @returns "Cancellation in progress".
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{threadId}/cancel")
  @post
  cancel(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,
  ): {
    @statusCode statusCode: 202;
    @body body: string;
  } | ErrorResponse;

  /**
   * Change a thread's title. A missing thread returns 204 and nothing changes.
   * @returns The renamed thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{threadId}/title")
  @post
  rename(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    @body body: RenameThreadRequest,
  ): Thread | NoContentResponse | ErrorResponse;

  // Live on 2026-12-09: a new conversation thread's agentMode was null, the agent's own mode. Setting the agent's own
  // mode left it null; setting another one stored it. A mode set right after create came too late for the first
  // message, and the create request ignored an agentMode in its body.
  /**
   * Change the mode the agent works in on a thread, from its next message on. On an agent in review mode, Autonomous returns 400. A missing thread returns 404.
   * @returns The thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{threadId}/agentMode")
  @post
  setMode(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    @body body: SetThreadModeRequest,
  ): Thread | ErrorResponse;

  /**
   * Open an incident as a thread with source Incident. It opens with the agent's message giving the title, the description and any incident ID, and the agent starts on it. A missing title or description returns 400 with problem details. The Location header holds an internal address; use the body's id.
   * @returns The new thread.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/incidents")
  @post
  createIncident(@body body: CreateIncidentRequest): {
    @statusCode statusCode: 201;
    @body body: Thread;
  } | ErrorResponse;
}

@route("/api/v1/threads/{threadId}/messages")
interface ThreadMessages {
  /**
   * List a thread's messages, oldest first. The response's state says whether the agent is still working on the thread. top=0 returns the state without stored messages. While the agent is writing a reply, every page also starts with that reply, marked isComplete false.
   * @returns The messages and the thread's state.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @list
  @extension("x-ms-pageable", #{ nextLinkName: null })
  @get
  list(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** Maximum number of messages to return. */
    @query @pageSize @minValue(0) @maxValue(2147483647) top?: int32,

    /** Number of messages to skip, for paging. */
    @query @offset @minValue(0) @maxValue(2147483647) skip?: int32,
  ): MessageList | ErrorResponse;

  /**
   * Send a message to a thread. While the agent is still working on the thread, the service returns 422 with {"message": "..."}. A message sent while the agent waits for an answer to its question (state Waiting) answers it. The returned message has an empty ID.
   * @returns The message.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @post
  send(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    @body body: SendMessageRequest,
  ): {
    @statusCode statusCode: 201;
    @body body: Message;
  } | ErrorResponse;
}

// Checked against a running agent on 2026-12-09, with an on-demand hook, an always-on hook and the system hooks.
@route("/api/v1/threads/{threadId}/hooks")
interface ThreadHookRoutes {
  /**
   * List the hooks that apply to a thread: the agent's hooks and its required system hooks, each with whether it runs in the thread. The list is wrapped in hooks, not value. A missing thread returns 404.
   * @returns The thread's hooks.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  list(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,
  ): ThreadHooks | ErrorResponse;

  /**
   * Turn a hook on for one thread: an on-demand hook, or an always-on hook turned off before. Turning on a required hook changes nothing. The name ignores case. An unknown hook returns 404 with {"error": "..."}.
   * @returns What the service did.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{hookName}/activate")
  @post
  activate(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The hook's name. */
    @path hookName: string,
  ): ServiceMessage | ErrorResponse;

  /**
   * Turn a hook off for one thread: an always-on hook, or an on-demand hook turned on before. A required hook returns 400. The name ignores case. An unknown hook returns 404 with {"error": "..."}.
   * @returns What the service did.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{hookName}/deactivate")
  @post
  deactivate(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The hook's name. */
    @path hookName: string,
  ): ServiceMessage | ErrorResponse;
}

// Checked against a running agent on 2026-12-09, 2026-12-10 and 2026-12-11: the agent's Azure CLI writes under a
// permission rule that says ask, approved, rejected and approved for the thread, and the route's errors.
@route("/api/v1/approvals/{threadId}")
interface Approvals {
  /**
   * Decide a tool approval: {"status", "user", "scope", "approveScope"}. For a Pending approval, status Approved or Cancelled returned 200, Authorized returned 500, and Rejected and other words returned 400. The SRE Agent portal sends Authorized for an approval waiting for authorization, with the x-sreagent-obo-scope header; no such approval was seen live. scope must be the approval's oboTokenScope (400 otherwise). approveScope is none, or thread, which added the approval's promotionPattern to the thread's permissions; for an approval without one, thread returned 200 and saved nothing. The service stored user as both decisionUser.userId and decisionUser.displayName in the record. A decided approval returned 409, and an unknown one 404.
   * @returns The decision.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{approvalId}/decision")
  @post
  decide(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The approval's ID, a GUID. */
    @path @format("uuid") approvalId: string,

    /** The scope of the caller's permissions, which the SRE Agent portal sends for an approval waiting for authorization. Not seen live. */
    @header("x-sreagent-obo-scope") oboScope?: string,

    // Declared open-ended. {} returned 400 naming status, user and scope; approveScope is optional.
    /** The decision. */
    @body body: Record<unknown>,
  ): ToolApprovalDecision | ErrorResponse;
}

// docs/data-plane-commands.md records the runs against agents that showed these routes' bodies, the
// x-sreagent-obo-scope header, their status codes and their response shapes. That the agent's identity runs a command
// first, and the caller's permissions only once someone approves running it with them, matches
// https://learn.microsoft.com/azure/sre-agent/permissions. A command that the agent's identity couldn't run waits for
// that approval with status PendingAuthorization, whether it was approved first or, like a read-only command, ran
// without needing approval.
@route("/api/v1/{executionType}/{threadId}/{executionId}")
interface Executions {
  /**
   * Get an agent command's status.
   * @returns The command.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/status")
  @get
  getStatus(
    /** Which message field holds the command. */
    @path executionType: ExecutionType,

    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The command's ID, a GUID. */
    @path @format("uuid") executionId: string,
  ): Execution | ErrorResponse;

  /**
   * Approve (run) or reject (cancel) an agent command waiting for approval. Approving a Pending command runs it with the agent's own identity, in the background. If that identity can't run it, its status becomes PendingAuthorization; approving it again with the x-sreagent-obo-scope header runs it with the caller's permissions. In the live runs, that call returned when the command had finished, after about 40 seconds, and for a run longer than about 100 seconds a gateway answered 504 while the command ran on. For some scope lists, the command didn't run, and the call returned 200 with {"status": "PendingAuthorization", "reason": "additional-scope-required"}, after about 43 seconds in a live run, or 401, although the caller's sign-in was valid; a scope sent alone by hand got 400 with an Entra ID AADSTS error. docs/data-plane-commands.md gives the scopes. The answer's status can lag: after a run with the caller's permissions it said Running although the run had finished, so after a run, read /status for the result. A cancel's answer said Cancelled, as /status did after it. A missing command returns 404 with {"error": "..."}.
   * @returns The command's status, which can lag behind /status after a run.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/action")
  @post
  act(
    /** Which message field holds the command. */
    @path executionType: ExecutionType,

    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The command's ID, a GUID. */
    @path @format("uuid") executionId: string,

    /** For a command waiting for authorization: the scope of the caller's permissions to run it with. */
    @header("x-sreagent-obo-scope") oboScope?: string,

    @body body: ExecutionActionRequest,
  ): ExecutionActionResult | ErrorResponse;
}

@route("/api/v1/agentIdentity/oboScope")
interface AgentIdentity {
  /**
   * Get the scope, if any, that the agent's oboScope route gives for x-sreagent-obo-scope, for approving a command waiting for authorization. Its scope was null in every live check.
   * @returns The scope, null in every live check.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  getOboScope(): OboScope | ErrorResponse;
}

@route("/api/v2/extendedAgent/agents/{subagentName}")
interface Subagents {
  /**
   * Get a subagent. An unknown name returns 404.
   * @returns The subagent.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  get(
    /** The subagent's name. */
    @path subagentName: string,
  ): Subagent | ErrorResponse;
}

@route("/api/v1/agentmemory")
interface AgentMemory {
  /**
   * Search the documents in the agent's memory. The service returns its own number of results; k doesn't limit them, and q returns 400.
   * @returns The matching text, most relevant first.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/documents")
  @get
  search(
    /** What to search for. */
    @query @minLength(1) query: string,
  ): MemorySearchResults | ErrorResponse;

  /**
   * Get whether the agent's memory is turned on.
   * @returns The memory's settings.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/status")
  @get
  getStatus(): MemoryStatus | ErrorResponse;

  /**
   * Get the status of the indexer that adds documents to the agent's memory.
   * @returns The indexer's status and its last run.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/indexer-status")
  @get
  getIndexerStatus(): IndexerStatus | ErrorResponse;

  /**
   * List the files in the agent's memory, a page at a time.
   * @returns A page of files, with the token for the next page.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/files")
  @get
  listFiles(
    /** The number of files a page holds. */
    @query pageSize?: int32,

    /** The previous page's continuationToken, for the page after it. */
    @query continuationToken?: string,

    /** Only files whose names start with this, such as knowledge_ for the files of knowledge sources. */
    @query prefix?: string,
  ): MemoryFiles | ErrorResponse;

  /**
   * Index the documents in the agent's memory again. Any body is ignored.
   * @returns What the service did.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/rebuildIndex")
  @post
  rebuildIndex(): ServiceMessage | ErrorResponse;

  /**
   * Delete a file from the agent's memory, such as one uploaded with POST /api/v1/agentmemory/upload. A file that isn't there returns 404 with {"error": "..."}.
   * @returns What the service did.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/document/{fileName}")
  @delete
  deleteFile(
    /** The file's name, as the list of files gives it. */
    @path fileName: string,
  ): ServiceMessage | ErrorResponse;
}

@route("/api/v1/scheduledtasks")
interface ScheduledTasks {
  /**
   * List the agent's scheduled tasks, with their IDs. The list isn't wrapped in an object.
   * @returns The scheduled tasks.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  list(): ScheduledTask[] | ErrorResponse;

  /**
   * Run a scheduled task now, even if it's paused. A missing task returns 404.
   * @returns The run, which has started.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{taskId}/execute")
  @post
  execute(
    /** The task's ID, a GUID. */
    @path @format("uuid") taskId: string,
  ): TaskExecutionStarted | ErrorResponse;

  /**
   * List a scheduled task's runs. The list isn't wrapped in an object, and an unknown task ID returns an empty list.
   * @returns The runs.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{taskId}/executions")
  @get
  listExecutions(
    /** The task's ID, a GUID. */
    @path @format("uuid") taskId: string,
  ): TaskExecution[] | ErrorResponse;
}

@route("/api/v2/extendedAgent/connectors/{connectorName}")
interface Connectors {
  /**
   * Get a connector's definition. An unknown name returns 404.
   * @returns The connector.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  get(
    /** The connector's name. */
    @path connectorName: string,
  ): ConnectorDefinition | ErrorResponse;

  /**
   * Test whether the agent can connect with a connector's definition. Where the definition has no value, the service uses the connector's saved one. Some connector types can't be tested, and get 400.
   * @returns The test's result.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/testconnection")
  @post
  testConnection(
    /** The connector's name. */
    @path connectorName: string,

    // An open-ended object rather than ConnectorDefinition, since aaz-dev would make each of its fields an option.
    /** The definition to test, as getting the connector returns it. */
    @body body: Record<unknown>,
  ): ConnectionTestResult | ErrorResponse;

  /**
   * Get the agent's connection to a connector. Knowledge sources and unknown names return 404.
   * @returns The connection's status.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/status")
  @get
  getStatus(
    /** The connector's name. */
    @path connectorName: string,
  ): ConnectorStatus | ErrorResponse;
}

// Checked against a running agent on 2026-12-09. The agent's replies link a file as /api/files/<path>, which returns
// 400 as written; the path after /api/files/ works after the thread's ID, with its slashes unescaped (an escaped one
// returns 400), and so does the file's name alone.
@route("/api/files/{threadId}/{+filePath}")
interface ThreadFiles {
  /**
   * Download a file the agent made in a thread, such as a chart or a draft. A missing file or thread returns 404.
   * @returns The file's content.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  get(
    /** The thread's ID, a GUID. */
    @path @format("uuid") threadId: string,

    /** The file's name, or its path in the thread, such as tmp/ThreadFiles/<thread-id>/<file>. */
    @path filePath: string,
  ): {
    // The service sent a file's bytes with its own content type, such as image/png. aaz-dev refuses a bytes body
    // (Swagger type file), so the response is declared as a string.
    @header contentType: "application/octet-stream";
    @body body: string;
  } | ErrorResponse;
}

// Checked against a running agent with Azure Monitor as its incident platform on 2026-12-09 and 2026-12-11.
@route("/api/v2/incidentManagement")
interface IncidentManagement {
  /**
   * List the incidents on the agent's incident platform that a filter or keywords match. {"Filter": {...}} takes a response plan's match criteria, such as priorities, titleContains and titleNotContains, and an empty filter matched every incident. With a Filter, even an empty one, Keywords was ignored; without one, {"Keywords": [...]} matched only the first keyword, against the title, ignoring case. Neither Keywords nor Filter returns 400 "Invalid query request", and a null Filter 400 "Invalid incident filter document"; an unknown filter field, such as azMonitorFilterSettings, returns 400 "Unknown incident filter properties: <fields>"; Keywords as a string returns 500. Other fields: DurationInDays, Statuses, PageNumber and PageSize. PageSize 5000 worked, PageSize 0 or a PageNumber below 1 got the default, and totalCount counted the incidents up to the end of the page asked for. Without an incident platform, a query with either returns 500 "Failed to query incidents". With Azure Monitor as the platform, alertId and targetResourceType were ignored, targetResource matched no incident, and Statuses ["closed"] returned the incidents whose status read acknowledged.
   * @returns A page of incidents, newest first in every live check, from one page to the next too.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/incidents/query")
  @post
  queryIncidents(
    // Declared open-ended: Filter holds a response plan's match criteria.
    /** The query. */
    @body body: Record<unknown>,
  ): IncidentQueryResult | ErrorResponse;

  /**
   * Get a response plan's filter. An unknown name returns 404.
   * @returns The filter.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/incidentFilters/{filterName}")
  @get
  getIncidentFilter(
    /** The response plan's name. */
    @path filterName: string,
  ): IncidentFilter | ErrorResponse;
}

// Checked against a running agent on 2026-12-09, with a report the agent saved from a thread. The route takes the
// agent's resource name, ignoring case. Another agent's name listed no reports.
@route("/api/v1/agents/{agentId}/reports")
interface LiveReports {
  /**
   * List the agent's live reports. The list isn't wrapped in an object.
   * @returns The reports.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @get
  list(
    /** The agent's name. */
    @path agentId: string,
  ): LiveReport[] | ErrorResponse;

  /**
   * Get a live report, with its current version's HTML. An unknown report returns 404.
   * @returns The report.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{reportId}")
  @get
  get(
    /** The agent's name. */
    @path agentId: string,

    /** The report's ID, such as livereport-<GUID>. */
    @path reportId: string,
  ): LiveReportWithHtml | ErrorResponse;

  /**
   * List a live report's versions, without their HTML. The list isn't wrapped in an object.
   * @returns The versions.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{reportId}/versions")
  @get
  listVersions(
    /** The agent's name. */
    @path agentId: string,

    /** The report's ID, such as livereport-<GUID>. */
    @path reportId: string,
  ): LiveReportVersion[] | ErrorResponse;

  /**
   * Get a version of a live report, with its HTML. A version the report doesn't have returns 404.
   * @returns The version.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @route("/{reportId}/versions/{versionNumber}")
  @get
  getVersion(
    /** The agent's name. */
    @path agentId: string,

    /** The report's ID, such as livereport-<GUID>. */
    @path reportId: string,

    /** The version's number, from 1. */
    @path @minValue(1) versionNumber: int32,
  ): LiveReportVersionWithHtml | ErrorResponse;
}