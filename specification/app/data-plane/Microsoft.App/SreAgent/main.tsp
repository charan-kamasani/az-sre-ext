import "@typespec/http";
import "@typespec/openapi";

using Http;
using OpenAPI;

// PROVISIONAL: the service publishes no contract for this API yet. Routes and bodies come from the public API
// reference (https://sre.azure.com/docs/reference/api-reference) and the Azure MCP Server (microsoft/mcp,
// tools/Azure.Mcp.Tools.SreAgent). Paging, ordering, fields, status codes and error bodies were checked against a
// running agent on 2026-11-30.
// aaz-dev accepts only the {"error": {"code", "message"}} error shape, so every operation declares that one.
// The @info version is a local snapshot label, not a wire api-version. It names the Swagger's version folder, and
// DATA_PLANE_VERSION in scripts/generate_sre_extension.py must match it.

/**
 * The SRE Agent's own API. Lists have no nextLink or total. Invalid OData (an unknown or unsupported filter field,
 * a syntax error, or a negative or non-numeric top or skip) returns 500 with the agent web app's HTML page instead
 * of a 400. Error bodies come in five shapes: RFC 9457 problem details, {"error": "..."}, {"error": {"code",
 * "message"}}, {"message": "..."} and a bare JSON string. Threads, messages, attention items and subagents are
 * open-ended objects, so fields the service adds are kept.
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

/** A message in a thread. Besides text, a message has one field per kind of content, such as approval, azCliExecution, kubectlExecution, psqlExecution, mcpToolExecution, hookExecution and userQuestion (a question the agent asked, with its options and status). */
model Message {
  @format("uuid") id?: string;
  timeStamp?: utcDateTime;

  /** role (User or SREAgent), userId and displayName. */
  author?: Record<unknown>;

  text?: string;
  isComplete?: boolean;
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

@route("/api/v1/threads")
interface Threads {
  /**
   * List threads, most recently active first.
   * @returns The threads.
   * @errors An error. See the service description for the shapes the service really returns.
   */
  @list
  @extension("x-ms-pageable", #{ nextLinkName: null })
  @get
  list(
    /** Sort order. Without it the service returns the oldest threads first. */
    @query orderby: "modifiedTimestamp desc",

    /** Maximum number of threads to return. */
    @query @pageSize @minValue(0) @maxValue(2147483647) top?: int32 = 25,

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

    /** Sort order, oldest first. */
    @query orderby: "timeStamp",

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
