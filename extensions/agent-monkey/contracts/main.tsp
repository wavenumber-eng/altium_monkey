import "@typespec/http";
import "@typespec/json-schema";
import "@typespec/openapi";

using Http;
using TypeSpec.JsonSchema;

/**
 * Agent Monkey loopback API. Every operation is also an MCP tool unless it is
 * marked as transport-only.
 *
 * Every tool declares its effect with `x-agent-monkey-effect`, which becomes its
 * MCP annotations:
 * - read: reads the session and changes nothing;
 * - session: changes what Altium shows or has open, never a design document;
 * - edit: changes one design document in memory and leaves it unsaved. One
 *   Undo in Altium reverts the whole call. A repeat is refused, because what
 *   it changed is no longer there as it was;
 * - add: adds objects to one design document in memory and leaves it unsaved.
 *   One Undo in Altium reverts the whole call. A repeat adds them again;
 * - create: adds a new document to a project in memory and leaves both
 *   unsaved. Undo does not remove a document; the tool says how to.
 *
 * Operations other than health need `Authorization: Bearer <token>`, where the
 * token is the content of the per-user token file that install.ps1 creates.
 */
@service(#{ title: "Agent Monkey" })
namespace AgentMonkey;

// ---------------------------------------------------------------------------
// Transport
// ---------------------------------------------------------------------------

/** Identifies the Agent Monkey server running inside one Altium session. */
@jsonSchema
@id("urn:agent-monkey:schema:server_info:a0")
model ServerInfo {
  type: "agent_monkey.server_info";
  version: "a0";
  application: "agent-monkey";

  /** Agent Monkey extension version, for example 2026.11.13.0. */
  extension_version: string;

  /** Altium product version reported by the host, or empty when unknown. */
  host_version: string;

  /** Loopback base URL of this server, for example http://127.0.0.1:8770. */
  base_url: string;

  port: uint16;

  /** Process id of the Altium session that serves this endpoint. */
  process_id: uint32;

  started_at_utc: utcDateTime;
}

/** A request the server refused or could not complete. */
@error
@jsonSchema
@id("urn:agent-monkey:schema:error:a0")
model ErrorResult {
  type: "agent_monkey.error";
  version: "a0";

  /**
   * Stable machine-readable code, for example unauthorized, invalid_input,
   * project_not_open, document_not_found, altium_busy or altium_timeout.
   */
  code: string;

  message: string;
}

/**
 * Unauthenticated liveness check. Transport-only: it is not offered as an MCP
 * tool.
 */
@route("/health")
@get
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op health(): ServerInfo | ErrorResult;

/** Takes no arguments. */
@jsonSchema
@id("urn:agent-monkey:schema:no_input:a0")
model NoInput {}

/** A host-test request was accepted; its effect follows this response. */
@jsonSchema
@id("urn:agent-monkey:schema:host_test_ack:a0")
model HostTestAck {
  type: "agent_monkey.host_test_ack";
  version: "a0";
}

/**
 * Asks Altium to quit. Only an Altium started by the Agent Monkey host-test
 * runner accepts it; any other session refuses with not_host_test.
 * Transport-only: it is not offered as an MCP tool.
 */
@route("/api/v1/ops/host_test_quit")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_quit(@body input: NoInput): HostTestAck | ErrorResult;

/** How long the host-test modal dialog stays open. */
@jsonSchema
@id("urn:agent-monkey:schema:host_test_modal_input:a0")
model HostTestModalInput {
  @minValue(1)
  @maxValue(30)
  seconds: int32;
}

/**
 * Opens a modal dialog in Altium that closes itself after the given time, so
 * a host test can prove that queued work is refused with altium_busy while a
 * dialog is open. Host-test sessions only. Transport-only.
 */
@route("/api/v1/ops/host_test_modal")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_modal(@body input: HostTestModalInput): HostTestAck | ErrorResult;

/**
 * Compile strategies the host-test compile probe can try:
 * - dm_compile: IProject.DM_Compile.
 * - compile_ex_all: IProject.DM_CompileEx(all).
 * - main_compile_smart, main_compile_all: IProject.DM_MainCompile.
 * - project_or_document: IProject.DM_CompileProjectOrDocument.
 * - load_all_dm_compile: DM_LoadAllLogicalDocuments, then DM_Compile.
 * - load_scrap_project_or_document: load, compile and scrap-compile each
 *   schematic, then DM_CompileProjectOrDocument.
 * - crossrefs_project_or_document and load_scrap_crossrefs: the same, after
 *   DM_AddMissingAutoCrossRefs, to show whether that changes documents.
 * - scrap_true_dm_compile: DM_ScrapCompile(true) on each schematic, then
 *   DM_Compile.
 * - workspace_compile: Altium's own compile command, WorkspaceManager:Compile
 *   on the focused project.
 */
union CompileStrategy {
  "dm_compile",
  "compile_ex_all",
  "main_compile_smart",
  "main_compile_all",
  "project_or_document",
  "load_all_dm_compile",
  "load_scrap_project_or_document",
  "crossrefs_project_or_document",
  "load_scrap_crossrefs",
  "scrap_true_dm_compile",
  "workspace_compile",
}

/** One compile strategy to try on an open project. */
@jsonSchema
@id("urn:agent-monkey:schema:compile_probe_input:a0")
model CompileProbeInput {
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  strategy: CompileStrategy;
}

/** A project document before and after the probed compile. */
model ProbeDocument {
  path: string;
  kind: string;
  loaded_before: boolean;
  loaded_after: boolean;
  modified_before: boolean;
  modified_after: boolean;

  /** All-level object count of a loaded schematic; -1 when it was not loaded. */
  object_count_before: int32;

  object_count_after: int32;
}

/** What one compile strategy produced and changed. */
@jsonSchema
@id("urn:agent-monkey:schema:compile_probe_result:a0")
model CompileProbeResult {
  type: "agent_monkey.compile_probe";
  version: "a0";
  strategy: CompileStrategy;
  compiled: boolean;
  seconds: float64;
  hierarchy_mode: string;
  logical_document_count: int32;
  physical_document_count: int32;
  flattened_available: boolean;
  flattened_component_count: int32;
  flattened_net_count: int32;
  flattened_sheet_symbol_count: int32;

  /** Child sheets linked from the flattened sheet symbols. */
  child_sheet_link_count: int32;

  violation_count: int32;

  /** Names of the flattened nets, sorted. */
  net_names: string[];

  project_modified_before: boolean;
  project_modified_after: boolean;
  documents: ProbeDocument[];
  warnings: string[];
}

/** A net label to rename in memory. */
@jsonSchema
@id("urn:agent-monkey:schema:rename_net_label_input:a0")
model RenameNetLabelInput {
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  @minLength(1)
  @maxLength(64)
  unique_id: string;

  @minLength(1)
  @maxLength(255)
  text: string;
}

/**
 * Renames one net label in memory and leaves its sheet modified and unsaved,
 * so a host test can check that a review sees unsaved edits. Host-test
 * sessions only, on disposable copies. Transport-only.
 */
@route("/api/v1/ops/host_test_rename_net_label")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_rename_net_label(@body input: RenameNetLabelInput): HostTestAck | ErrorResult;

/**
 * Runs one compile strategy on an open project and reports what it produced
 * and which documents it changed. Host-test sessions only. Transport-only.
 */
@route("/api/v1/ops/host_test_compile_probe")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_compile_probe(@body input: CompileProbeInput): CompileProbeResult | ErrorResult;

/**
 * What host_test_document_action does:
 * - undo: shows a schematic and runs Altium's Undo command (Sch:Undo), as
 *   Ctrl+Z does;
 * - save: saves a schematic or a project to its file.
 */
union DocumentAction {
  "undo",
  "save",
}

/** A schematic or a project, and what to do to it. */
@jsonSchema
@id("urn:agent-monkey:schema:document_action_input:a0")
model DocumentActionInput {
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  action: DocumentAction;
}

/**
 * Undoes the last edit of a schematic, or saves a schematic or a project, as a
 * user would. Host-test sessions only, on disposable copies. Transport-only.
 */
@route("/api/v1/ops/host_test_document_action")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_document_action(@body input: DocumentActionInput): HostTestAck | ErrorResult;

/**
 * What host_test_pcb_probe does on an open board:
 * - layers: lists the board's layers, mechanical ones included;
 * - draw: adds one each of a track, an arc, a stroke text, a TrueType text, a
 *   fill and a region to a layer, all carrying the tag;
 * - find: reports the objects that carry the tag;
 * - remove: removes the objects that carry the tag;
 * - undo: shows the board and runs Altium's PCB Undo (PCB:Undo), as Ctrl+Z does;
 * - save: saves the board to its file;
 * - net_copper: adds a track and a via on a copper layer and a net, as routing
 *   would, all carrying the tag;
 * - enable_layer: enables a mechanical layer;
 * - all: reports every object on the board, each component followed by its
 *   own objects;
 * - move: moves the objects that carry the tag 1 mil to the right, as an edit.
 *
 * draw, undo and enable_layer given a mechanical layer also report that layer
 * afterwards.
 */
union PcbProbeAction {
  "layers",
  "draw",
  "find",
  "remove",
  "undo",
  "save",
  "net_copper",
  "enable_layer",
  "all",
  "move",
}

/**
 * How a probe groups its change for Altium's Undo:
 * - process: the PCB server's PreProcess and PostProcess, which act on the
 *   document of the current view;
 * - messages: the board's ProcessStart, ProcessEnd and YieldToRobots messages
 *   through DispatchMessage;
 * - none: no grouping, to show what Undo records without it.
 */
union PcbProbeGrouping {
  "process",
  "messages",
  "none",
}

/** One probe step on an open board. */
@jsonSchema
@id("urn:agent-monkey:schema:pcb_probe_input:a0")
model PcbProbeInput {
  /** The .PcbDoc, which must belong to an open project. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  action: PcbProbeAction;

  /** draw, net_copper and enable_layer: the V7 layer, as MechanicalN (1 to 1024) or a name Altium's layer utilities accept, for example Top Layer. */
  @maxLength(64)
  layer?: string = "";

  /** The union index that tags what draw and net_copper add, and that find and remove look for. */
  @minValue(0)
  tag?: int32 = 0;

  grouping?: PcbProbeGrouping = "process";

  /** Show the board in its editor first. False leaves another document current, to show what grouping needs. */
  focus?: boolean = true;

  /** net_copper: the net for the track and the via. */
  @maxLength(255)
  net?: string = "";

  /**
   * A named user union as the tag instead of tag: draw and net_copper make it,
   * at an index Altium allocates, and put what they add in it; find, remove
   * and undo look for its members, and remove also removes the union.
   */
  @maxLength(255)
  union_name?: string = "";
}

/** A board object the probe added or found. Coordinates are Altium's internal units. */
model PcbProbeObject {
  kind: string;
  unique_id: string;

  /** Altium's handle for the object, IPCB_Primitive.GetState_Handle. */
  handle: string;

  /** The object's GUID, IPCB_Primitive2.GetGUID, as Altium's own comparison formats it. */
  guid: string;

  union_index: int32;
  layer: string;
  net: string;
  x1: int32;
  y1: int32;
  x2: int32;
  y2: int32;
}

/** A layer of the board. */
model PcbProbeLayer {
  name: string;
  v7_id: int32;
  mechanical: boolean;

  /** Mechanical layers only: whether the layer is enabled on the board. */
  enabled: boolean;

  displayed: boolean;

  /** Mechanical layers only: Altium's layer kind, for example Assembly Top. */
  kind: string;
}

/** What one probe step did. */
@jsonSchema
@id("urn:agent-monkey:schema:pcb_probe_result:a0")
model PcbProbeResult {
  type: "agent_monkey.pcb_probe";
  version: "a0";
  action: PcbProbeAction;
  board_path: string;

  /** The path of the document of the current view, before and after the step. */
  current_before: string;
  current_after: string;

  modified_before: boolean;
  modified_after: boolean;

  /** All objects on the board, before and after the step. */
  object_count_before: int32;
  object_count_after: int32;

  objects: PcbProbeObject[];
  layers: PcbProbeLayer[];

  /** With union_name: the union's index after the step, 0 when the board has no union of that name. */
  union_index: int32;

  /** What the step observed, one finding per line. */
  notes: string[];
}

/**
 * Probes drawing on a live board: layers, adding tagged primitives, finding and
 * removing them, Undo and saving, so the PCB edit tools rest on measured
 * behaviour. Host-test sessions only, on disposable copies. Transport-only.
 */
@route("/api/v1/ops/host_test_pcb_probe")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_pcb_probe(@body input: PcbProbeInput): PcbProbeResult | ErrorResult;

/** Where to write a picture of the panel, if anywhere. */
@jsonSchema
@id("urn:agent-monkey:schema:panel_state_input:a0")
model PanelStateInput {
  /** Absolute path of a PNG file to write with the panel as it is drawn now. */
  @minLength(1)
  @maxLength(1024)
  image_path?: string;
}

/** One line of a panel tab: a label and the value shown beside it. */
model PanelField {
  @maxLength(200)
  label: string;

  @maxLength(4096)
  value: string;
}

/** What the Agent Monkey panel shows. */
@jsonSchema
@id("urn:agent-monkey:schema:panel_state:a0")
model PanelState {
  type: "agent_monkey.panel_state";
  version: "a0";

  /** Whether the panel is open in Altium's current window. */
  visible: boolean;

  /** The tab captions, in order. */
  @maxItems(10)
  tabs: string[];

  /** The lines of the Status tab, in order. */
  @maxItems(50)
  status: PanelField[];

  /** The lines of the Config tab, in order. */
  @maxItems(50)
  config: PanelField[];

  /** Whether the picture was written to image_path. */
  image_written: boolean;
}

/**
 * Opens the Agent Monkey panel and reports what it shows, and can write a
 * picture of it. Host-test sessions only. Transport-only.
 */
@route("/api/v1/ops/host_test_panel_state")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-transport-only", true)
op host_test_panel_state(@body input: PanelStateInput): PanelState | ErrorResult;

// ---------------------------------------------------------------------------
// Shared shapes
// ---------------------------------------------------------------------------

/** Results read from Altium's memory, including unsaved edits. */
alias LiveSource = "live";

/** How to handle open documents or projects with unsaved edits. */
union UnsavedChangesPolicy {
  "refuse",
  "save",
  "discard",
}

/** Save state of a document in Altium. */
union DocumentState {
  "saved",
  "modified",
  "unknown",
}

/** A project open in this Altium session. */
@jsonSchema
@id("urn:agent-monkey:schema:project_summary:a0")
model ProjectSummary {
  /** Full path of the project file. */
  path: string;

  name: string;

  /** True for the project Altium currently has focused. */
  is_focused: boolean;

  /** Number of source documents in the project. */
  @minValue(0)
  document_count: int32;

  /** True when this project is managed in an Altium 365 / Enterprise Workspace. */
  is_managed?: boolean;

  /** Altium 365 managed project GUID, or empty when local/unmanaged. */
  managed_project_guid?: string;

  /** Connected vault GUID associated with this project, or empty. */
  vault_guid?: string;

  /** Connected vault HRID associated with this project, or empty. */
  vault_hrid?: string;

  /** True when version control is active for this project. */
  vcs_active?: boolean;

  /** True when the project file itself has unsaved edits. */
  is_modified?: boolean;

  /** True when Altium reports the project needs compilation. */
  needs_compile?: boolean;

  /** Number of project documents currently open in editor tabs. */
  @minValue(0)
  open_document_count?: int32;

  /** Number of open project documents with unsaved edits. */
  @minValue(0)
  modified_document_count?: int32;
}

/** A source document of a project. */
model ProjectDocument {
  path: string;
  name: string;

  /** Altium document kind, for example SCH or PCB. */
  kind: string;

  /** True when the document is open in Altium. */
  is_open: boolean;

  /**
   * saved: memory matches the file, or the document is not open; modified: it
   * has unsaved edits; unknown: Altium did not report its state.
   */
  state: DocumentState;
}

// ---------------------------------------------------------------------------
// Read tools
// ---------------------------------------------------------------------------

/** Currently rendered Altium Designer UI theme polarity. */
union UiTheme {
  "dark",
  "light",
}

/** Availability and version metadata for one optional external companion CLI. */
model CompanionToolStatus {
  available: boolean;

  /** Resolved executable path on disk when available. */
  path?: string;

  /** First line of `--version` output when available. */
  version?: string;
}

/** Optional external companion CLI tools detected off Altium's UI thread. */
model CompanionTools {
  /** Optional `x3` offline PCB DRC and timing CLI. */
  x3?: CompanionToolStatus;
}

/** The Altium session Agent Monkey runs in. */
@jsonSchema
@id("urn:agent-monkey:schema:session:a0")
model Session {
  type: "agent_monkey.session";
  version: "a0";
  source: LiveSource;
  extension_version: string;
  host_version: string;
  process_id: uint32;

  /** Full path of the focused project, or empty when none. */
  focused_project_path: string;

  /** Full path of the document in the active editor tab, or empty when none. */
  current_document_path: string;

  /** Kind of the current document, for example SCH or PCB, or empty. */
  current_document_kind: string;

  @minValue(0)
  open_project_count: int32;

  /** True when Altium reports an active editor license (non-modal check). */
  is_licensed?: boolean;

  /** True when Altium is running in read-only Viewer mode or lacks an editor license. */
  is_viewer_mode?: boolean;

  /** Active license name(s) reported by Altium's license manager, or empty if unlicensed. */
  license_names?: string;

  /** True when signed in to Altium 365 / Altium Live cloud account (non-modal check). */
  a365_signed_in?: boolean;

  /** True when connected to an Altium 365 / Enterprise Workspace server (non-modal check). */
  workspace_connected?: boolean;

  /** Connected Altium 365 / Enterprise Workspace display name or host, or empty if disconnected. */
  workspace_name?: string;

  /** Signed-in Altium 365 user full name or username, or empty if signed out. */
  a365_user?: string;

  /** Connected Altium 365 workspace/vault GUID, or empty if disconnected. */
  workspace_guid?: string;

  /** Connected Altium 365 workspace service URL, or empty if disconnected. */
  workspace_url?: string;

  /** Signed-in Altium 365 user GUID, or empty if signed out. */
  a365_user_guid?: string;

  /** Number of accessible Altium 365 workspaces cached by Altium's AFS manager, if loaded. */
  @minValue(0)
  available_workspaces_count?: int32;

  /** Unique identifier for this running Altium Designer instance (useful when multiple AD copies run on different ports). */
  instance_id?: string;

  /** Local loopback HTTP/MCP port served by this Altium Designer instance. */
  port?: int32;

  /** Currently rendered Altium Designer UI theme ("dark" or "light"). */
  ui_theme?: UiTheme;

  /** Exact HRID of the currently rendered Altium UI theme, for example "Altium Dark Gray" or "Altium Light Gray". */
  ui_theme_name?: string;

  /** Selected UI theme HRID when a theme change is pending an Altium restart; omitted otherwise. */
  ui_theme_pending_name?: string;

  /** True when Altium's main window is on the active Windows virtual desktop, false when on an inactive virtual desktop; omitted when unavailable. */
  on_current_virtual_desktop?: boolean;

  /** Cached off-UI discovery snapshot of optional companion CLI tools (such as `x3`). */
  companion_tools?: CompanionTools;

  /** Full path of the open Altium workspace (.DsnWrk), or empty when none. */
  workspace_path?: string;

  /** Number of open standalone Free Documents not owned by any open project. */
  @minValue(0)
  free_document_count?: int32;

  /** Full paths of open standalone Free Documents. */
  free_document_paths?: string[];
}

/**
 * Describes the live Altium session: versions, the focused project and the
 * document in the active editor tab.
 */
@route("/api/v1/ops/get_session")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_session(@body input: NoInput): Session | ErrorResult;

/** Projects open in this Altium session. */
@jsonSchema
@id("urn:agent-monkey:schema:project_list:a0")
model ProjectList {
  type: "agent_monkey.project_list";
  version: "a0";
  source: LiveSource;

  /** Sorted by path. */
  projects: ProjectSummary[];
}

/** Lists the projects open in Altium, marking the focused one. */
@route("/api/v1/ops/list_projects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op list_projects(@body input: NoInput): ProjectList | ErrorResult;

/** Names a project file. */
@jsonSchema
@id("urn:agent-monkey:schema:project_path_input:a0")
model ProjectPathInput {
  /** Full path of the project file, for example C:\work\board\board.PrjPcb. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;
}

/** Names an open project to focus. */
@jsonSchema
@id("urn:agent-monkey:schema:focus_project_input:a0")
model FocusProjectInput {
  /** Full path of the project file, for example C:\work\board\board.PrjPcb. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** True (default) to show a safe document tab when available; false to only switch workspace focus. */
  open_document?: boolean = true;
}

/** A project after open_project or focus_project. */
@jsonSchema
@id("urn:agent-monkey:schema:project_result:a0")
model ProjectResult {
  type: "agent_monkey.project_result";
  version: "a0";
  project: ProjectSummary;

  /** open_project: true when the project was already open. focus_project: always true. */
  was_open: boolean;

  /** focus_project: path of the document shown, or empty when focused without opening a document. */
  focused_document_path?: string;

  /** Optional advisory warnings (for example Multi-Board .MbaDoc 3D pre-flight stall-risk notices). */
  warnings?: string[];
}

/**
 * Opens a project file in Altium, or returns it if it is already open. Opening
 * adds the project to Altium's Projects panel and changes no design document,
 * though Altium writes its <project>.PrjPcbStructure file and can mark some
 * projects modified as it opens them. For Multi-Board projects (.PrjMbd), runs
 * an off-UI ZIP central-directory pre-flight on referenced .MbaDoc assemblies
 * and returns advisory warnings[] when heavy or uncached 3D STEP payloads are
 * detected; prefer headless `x3 compile <project.PrjMbd>` and
 * `x3 inspect system-nets|mba` before opening heavy Multi-Board projects when
 * get_session.companion_tools.x3.available is true.
 */
@route("/api/v1/ops/open_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op open_project(@body input: ProjectPathInput): ProjectResult | ErrorResult;

/**
 * Makes an open project Altium's focused project. When open_document is true
 * (default), shows a safe logical document (.MbsDoc, .SchDoc, .PcbDoc, etc.);
 * when open_document is false, or the project has no safe openable document
 * (empty project, or only .IntLib / closed .MbaDoc), falls back cleanly to
 * setting the workspace's current project without opening a document tab.
 */
@route("/api/v1/ops/focus_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op focus_project(@body input: FocusProjectInput): ProjectResult | ErrorResult;

/** The source documents of one open project. */
@jsonSchema
@id("urn:agent-monkey:schema:project_documents:a0")
model ProjectDocuments {
  type: "agent_monkey.project_documents";
  version: "a0";
  source: LiveSource;
  project_path: string;

  /** True when the project file itself has unsaved edits. */
  project_modified?: boolean;

  /** In project order. */
  documents: ProjectDocument[];
}

/**
 * Lists the source documents of an open project with their kind and whether
 * they have unsaved edits.
 */
@route("/api/v1/ops/list_project_documents")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op list_project_documents(@body input: ProjectPathInput): ProjectDocuments | ErrorResult;

/** Names an open sheet, board, or library document, or the current one. */
@jsonSchema
@id("urn:agent-monkey:schema:selection_input:a0")
model SelectionInput {
  /** Full path of an open sheet (.SchDoc), board (.PcbDoc), symbol library (.SchLib), or footprint library (.PcbLib); omit for the document in the active editor tab. */
  @maxLength(1024)
  document_path?: string;

  units?: LengthUnit = "mil";
}

/** The objects selected in one sheet, board, or library document. */
@jsonSchema
@id("urn:agent-monkey:schema:selection:a0")
model Selection {
  type: "agent_monkey.selection";
  version: "a0";
  source: LiveSource;
  document: DocumentFrame;

  /** At most 500 objects, in selection order, as query_objects describes them. */
  objects: DesignObject[];

  /** True when more than 500 objects are selected. */
  truncated: boolean;

  /** Selected objects of kinds query_objects does not list, and fields that could not be read. */
  warnings: string[];
}

/**
 * Returns the objects the user has selected in a sheet, board, or library
 * (.SchDoc, .PcbDoc, .SchLib, .PcbLib), as query_objects describes them, with
 * their ids.
 */
@route("/api/v1/ops/get_selection")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_selection(@body input: SelectionInput): Selection | ErrorResult;

/** Objects to show in one sheet, board, or library document. */
@jsonSchema
@id("urn:agent-monkey:schema:show_objects_input:a0")
model ShowObjectsInput {
  /** Full path of an open sheet (.SchDoc), board (.PcbDoc), symbol library (.SchLib), or footprint library (.PcbLib). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Ids from query_objects or get_selection. */
  @minItems(1)
  @maxItems(500)
  ids: string[];
}

/** The result of show_objects. */
@jsonSchema
@id("urn:agent-monkey:schema:show_result:a0")
model ShowResult {
  type: "agent_monkey.show_result";
  version: "a0";
  document_path: string;

  /** Ids that were found, shown and selected. */
  shown: string[];

  /** Ids with no object in the document. */
  not_found: string[];
}

/**
 * Shows a sheet, board, or library (.SchDoc, .PcbDoc, .SchLib, .PcbLib) in its
 * editor and zooms to and selects the given objects, so the user can see what
 * an agent is talking about. It replaces the user's selection and opens the
 * document if needed; it does not change the design.
 */
@route("/api/v1/ops/show_objects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op show_objects(@body input: ShowObjectsInput): ShowResult | ErrorResult;

/** A new document to add to a project. */
@jsonSchema
@id("urn:agent-monkey:schema:create_document_input:a0")
model CreateDocumentInput {
  /** Full path of an open project file (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** The new file's name in the project's folder, for example Review notes.SchDoc, Project.SchLib, Project.PcbLib, or Board.PcbDoc. */
  @minLength(8)
  @maxLength(200)
  file_name: string;

  /** What to create: sheet (.SchDoc), schlib (.SchLib), pcblib (.PcbLib), board (.PcbDoc), mbs (.MbsDoc), or mba (.MbaDoc). */
  kind?: "sheet" | "schlib" | "pcblib" | "board" | "mbs" | "mba" = "sheet";

  /** True to check everything and return the receipt without creating anything. */
  dry_run?: boolean = false;
}

/** The receipt of create_document and add_document. */
@jsonSchema
@id("urn:agent-monkey:schema:document_receipt:a0")
model DocumentReceipt {
  type: "agent_monkey.document_receipt";
  version: "a0";
  source: LiveSource;
  project_path: string;

  /** The document's full path; give it to query_objects or create_objects. */
  document_path: string;

  kind: "sheet" | "schlib" | "pcblib" | "board" | "mbs" | "mba";

  /** True when nothing changed because the call was a dry run. */
  dry_run: boolean;

  /** True when the project has unsaved edits after the call. */
  project_modified: boolean;

  /** What the new document changes elsewhere, such as the project's compile. */
  warnings: string[];
}

/**
 * Creates a new, empty design document (.SchDoc, .PcbDoc, .SchLib, .PcbLib,
 * .MbsDoc, or .MbaDoc) in an open project's folder and adds it to the project.
 * Draw or author on it with create_objects. The new document and project are
 * left modified and unsaved; Undo does not remove a document (remove it from
 * the project and do not save).
 */
@route("/api/v1/ops/create_document")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "create")
op create_document(@body input: CreateDocumentInput): DocumentReceipt | ErrorResult;

/** An existing document file on disk to attach to an open project. */
@jsonSchema
@id("urn:agent-monkey:schema:add_document_input:a0")
model AddDocumentInput {
  /** Full path of an open project file (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Full path of an existing .SchDoc, .PcbDoc, .SchLib, or .PcbLib file on disk to attach. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** True to check everything and return the receipt without modifying the project. */
  dry_run?: boolean = false;
}

/**
 * Attaches an existing document (.SchDoc, .PcbDoc, .SchLib, or .PcbLib) on
 * disk to an open project without saving the project file. Refuses missing
 * files or conflicting dirty open editors.
 */
@route("/api/v1/ops/add_document")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "create")
op add_document(@body input: AddDocumentInput): DocumentReceipt | ErrorResult;

// ---------------------------------------------------------------------------
// Objects
//
// One model for everything on a schematic sheet or a board: each object has an
// id that every object tool takes, a kind, the id of the object it belongs to,
// and its own fields. Lengths are in the call's units, mils by default, and
// exact on Altium's grid of 0.0001 mil. Board positions are from the board's
// user origin, as Altium shows them; sheet positions from the sheet's
// bottom-left corner. Angles are degrees, counter-clockwise.
// ---------------------------------------------------------------------------

/** mil (the default, as Altium), mm or nm. */
@jsonSchema
@id("urn:agent-monkey:schema:length_unit:a0")
union LengthUnit {
  "mil",
  "mm",
  "nm",
}

/** A point, in the call's units. */
@jsonSchema
@id("urn:agent-monkey:schema:point:a0")
model Point {
  x: float64;
  y: float64;
}

/** A rectangle, in the call's units. */
@jsonSchema
@id("urn:agent-monkey:schema:rect:a0")
model Rect {
  left: float64;
  bottom: float64;
  right: float64;
  top: float64;
}

/** Kinds of objects across sheets, boards, libraries, and multi-board documents. */
@jsonSchema
@id("urn:agent-monkey:schema:object_kind:a0")
union ObjectKind {
  "symbol",
  "footprint",
  "component",
  "pin",
  "parameter",
  "footprint_link",
  "wire",
  "bus",
  "bus_entry",
  "junction",
  "net_label",
  "port",
  "power_port",
  "no_erc",
  "parameter_set",
  "sheet_symbol",
  "sheet_entry",
  "off_sheet_connector",
  "harness_connector",
  "harness_entry",
  "text",
  "note",
  "text_frame",
  "line",
  "polyline",
  "rectangle",
  "rounded_rectangle",
  "polygon",
  "ellipse",
  "pad",
  "track",
  "arc",
  "via",
  "fill",
  "region",
  "body_3d",
  "board_outline",
  "union",
  "layer",
  "module",
  "connection",
  "part",
  "mate",
}

/** Which objects query_objects returns: every part optional, all parts combined. */
model ObjectFilter {
  /** Objects of these kinds. */
  @maxItems(40)
  kinds?: ObjectKind[];

  /** These objects. */
  @maxItems(500)
  ids?: string[];

  /** The objects that belong to these: a component's pins, parameters, pads and footprint drawing; a sheet symbol's entries and parameters. */
  @maxItems(500)
  parents?: string[];

  /** Board objects on these layers, and the layers themselves: a layer id in any spelling (TOP, Top Layer, MECHANICAL13, Mechanical 13), or the layer's name on this board (GND2, Assembly Top). */
  @maxItems(64)
  layers?: string[];

  /** Objects on these nets, ignoring case: board copper; on sheets, the net labels, ports, power ports and off-sheet connectors that name them. */
  @maxItems(200)
  nets?: string[];

  /** Members of these board unions, by union id. */
  @maxItems(100)
  unions?: string[];

  /** Objects whose bounds overlap this rectangle, in the call's units. */
  area?: Rect;

  /** Objects whose designator, name, text, value or comment contains this, ignoring case. */
  @minLength(1)
  @maxLength(255)
  text?: string;
}

/** Objects to read from one document. */
@jsonSchema
@id("urn:agent-monkey:schema:objects_query_input:a0")
model ObjectsQueryInput {
  /** Full path of a schematic sheet (.SchDoc), schematic library (.SchLib), footprint library (.PcbLib), board (.PcbDoc), multi-board schematic (.MbsDoc), or multi-board assembly (.MbaDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  filter?: ObjectFilter;

  /** Number of matching objects to skip. Defaults to 0. */
  @minValue(0)
  offset?: int32;

  /** Maximum number of objects to return, 1 to 500. Defaults to 200. */
  @minValue(1)
  @maxValue(500)
  limit?: int32;
}

/** The document a result is about, and how its positions are given. */
@jsonSchema
@id("urn:agent-monkey:schema:document_frame:a0")
model DocumentFrame {
  path: string;
  kind: "sheet" | "board" | "schlib" | "pcblib" | "mbs" | "mba";
  units: LengthUnit;

  /** user: from the board's user origin. sheet_corner: from the sheet's bottom-left corner. library_origin: from the library component's (0, 0) origin. assembly_origin: 3D origin of a multi-board assembly (mm). */
  origin: "user" | "sheet_corner" | "library_origin" | "assembly_origin";

  /** The sheet's drawing area, the extent of the board outline, or the union of library symbol bounds. */
  extent: Rect;

  /** The active snap grid size of the document, in the call's units, when available. */
  snap_grid?: float64;
}

/**
 * One object of a sheet or board. id, kind and parent are always given; the
 * other fields appear for the kinds the query_objects description lists.
 */
@jsonSchema
@id("urn:agent-monkey:schema:design_object:a0")
model DesignObject {
  /**
   * What every object tool takes. Sheet objects: Altium's unique id. Board
   * objects: the GUID Altium gives every object, which lasts through edits,
   * Undo, and save and reopen. Unions: union:N, until an Undo or a reopen
   * renumbers them; a union's name lasts.
   * Layers: the layer token, for example TOP or MECHANICAL13.
   */
  id: string;

  kind: ObjectKind;

  /** The id of the object this one belongs to, or empty. */
  parent: string;

  /** Where the object is, in the call's units. */
  bounds?: Rect;

  /** Board objects: the layer token. */
  layer?: string;

  /** The net name, or empty. */
  net?: string;

  /** Board objects in a union: the union's id. */
  `union`?: string;

  /** Board components and pads: Altium's unique id on the board. */
  unique_id?: string;

  /** Board components: schematic source unique id used by ECO and schematic cross-probing. */
  source_unique_id?: string;

  /** Board components: schematic source hierarchical path used by ECO in hierarchical and multi-channel designs. */
  source_hierarchical_path?: string;

  /** Board components: schematic source component library name recorded by ECO. */
  source_component_library?: string;

  /** Board components: schematic source library reference (design item id) recorded by ECO. */
  source_lib_reference?: string;

  /** Board components: source PCB footprint library name recorded by ECO. */
  source_footprint_library?: string;

  /** Board components and footprint library footprints: key-value parameter map (e.g. PIN1_PAD, INDUCTOR_SYMBOL, MPN). */
  parameters?: Record<string>;

  location?: Point;

  /** Schematic pins: the electrical wire-connection endpoint (location + length along rotation), in the call's units. */
  hotspot?: Point;

  /** Schematic pins: pin length, in the call's units. */
  length?: float64;

  /** Schematic pins: canonical electrical type (INPUT, IO, OUTPUT, OPEN_COLLECTOR, PASSIVE, HIZ, OPEN_EMITTER, POWER). */
  electrical_type?: string;

  /** Schematic components: whether child pins are unlocked for direct movement on the sheet. */
  pins_moveable?: boolean;
  start?: Point;
  end?: Point;
  center?: Point;
  radius?: float64;
  start_angle?: float64;
  end_angle?: float64;
  corner1?: Point;
  corner2?: Point;

  /** Wires, buses and polylines: the vertices in order. Regions: the outline. */
  points?: Point[];

  /** Regions: each hole's vertices. */
  holes?: Point[][];

  /** The stroke width of a track or arc. */
  line_width?: float64;

  /** Pads: the size on the top layer. */
  width?: float64;

  height?: float64;
  rotation?: float64;
  mirrored?: boolean;
  diameter?: float64;
  hole?: float64;

  /** Display text: a note's, a net label's net, a port's name, a board text's text with special strings such as .Designator as entered. */
  text?: string;

  /** Board text: the text as the board shows it, special strings replaced. */
  displayed?: string;

  /** A pin's, sheet entry's, parameter's, union's or layer's name. */
  name?: string;

  /** A parameter's value. */
  value?: string;

  /** A parameter: hidden on the sheet. */
  hidden?: boolean;

  /** A component's designator, or a pin's or pad's number. */
  designator?: string;

  comment?: string;
  description?: string;
  lib_reference?: string;
  footprint?: string;

  /** Cloud-managed schematic and PCB components: Altium 365 vault/item/revision provenance. */
  vault_guid?: string;
  item_guid?: string;
  revision_guid?: string;
  revision_hrid?: string;
  revision_state?: string;
  revision_status?: string;

  /** Sheet components: the part (unit) shown, and how many parts the component has. */
  part?: int32;

  part_count?: int32;
  side?: "top" | "bottom";
  font?: "stroke" | "truetype";
  font_name?: string;
  font_size?: int32;
  font_bold?: boolean;
  font_italic?: boolean;
  font_underline?: boolean;
  stroke_width?: float64;
  autoposition?: boolean;

  /** Schematic components: active display mode (0-based), designator font, and comment font. */
  display_mode?: int32;
  designator_font_name?: string;
  designator_font_size?: int32;
  designator_font_bold?: boolean;
  comment_font_name?: string;
  comment_font_size?: int32;
  comment_font_bold?: boolean;

  /** Schematic pins: custom name/designator fonts, colors, and alternate pin functions (defined & selected). */
  name_font_name?: string;
  name_font_size?: int32;
  name_font_bold?: boolean;
  name_font_italic?: boolean;
  name_color?: string;
  designator_font_italic?: boolean;
  designator_color?: string;
  defined_functions?: string[];
  selected_functions?: string[];

  /** Pads: canonical shape on the top layer (CIRCLE, RECTANGLE, OCTAGONAL, ROUNDED_RECTANGLE, CUSTOM). */
  shape?: string;

  /** Regions: canonical kind (COPPER, BOARD_CUTOUT, POLYGON_CUTOUT, DASHED_OUTLINE, CAVITY_DEFINITION), orthogonal to is_keepout. */
  region_kind?: string;

  /** Board regions: true when the region acts as a keepout. */
  is_keepout?: boolean;

  /** Polylines: true when an end has an arrowhead. */
  arrow?: boolean;

  sheet_name?: string;
  file_name?: string;
  from_layer?: string;
  to_layer?: string;

  /** Layers: copper, mechanical or other. */
  layer_kind?: "copper" | "mechanical" | "other";

  /** Layers: whether the layer is enabled; every board has mechanical layers 1 to 1024. */
  enabled?: boolean;

  /** Copper layers: position in the stack from the top, 1-based. */
  stack_index?: int32;

  /** Mechanical layers: canonical layer kind token, for example ASSEMBLY_TOP or BODY_3D_TOP. */
  mechanical_kind?: string;

  /** Mechanical layers: canonical token of the paired opposite-side mechanical layer (e.g. MECHANICAL37), or empty when unpaired. */
  mechanical_pair?: string;

  /** Layers: objects on the layer. Unions: members. */
  object_count?: int32;

  /** Unions: Altium's union type. */
  union_type?: string;

  /** Symbols and components: canonical component kind (STANDARD, MECHANICAL, GRAPHICAL, NET_TIE_BOM, NET_TIE_NO_BOM, STANDARD_NO_BOM, JUMPER). */
  component_kind?: string;

  /** Symbols: number of graphical display modes. */
  display_mode_count?: int32;

  /** Schematic pins: net name connected when hidden is true. */
  hidden_net_name?: string;

  /** Schematic pins: whether the pin name is displayed. */
  show_name?: boolean;

  /** Schematic pins: whether the pin designator is displayed. */
  show_designator?: boolean;

  /** Schematic pins: canonical IEEE symbol tokens (NONE, DOT, CLOCK, ACTIVE_LOW_INPUT, ACTIVE_LOW_OUTPUT, etc.). */
  symbol_inner?: string;
  symbol_outer?: string;
  symbol_inner_edge?: string;
  symbol_outer_edge?: string;

  /** Schematic graphics and pins: #RRGGBB stroke/foreground colour. */
  color?: string;

  /** Schematic filled graphics: #RRGGBB fill colour. */
  area_color?: string;

  /** Schematic graphics: line width preset (SMALLEST, SMALL, MEDIUM, LARGE). */
  line_width_size?: "SMALLEST" | "SMALL" | "MEDIUM" | "LARGE";

  /** Schematic closed graphics (rectangle, rounded_rectangle, polygon, ellipse): solid fill enabled. */
  filled?: boolean;

  /** Schematic closed graphics: transparent fill enabled. */
  transparent?: boolean;

  /** Rounded rectangles: X and Y corner radii, in the call's units. */
  corner_x_radius?: float64;
  corner_y_radius?: float64;

  /** Ellipses: Y radius, in the call's units. */
  secondary_radius?: float64;

  /** Schematic text: canonical justification token (BOTTOM_LEFT, CENTER, etc.). */
  justification?: string;

  /** Footprint links (footprint_link): PCB footprint model name. */
  model_name?: string;

  /** Footprint links: library path or empty for project/any library. */
  library?: string;

  /** Footprint links: true when this footprint is the component's active/current footprint. */
  is_current?: boolean;

  /** Pads: plated through-hole flag. */
  plated?: boolean;

  /** Pads (ROUNDED_RECTANGLE): corner radius, in the call's units. */
  corner_radius?: float64;

  /** Pads: solder mask expansion, in the call's units. */
  solder_mask_expansion?: float64;

  /** Pads: paste mask expansion, in the call's units. */
  paste_mask_expansion?: float64;

  /** Pads: top/bottom solder mask tenting flags. */
  tenting_top?: boolean;
  tenting_bottom?: boolean;

  /** 3D bodies (body_3d): standoff and overall height above the board, in the call's units. */
  standoff_height?: float64;
  overall_height?: float64;

  /** 3D bodies: STEP model file path (when authored from STEP) or embedded model name. */
  step_file?: string;

  /** 3D bodies: model identifier. */
  identifier?: string;

  /** 3D bodies: X/Y/Z model rotations in degrees. */
  rotation_x?: float64;
  rotation_y?: float64;
  rotation_z?: float64;

  /** Schematic components: source library name ("*" for direct in-sheet synthesized symbols). */
  source_library?: string;

  /** Schematic ports and sheet entries: canonical I/O direction (UNSPECIFIED, INPUT, OUTPUT, BIDIRECTIONAL). */
  io_type?: string;

  /** Schematic power ports: canonical symbol style (CIRCLE, ARROW, BAR, WAVE, GND_POWER, GND_SIGNAL, GND_EARTH). */
  power_style?: string;

  /** Schematic sheet entries: side of the sheet symbol (LEFT, RIGHT, TOP, BOTTOM) and distance from top edge. */
  entry_side?: "LEFT" | "RIGHT" | "TOP" | "BOTTOM";
  distance_from_top?: float64;

  /** Board components and primitives, and schematic objects: true when locked against edits or movement. */
  locked?: boolean;

  /** Board components: true when Altium's UI "Lock Primitives" flag is set on the component (does not block update_objects or delete_objects). */
  primitives_locked?: boolean;

  /** Board components: true when the component's designator text is shown. */
  designator_visible?: boolean;

  /** Board components: true when the component's comment text is shown. */
  comment_visible?: boolean;

  /** Board polygons: poured state and remove-dead-copper flag. */
  poured?: boolean;
  remove_dead?: boolean;

  /** Copper layers (physical stackup): copper thickness, adjacent dielectric thickness, material, and dielectric constant. */
  copper_thickness?: float64;
  dielectric_height?: float64;
  dielectric_material?: string;
  dielectric_constant?: float64;

  /** Multi-board assembly parts and mates (z in mm; rotation_x/y/z in degrees). */
  z?: float64;
  part_type?: string;
  source_document?: string;
  mate_type?: string;
}

/** One page of objects from one document. */
@jsonSchema
@id("urn:agent-monkey:schema:objects:a0")
model Objects {
  type: "agent_monkey.objects";
  version: "a0";
  source: LiveSource;
  document: DocumentFrame;

  /** Number of matching objects. */
  @minValue(0)
  total: int32;

  @minValue(0)
  offset: int32;

  /** Sheets: in sheet order, each component or sheet symbol followed by its own objects. Boards: layers, then unions, then objects in board order, each component followed by its own. */
  objects: DesignObject[];

  /** True when objects remain after this page; ask again with offset + objects.length. */
  has_more: boolean;

  /** Objects or fields that could not be read. */
  warnings: string[];
}

/**
 * Reads the objects of one schematic sheet (.SchDoc), board (.PcbDoc), symbol
 * library (.SchLib), footprint library (.PcbLib), or multi-board document
 * (.MbsDoc, .MbaDoc), filtered and a page at a time. The document is loaded if
 * it is not open; it is not changed.
 *
 * Every object has an id (what the other object tools take), a kind and a
 * parent (the id of the container it belongs to: a pin's symbol/component, a
 * pad's footprint/component, a parameter's owner, or "" for sheet-level
 * parameters). Results are flat: a container's children follow it. Lengths are
 * in units (mil by default, mm or nm), exact on Altium's 0.0001 mil grid
 * (multi-board assemblies report mm poses). Board positions are from the
 * board's user origin; sheet positions from the sheet's bottom-left corner.
 * Use get_netlist for compiled schematic connectivity.
 */
@route("/api/v1/ops/query_objects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op query_objects(@body input: ObjectsQueryInput): Objects | ErrorResult;

/**
 * One object to create, shaped as query_objects returns it, without an id.
 * Give the fields its kind takes (see create_objects).
 */
@jsonSchema
@id("urn:agent-monkey:schema:object_input:a0")
model ObjectInput {
  kind: ObjectKind;

  /** A name for this object within the call, so another object in it can refer to it as \@name; for example a symbol or union and its children. */
  @minLength(1)
  @maxLength(64)
  ref?: string;

  /** Child objects: the id of the owner (symbol, component, pin) or \@ref of an object created in the same call. */
  @maxLength(64)
  parent?: string;

  /** Board objects: the layer, by id or name (see query_objects). */
  @maxLength(128)
  layer?: string;

  /** Board objects: the union to put it in, by id or as \@ref of a union created in the same call. */
  @maxLength(64)
  `union`?: string;

  location?: Point;
  start?: Point;
  end?: Point;
  center?: Point;
  radius?: float64;
  secondary_radius?: float64;
  start_angle?: float64;
  end_angle?: float64;
  corner1?: Point;
  corner2?: Point;
  corner_x_radius?: float64;
  corner_y_radius?: float64;

  @minItems(2)
  @maxItems(10000)
  points?: Point[];

  line_width?: float64;
  line_width_size?: "SMALLEST" | "SMALL" | "MEDIUM" | "LARGE";
  height?: float64;
  length?: float64;
  rotation?: float64;
  mirrored?: boolean;
  font?: "stroke" | "truetype";

  font_name?: string;
  stroke_width?: float64;
  text?: string;
  name?: string;
  value?: string;
  designator?: string;
  comment?: string;
  description?: string;

  /** Symbols and child objects: part index (0 = shared across all parts, 1..N = specific part). */
  part?: int32;

  /** Symbols: number of sub-parts (default 1). */
  part_count?: int32;

  component_kind?: string;
  electrical_type?: string;
  hidden?: boolean;
  hidden_net_name?: string;
  show_name?: boolean;
  show_designator?: boolean;
  symbol_inner?: string;
  symbol_outer?: string;
  symbol_inner_edge?: string;
  symbol_outer_edge?: string;

  /** #RRGGBB stroke/foreground colour. */
  color?: string;

  /** #RRGGBB fill colour. */
  area_color?: string;

  filled?: boolean;
  transparent?: boolean;
  justification?: string;
  model_name?: string;
  library?: string;
  is_current?: boolean;
  arrow?: boolean;

  /** PCB pads: width, hole diameter, plated flag, shape, corner radius, mask expansions, tenting, keepout. */
  width?: float64;
  hole?: float64;
  plated?: boolean;
  shape?: string;
  corner_radius?: float64;
  solder_mask_expansion?: float64;
  paste_mask_expansion?: float64;
  tenting_top?: boolean;
  tenting_bottom?: boolean;

  /** PCB regions and pads: canonical region_kind and keepout flag. */
  region_kind?: string;
  is_keepout?: boolean;

  /** 3D bodies (body_3d). */
  standoff_height?: float64;
  overall_height?: float64;
  step_file?: string;
  identifier?: string;
  rotation_x?: float64;
  rotation_y?: float64;
  rotation_z?: float64;

  /** Schematic components (library placement, A365 cloud placement, or direct in-sheet synthesis), sheet symbols, ports, power ports, sheet entries. */
  lib_reference?: string;
  source_kind?: "local" | "cloud";
  @maxLength(128)
  vault_guid?: string;
  @maxLength(128)
  item_guid?: string;
  @maxLength(128)
  revision_guid?: string;
  @maxLength(256)
  hrid?: string;
  pins_moveable?: boolean;
  sheet_name?: string;
  file_name?: string;
  io_type?: string;
  power_style?: string;
  entry_side?: "LEFT" | "RIGHT" | "TOP" | "BOTTOM";
  distance_from_top?: float64;

  /** Board routing, vias, components, and polygons. */
  net?: string;
  diameter?: float64;
  from_layer?: string;
  to_layer?: string;
  side?: "top" | "bottom";
  footprint?: string;
  source_unique_id?: string;
  source_hierarchical_path?: string;
  source_component_library?: string;
  source_lib_reference?: string;
  source_footprint_library?: string;
  /** Board components: key-value parameters to attach when creating the component. */
  parameters?: Record<string>;
  /** Board components: pad designator to net name map applied to the component's pads. */
  pad_nets?: Record<string>;
  locked?: boolean;
  primitives_locked?: boolean;
  designator_visible?: boolean;
  comment_visible?: boolean;
  remove_dead?: boolean;

  /** Multi-board assembly parts (mm). */
  z?: float64;
  source_document?: string;
}

/** Objects to create in one document. */
@jsonSchema
@id("urn:agent-monkey:schema:create_objects_input:a0")
model CreateObjectsInput {
  /** Full path of a schematic sheet (.SchDoc), schematic library (.SchLib), footprint library (.PcbLib), board (.PcbDoc), or multi-board assembly (.MbaDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  @minItems(1)
  @maxItems(500)
  objects: ObjectInput[];

  /** True to check everything and return the receipt without changing anything. */
  dry_run?: boolean = false;
}

/** Fields update_objects can change. */
@jsonSchema
@id("urn:agent-monkey:schema:object_fields:a0")
model ObjectFields {
  /** Symbols and sheet components. */
  designator?: string;
  comment?: string;
  description?: string;
  part_count?: int32;
  component_kind?: string;

  /** Parameters. */
  value?: string;
  hidden?: boolean;

  /** Symbols, pins, parameters, and board unions. */
  name?: string;

  /** Board tracks, arcs, text, fills and regions: a union id, or empty to take the object out of its union. */
  `union`?: string;

  /** Schematic components: toggle direct pin movability. */
  pins_moveable?: boolean;

  location?: Point;
  start?: Point;
  end?: Point;
  center?: Point;
  corner1?: Point;
  corner2?: Point;
  radius?: float64;
  secondary_radius?: float64;
  start_angle?: float64;
  end_angle?: float64;
  corner_x_radius?: float64;
  corner_y_radius?: float64;
  @minItems(2)
  @maxItems(10000)
  points?: Point[];
  length?: float64;
  rotation?: float64;
  mirrored?: boolean;
  electrical_type?: string;
  hidden_net_name?: string;
  show_name?: boolean;
  show_designator?: boolean;
  /** Schematic pin IEEE symbols (pass "NONE" or "" to clear). */
  symbol_inner?: string;
  symbol_outer?: string;
  symbol_inner_edge?: string;
  symbol_outer_edge?: string;
  part?: int32;
  color?: string;
  area_color?: string;
  line_width_size?: "SMALLEST" | "SMALL" | "MEDIUM" | "LARGE";
  filled?: boolean;
  transparent?: boolean;
  text?: string;
  justification?: string;
  model_name?: string;
  library?: string;
  is_current?: boolean;

  /** PCB footprints, pads, tracks, arcs, text, fills, regions, and 3D bodies. */
  layer?: string;
  width?: float64;
  height?: float64;
  line_width?: float64;
  hole?: float64;
  plated?: boolean;
  shape?: string;
  corner_radius?: float64;
  solder_mask_expansion?: float64;
  paste_mask_expansion?: float64;
  tenting_top?: boolean;
  tenting_bottom?: boolean;
  region_kind?: string;
  is_keepout?: boolean;
  standoff_height?: float64;
  overall_height?: float64;
  /** 3D body STEP model replacement: full path to a .step/.stp file to embed on the body_3d. */
  step_file?: string;
  rotation_x?: float64;
  rotation_y?: float64;
  rotation_z?: float64;
  identifier?: string;

  /** Schematic components, sheet symbols, ports, power ports, sheet entries. */
  lib_reference?: string;
  sheet_name?: string;
  file_name?: string;
  io_type?: string;
  power_style?: string;
  entry_side?: "LEFT" | "RIGHT" | "TOP" | "BOTTOM";
  distance_from_top?: float64;
  display_mode?: int32;

  /** PCB text font mode and stroke width. */
  font?: "stroke" | "truetype";
  stroke_width?: float64;

  /** Schematic presentation fonts, parameter autoposition, pin fonts/colors, and alternate pin functions. */
  font_name?: string;
  font_size?: int32;
  font_bold?: boolean;
  font_italic?: boolean;
  font_underline?: boolean;
  autoposition?: boolean;
  designator_font_name?: string;
  designator_font_size?: int32;
  designator_font_bold?: boolean;
  designator_font_italic?: boolean;
  designator_color?: string;
  comment_font_name?: string;
  comment_font_size?: int32;
  comment_font_bold?: boolean;
  name_font_name?: string;
  name_font_size?: int32;
  name_font_bold?: boolean;
  name_font_italic?: boolean;
  name_color?: string;
  defined_functions?: string[];
  selected_functions?: string[];

  /** Board routing, vias, components, and polygons. */
  net?: string;
  diameter?: float64;
  from_layer?: string;
  to_layer?: string;
  side?: "top" | "bottom";
  footprint?: string;
  source_unique_id?: string;
  source_hierarchical_path?: string;
  source_component_library?: string;
  source_lib_reference?: string;
  source_footprint_library?: string;
  /** Board components and PcbLib footprints: parameter patch (expect gives current values for those keys, "" when absent). */
  parameters?: Record<string>;
  /** Board components and PcbLib footprints: parameter names to remove (expect lists names expected to exist). */
  remove_parameters?: string[];
  locked?: boolean;
  primitives_locked?: boolean;
  designator_visible?: boolean;
  comment_visible?: boolean;
  remove_dead?: boolean;

  /** Board layers and physical layer stack. */
  enabled?: boolean;
  /** Mechanical layers: canonical token of the paired opposite-side mechanical layer (e.g. MECHANICAL37), or empty string to unpair. */
  mechanical_pair?: string;
  copper_thickness?: float64;
  dielectric_height?: float64;
  dielectric_material?: string;
  dielectric_constant?: float64;

  /** Multi-board assembly parts (mm). */
  z?: float64;
}

/** A change to one object: the new values, and the values it must have now. */
model ObjectChange {
  @minLength(1)
  @maxLength(64)
  id: string;

  /** The fields to change and their new values. */
  set: ObjectFields;

  /** The current value of every field in set, as query_objects returns it. The call is refused if any differs. */
  expect: ObjectFields;
}

/** Changes to objects of one document. */
@jsonSchema
@id("urn:agent-monkey:schema:update_objects_input:a0")
model UpdateObjectsInput {
  /** Full path of a schematic sheet (.SchDoc), schematic library (.SchLib), footprint library (.PcbLib), board (.PcbDoc), or multi-board assembly (.MbaDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  @minItems(1)
  @maxItems(500)
  changes: ObjectChange[];

  /** True to check everything and return the receipt without changing anything. */
  dry_run?: boolean = false;
}

/** Objects to delete from one document. */
@jsonSchema
@id("urn:agent-monkey:schema:delete_objects_input:a0")
model DeleteObjectsInput {
  /** Full path of a schematic sheet (.SchDoc), schematic library (.SchLib), footprint library (.PcbLib), board (.PcbDoc), or multi-board assembly (.MbaDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  /** Ids from query_objects. */
  @minItems(1)
  @maxItems(500)
  ids: string[];

  /** True to check everything and return the receipt without changing anything. */
  dry_run?: boolean = false;
}

/** What an object edit did, read back from Altium. */
@jsonSchema
@id("urn:agent-monkey:schema:edit_receipt:a0")
model EditReceipt {
  type: "agent_monkey.edit_receipt";
  version: "a0";
  source: LiveSource;
  document: DocumentFrame;

  /** True when nothing changed because the call was a dry run. */
  dry_run: boolean;

  /** The objects created, with their new ids. In a dry run, as asked for, with empty ids. */
  created: DesignObject[];

  /** The objects changed, as they are now. In a dry run, as they are before the change. */
  updated: DesignObject[];

  /** The objects deleted, as they were. */
  deleted: DesignObject[];

  /** True when the document has unsaved edits after the call. */
  document_modified: boolean;

  /** What else the call did, such as enabling a layer to draw on it. */
  notes: string[];
}

/**
 * Creates objects in one schematic sheet (.SchDoc), board (.PcbDoc), symbol
 * library (.SchLib), footprint library (.PcbLib), or multi-board assembly
 * (.MbaDoc), as one Undo step. Each object is shaped as query_objects returns
 * it, without an id; use ref + parent/union "\@ref" to build parent containers
 * (symbols, footprints, direct in-sheet/in-board components, unions, sheet
 * symbols) and their children in one atomic call.
 *
 * Everything is validated up front; if anything is wrong, nothing changes and
 * the error lists all problems found. Supports dry_run: true. The document is
 * left modified and unsaved. Returns the created objects read back from Altium.
 */
@route("/api/v1/ops/create_objects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "add")
op create_objects(@body input: CreateObjectsInput): EditReceipt | ErrorResult;

/**
 * Changes fields of objects in one schematic sheet (.SchDoc), board (.PcbDoc),
 * symbol library (.SchLib), footprint library (.PcbLib), or multi-board
 * assembly (.MbaDoc), as one Undo step. Each change gives the object's id, the
 * new values in set, and in expect the values the object has now; if any
 * expected value differs, nothing changes.
 *
 * Supports sheet components (including in-place pin/body edits, pins_moveable,
 * and locked), text frames, sheet/component parameters, library
 * symbols/footprints, board components and their footprint-owned child
 * primitives (pads, tracks, arcs, text, fills, regions, 3D bodies), free
 * routing/copper primitives, board_outline, stackup/layer properties, unions,
 * and multi-board assembly parts. Editing child geometry on a placed component
 * notes in the receipt that local geometry now diverges from its library.
 * Locked objects can be unlocked by setting locked: false. Supports dry_run:
 * true. The document is left modified and unsaved. Returns the changed objects
 * read back from Altium.
 */
@route("/api/v1/ops/update_objects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op update_objects(@body input: UpdateObjectsInput): EditReceipt | ErrorResult;

/**
 * Deletes objects by id from one schematic sheet (.SchDoc), board (.PcbDoc),
 * symbol library (.SchLib), footprint library (.PcbLib), or multi-board
 * assembly (.MbaDoc), as one Undo step.
 *
 * Deleting a union keeps its members, out of any union. Component-owned
 * footprint primitives on a board (pads, tracks, arcs, non-built-in text,
 * fills, regions, 3D bodies) can be deleted; built-in component designator and
 * comment texts and locked objects are refused. Everything is validated up
 * front; if anything is refused, nothing is deleted. Supports dry_run: true.
 * The document is left modified and unsaved. Returns the deleted objects as
 * they were.
 */
@route("/api/v1/ops/delete_objects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op delete_objects(@body input: DeleteObjectsInput): EditReceipt | ErrorResult;

// ---------------------------------------------------------------------------
// Live design review
//
// The rows follow the field names of the Altium interop plugin's schematic
// compile oracle, so a review can be compared with other compilers of the
// same design. A string Altium returns as null is written as an empty string,
// except a sheet's sheet_number and document_number, where null means the
// parameter is absent.
// ---------------------------------------------------------------------------

/**
 * Parts of a live review:
 * - violations: Altium's compile messages and ERC violations;
 * - physical_documents: the compiled document instances, one per sheet use;
 * - components, sheet_symbols, nets: the flattened design;
 * - net_items: the pins, ports, sheet entries, net labels and power objects of
 *   each net (adds nets).
 */
union ReviewSection {
  "violations",
  "physical_documents",
  "components",
  "sheet_symbols",
  "nets",
  "net_items",
}

/** Which project to review, and which parts to return. */
@jsonSchema
@id("urn:agent-monkey:schema:review_input:a0")
model ReviewInput {
  /** Full path of an open project file. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /**
   * Parts to return besides the compile result and summary. Defaults to
   * violations only; components, nets and net items can be large.
   */
  @maxItems(6)
  sections?: ReviewSection[];

  /** True to force a full recompile via DM_MainCompile(eCompile_All, forceCompile: true, showMessagePanel: false). */
  force_compile?: boolean = false;

  /** True to also report project ERC error kinds currently muted (eNoReport) in project options. */
  include_muted_checks?: boolean = false;
}

/** How the compile went, and project-level compile settings. */
model ReviewCompile {
  success: boolean;
  message: string;
  compile_strategy: string;
  project_available: boolean;
  flattened_document_available: boolean;

  /** True when a hierarchical compile expanded no sheet symbol into child sheets. */
  suspect_physical_hierarchy_unexpanded: boolean;

  project_file_name: string;
  project_full_path: string;
  hierarchy_mode: string;
  hierarchy_mode_for_compile: string;
  channel_designator_format: string;
  channel_room_naming_style: string;
  channel_room_level_separator: string;
  logical_document_count: int32;
  physical_document_count: int32;
  top_level_logical_document: string;
  top_level_physical_document: string;
  warnings: string[];
  errors: string[];
}

/** Counts of the flattened design. */
model ReviewSummary {
  flattened_component_count: int32;
  flattened_net_count: int32;
  flattened_sheet_symbol_count: int32;
  flattened_document: string;
  physical_document_count: int32;
  top_level_logical_document: string;
  top_level_physical_document: string;
  errors: string[];
}

/** A sheet symbol that places a physical document. */
model ReviewParentSheetSymbol {
  index: int32;
  unique_id: string;
  owner_document_path: string;
  logical_designator: string;
  physical_designator: string;
  sheet_symbol_file_name: string;
  errors: string[];
}

/** One compiled document instance. */
model ReviewDocument {
  index: int32;
  full_path: string;
  file_name: string;
  document_kind: string;
  document_id: string;
  is_physical_document: boolean;
  physical_instance_path: string;
  physical_instance_name: string;
  physical_room_name: string;
  sheet_number: string | null;
  document_number: string | null;
  current_instance_number: int32;
  channel_index: int32;
  channel_prefix: string;
  child_document_count: int32;
  component_count: int32;
  net_count: int32;
  sheet_symbol_count: int32;
  parent_sheet_symbols: ReviewParentSheetSymbol[];
  errors: string[];
}

/** One component of the flattened design. */
model ReviewComponent {
  index: int32;
  owner_document_path: string;
  logical_designator: string;
  full_logical_designator: string;
  full_logical_designator_for_display: string;
  physical_designator: string;
  full_physical_designator: string;
  full_physical_designator_for_display: string;
  calculated_designator: string;
  source_designator: string;
  source_hierarchical_path: string;
  physical_path: string;
  unique_id: string;
  unique_id_path: string;
  source_unique_id: string;
  library_reference: string;
  footprint: string;
  part_id: int32;
  display_mode: int32;
  channel_offset: int32;
  instance_count: int32;
  pin_count: int32;
  all_pin_count: int32;
  errors: string[];
}

/** A sheet entry of a sheet symbol. */
model ReviewSheetEntryRef {
  family: "sheet_entry";
  index: int32;
  id: string;
  object_kind: string;
  owner_document_path: string;
  owner_net_physical_name: string;
  errors: string[];
}

/** A child sheet a sheet symbol places. */
model ReviewChildSheetRef {
  index: int32;
  full_path: string;
  file_name: string;
  physical_instance_path: string;
  channel_index: int32;
  errors: string[];
}

/** One sheet symbol placement of the flattened design. */
model ReviewSheetSymbol {
  index: int32;
  owner_document_path: string;
  unique_id: string;
  logical_designator: string;
  calculated_designator: string;
  physical_designator: string;
  sheet_symbol_file_name: string;
  raw_sheet_symbol_file_name: string;
  sheet_entry_count: int32;
  child_sheet_count: int32;
  sheet_entries: ReviewSheetEntryRef[];
  child_sheets: ReviewChildSheetRef[];
  errors: string[];
}

/** Kinds of net item. */
union NetItemFamily {
  "item",
  "pin",
  "port",
  "sheet_entry",
  "net_label",
  "power_object",
}

/** A pin, port, sheet entry, net label or power object of a net. */
@jsonSchema
@id("urn:agent-monkey:schema:review_net_item:a0")
model ReviewNetItem {
  family: NetItemFamily;
  index: int32;
  object_kind: string;
  id: string;
  parent_id: string;
  default_search_id: string;
  owner_document_path: string;
  owner_net_logical_name: string;
  owner_net_physical_name: string;
  owner_harness_net_logical_name: string;
  owner_harness_net_physical_name: string;
  net_name: string;
  flattened_net_name: string;
  net_number: string;
  sheet_name: string;
  port_name: string;
  net_label_text: string;
  power_text: string;
  cross_sheet_text: string;
  parent_sheet_symbol_name: string;
  parent_sheet_symbol_sheet_name: string;
  sheet_symbol_id: string;
  linked_object_id: string;
  logical_part_designator: string;
  full_logical_part_designator: string;
  physical_part_designator: string;
  full_physical_part_designator: string;
  pin_name: string;
  pin_number: string;
  full_pin_name: string;
  part_unique_id: string;
  component_unique_id: string;
  full_unique_id: string;
  part_id: int32;
  owner_part_id: int32;
  is_hidden: boolean;
  is_inferred_from_harness: boolean;
  errors: string[];
}

/** One net of the flattened design. The item lists are empty unless net_items was asked for. */
model ReviewNet {
  index: int32;
  name: string;
  full_name: string;
  calculated_name: string;
  net_number: string;
  scope: string;
  signal_type: string;
  electrical: string;
  is_auto_generated: boolean;
  is_local: boolean;
  is_bus_element: boolean;
  all_item_count: int32;
  pin_count: int32;
  port_count: int32;
  sheet_entry_count: int32;
  net_label_count: int32;
  power_object_count: int32;
  cross_sheet_connector_count: int32;
  line_count: int32;
  sub_wire_count: int32;
  splice_count: int32;
  inline_splice_count: int32;
  no_connect_count: int32;
  directive_count: int32;
  items: ReviewNetItem[];
  pins: ReviewNetItem[];
  ports: ReviewNetItem[];
  sheet_entries: ReviewNetItem[];
  net_labels: ReviewNetItem[];
  power_objects: ReviewNetItem[];
  errors: string[];
}

/** An object a violation names. */
model ReviewRelatedObject {
  object_kind: string;
  descriptor: string;
  owner_document_path: string;

  /** The net item id, when the object is a net item. */
  id?: string;

  errors: string[];
}

/** One compile message or ERC violation. */
model ReviewViolation {
  index: int32;
  error_kind: string;
  error_level: string;
  compilation_stage: string;
  descriptor: string;
  detail: string;
  is_suppressed: boolean;
  related_objects: ReviewRelatedObject[];
  errors: string[];
}

/** A compiled review of an open project, from Altium's memory. */
@jsonSchema
@id("urn:agent-monkey:schema:live_review:a0")
model LiveReview {
  type: "agent_monkey.live_review";
  version: "a0";
  source: LiveSource;
  project_path: string;

  /** The sections this result holds; the others are empty. */
  include_sections: ReviewSection[];

  compile: ReviewCompile;
  summary: ReviewSummary;
  violations: ReviewViolation[];
  physical_documents: ReviewDocument[];
  components: ReviewComponent[];
  sheet_symbols: ReviewSheetSymbol[];
  nets: ReviewNet[];

  /** ERC check names configured as No Report (muted) when include_muted_checks=true. */
  muted_checks?: string[];

  /** Rows Altium could not provide. */
  warnings: string[];
}

/**
 * Compiles an open project as Altium's Project > Compile does, including edits
 * the user has not saved, and returns Altium's compile messages and ERC
 * violations. It can also return the compiled design: physical documents,
 * components, sheet symbols, nets and net items, in a detailed layout that is
 * large: components, nets and net items of a 150-part board are about 2 MB.
 * For what is connected to what, and the parts' values, use get_netlist. It
 * never loads, changes or saves a document.
 */
@route("/api/v1/ops/review_live_design")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op review_live_design(@body input: ReviewInput): LiveReview | ErrorResult;

/** Which project, and which part of its netlist to return. */
@jsonSchema
@id("urn:agent-monkey:schema:netlist_input:a0")
model NetlistInput {
  /** Full path of an open project file. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /**
   * Parameter names to return for each component, for example "Value" or
   * "Manufacturer Part Number", matched without regard to case. The summary
   * lists the names the design uses.
   */
  @maxItems(30)
  parameters?: NetlistName[];

  /**
   * Only these nets, by name, matched without regard to case. Components are
   * then the ones with a pin on them.
   */
  @maxItems(200)
  nets?: NetlistName[];

  /**
   * Only these components, by designator, matched without regard to case, and
   * only the nets with a pin on one of them.
   */
  @maxItems(200)
  designators?: NetlistName[];

  /** Write each pin as "U1.3 VDD", with its name, instead of "U1.3". */
  pin_names?: boolean;
}

@minLength(1)
@maxLength(200)
scalar NetlistName extends string;

/** A component of the compiled design. */
model NetlistComponent {
  /** The designator as on the board: with any channel suffix, without a part letter. */
  designator: string;

  /**
   * The component's comment as Altium shows it, usually its value or part
   * number: a comment "=Value" shows the Value parameter's value.
   */
  comment: string;

  description: string;
  library_reference: string;
  footprint: string;

  /** File name of the sheet the component is on. */
  sheet: string;

  /**
   * Present when the call names parameters: the requested ones the component
   * has, by the name it uses, with their values as Altium shows them (a value
   * "=Value" shows the Value parameter's value). A requested name the component
   * lacks is left out.
   */
  parameters?: Record<string>;
}

/** A net and the component pins on it. */
model NetlistNet {
  name: string;

  /**
   * Each pin as designator, a dot and pin number, for example "U1.3"; with
   * pin_names, a space and the pin's name follow ("U1.3 VDD").
   */
  pins: string[];
}

/** The size of the whole design, whatever the filters. */
model NetlistSummary {
  component_count: int32;
  net_count: int32;
  pin_count: int32;

  /** Every parameter name the components use, sorted. */
  parameter_names: string[];
}

/** The compiled design's components and nets, compactly, from Altium's memory. */
@jsonSchema
@id("urn:agent-monkey:schema:netlist:a0")
model Netlist {
  type: "agent_monkey.netlist";
  version: "a0";
  source: LiveSource;
  project_path: string;

  /** Whether Altium compiled the project; when false, the lists may be stale or empty. */
  compiled: boolean;

  summary: NetlistSummary;
  components: NetlistComponent[];
  nets: NetlistNet[];

  /** Rows Altium could not provide. */
  warnings: string[];
}

/**
 * Returns an open project's netlist: every component with its comment,
 * description, footprint and the parameters you ask for, and every net with
 * the pins on it as "U1.3". It compiles the project as review_live_design
 * does, so it includes edits the user has not saved. A 150-part board is about
 * 30 KB; on a large design, filter by nets or designators. It never loads,
 * changes or saves a document.
 */
@route("/api/v1/ops/get_netlist")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_netlist(@body input: NetlistInput): Netlist | ErrorResult;

// ---------------------------------------------------------------------------
// Schematic annotation
// ---------------------------------------------------------------------------

/** Input for annotate_schematics. */
@jsonSchema
@id("urn:agent-monkey:schema:annotate_schematics_input:a0")
model AnnotateSchematicsInput {
  /** Full path of an open project file (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional list of specific .SchDoc paths to annotate; omit to annotate all schematic sheets in the project. */
  @maxItems(200)
  sheets?: string[];

  /** True to renumber already-annotated designators from 1; default false (only assigns designators containing '?'). */
  reset_existing?: boolean = false;

  /** True to preview assignments without changing any sheets. */
  dry_run?: boolean = false;
}

/** One designator assignment produced by annotate_schematics. */
model DesignatorAssignment {
  document_path: string;
  id: string;
  old_designator: string;
  new_designator: string;
  lib_reference: string;
}

/** Result of annotate_schematics. */
@jsonSchema
@id("urn:agent-monkey:schema:annotate_schematics_result:a0")
model AnnotateSchematicsResult {
  type: "agent_monkey.annotate_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  dry_run: boolean;
  assigned: DesignatorAssignment[];
  duplicates: string[];
  modified_documents: string[];
  warnings: string[];
}

/**
 * Assigns unique sequential designators (R1, C1, U1, ...) to unannotated
 * schematic components across an open project without popping Altium's modal
 * Annotate dialog. Leaves sheets modified and unsaved; supports dry_run.
 */
@route("/api/v1/ops/annotate_schematics")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op annotate_schematics(@body input: AnnotateSchematicsInput): AnnotateSchematicsResult | ErrorResult;

// ---------------------------------------------------------------------------
// PCB polygon repour
// ---------------------------------------------------------------------------

/** Input for repour_polygons. */
@jsonSchema
@id("urn:agent-monkey:schema:repour_polygons_input:a0")
model RepourPolygonsInput {
  /** Full path of a .PcbDoc of an open project. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Optional list of polygon ids or names to repour; omit to repour all polygons on the board. */
  @maxItems(200)
  polygons?: string[];

  /** True to preview which polygons would be repoured without modifying the board. */
  dry_run?: boolean = false;
}

/** Result of repour_polygons. */
@jsonSchema
@id("urn:agent-monkey:schema:repour_polygons_result:a0")
model RepourPolygonsResult {
  type: "agent_monkey.repour_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  dry_run: boolean;
  repoured_count: int32;
  polygons: string[];
  warnings: string[];
}

/**
 * Rebuilds copper polygon pours on an open .PcbDoc without popping modal
 * dialogs. Leaves the board modified and unsaved; supports dry_run.
 */
@route("/api/v1/ops/repour_polygons")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op repour_polygons(@body input: RepourPolygonsInput): RepourPolygonsResult | ErrorResult;

// ---------------------------------------------------------------------------
// PCB design rules, DRC, ratsnest, and project parameters / variants (Step 9)
// ---------------------------------------------------------------------------

/** Shared name/value pair used by project parameters and variant parameter overrides. */
@jsonSchema
@id("urn:agent-monkey:schema:name_value:a0")
model NameValue {
  name: string;
  value: string;
}

/** Per-layer width and/or differential-pair gap bounds for WIDTH and DIFFERENTIAL_PAIRS_ROUTING rules. */
model RuleLayerValue {
  /** Canonical layer token (e.g. TOP, MID1, BOTTOM). */
  layer: string;
  min_width?: float64;
  preferred_width?: float64;
  max_width?: float64;
  min_gap?: float64;
  preferred_gap?: float64;
  max_gap?: float64;
}

/** One object-pair cell in a CLEARANCE or BOARD_OUTLINE_CLEARANCE matrix. */
model ClearanceMatrixEntry {
  /** Canonical object clearance token (ARC, TRACK, SMD_PAD, TH_PAD, VIA, FILL, POLY, REGION, TEXT, HOLE, OUTLINE_EDGE, CAVITY_EDGE, CUTOUT_EDGE, SPLIT_BARRIER, SPLIT_CONTINUATION). */
  object1: string;
  object2: string;
  clearance: float64;
}

/** Editable fields for creating or updating a PCB design rule. */
@jsonSchema
@id("urn:agent-monkey:schema:design_rule_spec:a0")
model DesignRuleSpec {
  id?: string;
  name?: string;

  /** Canonical rule kind (any of Altium's 69 TRuleKind values, e.g. CLEARANCE, WIDTH, ROUTING_VIA_STYLE, DIFFERENTIAL_PAIRS_ROUTING, POWER_PLANE_CLEARANCE, POWER_PLANE_CONNECT_STYLE, POLYGON_CONNECT_STYLE, SOLDER_MASK_EXPANSION, PASTE_MASK_EXPANSION, HOLE_TO_HOLE_CLEARANCE, BOARD_OUTLINE_CLEARANCE, MINIMUM_ANNULAR_RING, ROUTING_LAYERS, MATCHED_LENGTHS, CREEPAGE, BACK_DRILLING, RETURN_PATH, etc.). */
  rule_kind?: string;

  scope1?: string;
  scope2?: string;

  /** 1-based rule priority within the rule kind (1 = highest priority). */
  @minValue(1)
  @maxValue(65535)
  priority?: int32;

  enabled?: boolean;
  drc_enabled?: boolean;
  comment?: string;

  /** Canonical net scope: DIFFERENT_NETS_ONLY, SAME_NET_ONLY, ANY_NET, DIFFERENT_DIFF_PAIRS_ONLY, or SAME_DIFF_PAIR_ONLY. */
  net_scope?: string;

  /** Rule layer scope: SAME_LAYER or ADJACENT_LAYER. */
  layer_kind?: string;

  clearance?: float64;
  min_width?: float64;
  preferred_width?: float64;
  max_width?: float64;
  min_hole?: float64;
  preferred_hole?: float64;
  max_hole?: float64;
  min_diameter?: float64;
  preferred_diameter?: float64;
  max_diameter?: float64;
  min_gap?: float64;
  preferred_gap?: float64;
  max_gap?: float64;

  /** Per-layer width and/or diff-pair gap overrides for WIDTH and DIFFERENTIAL_PAIRS_ROUTING rules. */
  @maxItems(64)
  layer_values?: RuleLayerValue[];

  /** Object-to-object clearance matrix cells for CLEARANCE or BOARD_OUTLINE_CLEARANCE rules. */
  @maxItems(256)
  clearance_matrix?: ClearanceMatrixEntry[];

  /** Per-layer routing enable flags for ROUTING_LAYERS rules (e.g. { "TOP": true, "MID1": false }). */
  routing_layers?: Record<boolean>;

  /** Typed kind-specific scalar settings (unit-aware lengths in requested units, booleans, or canonical enum strings: e.g. via_style, impedance_driven, impedance_profile_id, max_uncoupled_length, ignore_pad_to_pad, is_matrix, connect_style, relief_air_gap, relief_conductor_width, relief_entries, relief_angle, expansion, expansion_bottom, tenting_top, tenting_bottom, min_annular_ring, min_solder_mask_sliver, tolerance, delay_tolerance, min_length, max_length, allowed, check_distance, max_stub_length, etc.). */
  settings?: Record<PreferenceScalar>;

  /** Universal Altium pipe-parameter overrides (KEY -> VALUE) merged via Export_ToParameters / Import_FromParameters before explicit typed fields so typed fields take precedence. Protected keys (UNIQUEID, SELECTION, RECORD, INDEXFORSAVE, RULEKIND) are refused. */
  raw_parameters?: Record<string>;
}

/** One PCB design rule read back from a live board. */
model DesignRuleRecord {
  id: string;
  name: string;
  rule_kind: string;
  scope1: string;
  scope2: string;
  priority: int32;
  enabled: boolean;
  drc_enabled: boolean;
  comment: string;
  net_scope: string;
  layer_kind: string;
  defined_by_logical_document: boolean;
  summary: string;
  clearance?: float64;
  min_width?: float64;
  preferred_width?: float64;
  max_width?: float64;
  min_hole?: float64;
  preferred_hole?: float64;
  max_hole?: float64;
  min_diameter?: float64;
  preferred_diameter?: float64;
  max_diameter?: float64;
  min_gap?: float64;
  preferred_gap?: float64;
  max_gap?: float64;
  layer_values?: RuleLayerValue[];
  clearance_matrix?: ClearanceMatrixEntry[];
  routing_layers?: Record<boolean>;
  settings?: Record<PreferenceScalar>;
  raw_parameters?: Record<string>;
}

/** Input for manage_design_rules. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_design_rules_input:a0")
model ManageDesignRulesInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  action: "list" | "create" | "update" | "delete" | "reorder" | "export_rul" | "import_rul";

  units?: LengthUnit = "mil";

  /** Optional filter for action=list: canonical rule kinds to include. */
  @maxItems(128)
  rule_kinds?: string[];

  /** Optional filter for action=list: return only enabled rules. */
  enabled_only?: boolean;

  /** When true, include raw Altium |KEY=VALUE| parameters on every returned rule (also included automatically on rules without a dedicated typed codec). */
  include_raw_parameters?: boolean = false;

  /** Rule fields for action=create or action=update. */
  rule?: DesignRuleSpec;

  /** Rule id or name for action=delete, or target for action=update (use target + rule.name to rename a rule, or pass rule.id). */
  @maxLength(255)
  target?: string;

  /** Rule kind for action=reorder. */
  @maxLength(128)
  rule_kind?: string;

  /** Ordered list of rule names or ids (highest priority first) for action=reorder. Rules of rule_kind omitted from rule_order remain appended in their existing relative order. */
  @maxItems(256)
  rule_order?: string[];

  /** Absolute path to an Agent Monkey UTF-8 |KEY=VALUE| rule bundle file for action=export_rul or action=import_rul (modal-free Export_ToParameters/Import_FromParameters format; not Altium's GUI binary OLE .RUL format). */
  @maxLength(1024)
  file_path?: string;

  /** True to validate and preview without modifying the board. */
  dry_run?: boolean = false;
}

/** Result of manage_design_rules. */
@jsonSchema
@id("urn:agent-monkey:schema:design_rules_result:a0")
model DesignRulesResult {
  type: "agent_monkey.design_rules";
  version: "a0";
  source: LiveSource;
  document_path: string;
  action: string;
  dry_run: boolean;
  units: LengthUnit;
  rules: DesignRuleRecord[];
  file_path?: string;
  notes: string[];
}

/**
 * Lists, creates, updates, deletes, reorders, or bulk-exports/imports (modal-free
 * UTF-8 |KEY=VALUE| bundle format, upserting by name + rule_kind) PCB design rules
 * across all 69 Altium rule kinds (56 typed codecs plus universal raw_parameters:
 * clearance matrices, per-layer width & diff-pair rules, impedance profiles, via
 * sizes/styles, pour/plane connect, solder/paste mask, DFM, high-speed length
 * matching, priorities) on an open .PcbDoc. Never saves the board. Note: Altium's
 * PCB:Undo does not revert IPCB_Rule changes; use dry_run: true or action=export_rul
 * before bulk edits, or close without saving to discard.
 */
@route("/api/v1/ops/manage_design_rules")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_design_rules(@body input: ManageDesignRulesInput): DesignRulesResult | ErrorResult;

/** Editable specification for creating or updating a PCB object class. */
model PcbClassSpec {
  id?: string;
  name?: string;
  new_name?: string;

  /** Canonical class member kind: NET, COMPONENT, DIFFERENTIAL_PAIR, PAD, LAYER, POLYGON, FROM_TO, DESIGN_CHANNEL, SPLIT_PLANE, OBJECT_CLASS, SIGNAL, XNET, or XNET_CLASS. */
  member_kind?: string;

  /** Full replacement list of member names (or layer tokens for LAYER classes). */
  @maxItems(2048)
  members?: string[];

  /** Member names (or layer tokens) to add to the class. */
  @maxItems(2048)
  add_members?: string[];

  /** Member names (or layer tokens) to remove from the class. */
  @maxItems(2048)
  remove_members?: string[];
}

/** One PCB object class read back from a live board. */
model PcbClassRecord {
  id: string;
  name: string;
  member_kind: string;
  super_class: boolean;
  member_count: int32;
  members: string[];
}

/** Editable specification for creating or updating a PCB differential pair. */
model PcbDiffPairSpec {
  id?: string;
  name?: string;
  new_name?: string;
  positive_net?: string;
  negative_net?: string;
}

/** One PCB differential pair read back from a live board. */
model PcbDiffPairRecord {
  id: string;
  name: string;
  positive_net: string;
  negative_net: string;
  classes: string[];
}

/** Input for manage_pcb_classes. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_pcb_classes_input:a0")
model ManagePcbClassesInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  action: "list" | "create_class" | "update_class" | "delete_class" | "create_diff_pair" | "update_diff_pair" | "delete_diff_pair";

  /** Optional filter for action=list: class member kinds to include (NET, COMPONENT, DIFFERENTIAL_PAIR, PAD, LAYER, POLYGON, etc.). */
  @maxItems(32)
  member_kinds?: string[];

  /** Include built-in system super-classes (e.g. All Nets) when listing; default false. */
  include_super_classes?: boolean = false;

  /** Class specification for create_class / update_class (or optional member_kind disambiguator for delete_class when multiple class kinds share a name). */
  pcb_class?: PcbClassSpec;

  /** Differential pair specification for create_diff_pair / update_diff_pair. */
  diff_pair?: PcbDiffPairSpec;

  /** Class or differential pair id or name for delete_class / delete_diff_pair (or fallback target for update). */
  @maxLength(255)
  target?: string;

  /** True to validate and preview without modifying the board. */
  dry_run?: boolean = false;
}

/** Result of manage_pcb_classes. */
@jsonSchema
@id("urn:agent-monkey:schema:pcb_classes_result:a0")
model PcbClassesResult {
  type: "agent_monkey.pcb_classes";
  version: "a0";
  source: LiveSource;
  document_path: string;
  action: string;
  dry_run: boolean;
  classes: PcbClassRecord[];
  diff_pairs: PcbDiffPairRecord[];
  notes: string[];
}

/**
 * Lists, creates, updates, or deletes PCB object classes (NET, COMPONENT,
 * DIFFERENTIAL_PAIR, PAD, LAYER, POLYGON, FROM_TO, DESIGN_CHANNEL,
 * SPLIT_PLANE, OBJECT_CLASS, SIGNAL, XNET, XNET_CLASS) and PCB Differential
 * Pair definitions on an open .PcbDoc. Never saves the board; supports
 * dry_run: true to validate before mutating.
 */
@route("/api/v1/ops/manage_pcb_classes")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_pcb_classes(@body input: ManagePcbClassesInput): PcbClassesResult | ErrorResult;

/** Live PCB Design Rule Checker configuration (Online vs Batch rule sets and limits). */
model DrcOptionsRecord {
  batch_rules: string[];
  online_rules: string[];
  max_violation_count: int32;
  verify_shorting_copper: boolean;
  internal_plane_warnings: boolean;
  do_sub_net_details: boolean;
  include_pcb_health: boolean;
  make_drc_file: boolean;
  make_drc_error_list: boolean;
}

/** Input for manage_drc_options. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_drc_options_input:a0")
model ManageDrcOptionsInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  action: "get" | "update";

  /** Full replacement list of canonical rule kinds enabled for Batch DRC. */
  @maxItems(128)
  batch_rules?: string[];

  /** Canonical rule kinds to enable for Batch DRC (additive patch). */
  @maxItems(128)
  enable_batch_rules?: string[];

  /** Canonical rule kinds to disable for Batch DRC (subtractive patch). */
  @maxItems(128)
  disable_batch_rules?: string[];

  /** Full replacement list of canonical rule kinds enabled for Online DRC. */
  @maxItems(128)
  online_rules?: string[];

  /** Canonical rule kinds to enable for Online DRC (additive patch). */
  @maxItems(128)
  enable_online_rules?: string[];

  /** Canonical rule kinds to disable for Online DRC (subtractive patch). */
  @maxItems(128)
  disable_online_rules?: string[];

  @minValue(1)
  @maxValue(100000)
  max_violation_count?: int32;

  verify_shorting_copper?: boolean;
  internal_plane_warnings?: boolean;
  do_sub_net_details?: boolean;
  include_pcb_health?: boolean;

  /** True to validate and preview without modifying the board. */
  dry_run?: boolean = false;
}

/** Result of manage_drc_options. */
@jsonSchema
@id("urn:agent-monkey:schema:drc_options_result:a0")
model DrcOptionsResult {
  type: "agent_monkey.drc_options";
  version: "a0";
  source: LiveSource;
  document_path: string;
  action: string;
  dry_run: boolean;
  options: DrcOptionsRecord;
  notes: string[];
}

/**
 * Reads or updates PCB Design Rule Checker options (Online DRC vs Batch DRC
 * enabled rule kinds, max violation count, shorting-copper verification,
 * internal plane warnings, sub-net details, and PCB health checks) on an open
 * .PcbDoc. Never saves the board. DRC options are outside Altium PCB:Undo; use
 * action=get before updating or dry_run: true to preview.
 */
@route("/api/v1/ops/manage_drc_options")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_drc_options(@body input: ManageDrcOptionsInput): DrcOptionsResult | ErrorResult;

/** Input for run_drc. */
@jsonSchema
@id("urn:agent-monkey:schema:run_drc_input:a0")
model RunDrcInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  /** Optional filter: return only violations whose rule kind matches. */
  @maxItems(128)
  rule_kinds?: string[];

  /** True to include waived DRC violations; default false. */
  include_waived?: boolean = false;

  /** True (default) to call ConnectivelyValidateNets() before checking connectivity rules (BROKEN_NETS / UNROUTED_NET, SHORT_CIRCUIT, CLEARANCE). */
  validate_nets?: boolean = true;

  @minValue(1)
  @maxValue(2000)
  limit?: int32 = 200;

  /** True to refuse with drc_deferred_hidden_desktop (HTTP 409) when Altium is on an inactive virtual desktop so callers can skip heavy DRC passes while Altium is hidden; default false (run with the automatic Heads-Up overlay desktop guard). */
  defer_if_hidden_desktop?: boolean = false;
}

/** One DRC violation on a board. */
model DrcViolation {
  id: string;
  rule_name: string;
  rule_kind: string;
  description: string;
  detail: string;
  layer: string;
  bounds: Rect;
  waived: boolean;
  involved_ids: string[];
}

/** Result of run_drc. */
@jsonSchema
@id("urn:agent-monkey:schema:drc_result:a0")
model DrcResult {
  type: "agent_monkey.drc_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  units: LengthUnit;
  total_violations: int32;
  returned: int32;
  truncated: boolean;
  violations: DrcViolation[];
  warnings: string[];
}

/**
 * Runs Altium's batch Design Rule Check non-modally on an open .PcbDoc and
 * returns structured violations with rule names, coordinates, and involved
 * object ids. Never opens modal dialogs or saves the board; when Altium is
 * on an inactive virtual desktop at check start, automatically guards
 * Altium's native DRC Heads-Up overlay so it stays off the active desktop
 * (or refuses with HTTP 409 when defer_if_hidden_desktop is true).
 */
@route("/api/v1/ops/run_drc")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op run_drc(@body input: RunDrcInput): DrcResult | ErrorResult;

/** Input for get_unrouted. */
@jsonSchema
@id("urn:agent-monkey:schema:get_unrouted_input:a0")
model GetUnroutedInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  /** Optional filter: net names to include (case-insensitive). */
  @maxItems(200)
  nets?: string[];

  /** True (default) to call ConnectivelyValidateNets before reading ratsnest airwires. */
  refresh?: boolean = true;

  @minValue(1)
  @maxValue(2000)
  limit?: int32 = 200;
}

/** One unrouted ratsnest airwire on a board. */
model UnroutedConnection {
  net: string;
  start: Point;
  end: Point;
  from_layer: string;
  to_layer: string;
  length: float64;
}

/** Result of get_unrouted. */
@jsonSchema
@id("urn:agent-monkey:schema:unrouted_result:a0")
model UnroutedResult {
  type: "agent_monkey.unrouted_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  units: LengthUnit;
  total_unrouted: int32;
  unrouted_nets: string[];
  connections: UnroutedConnection[];
  truncated: boolean;
  warnings: string[];
}

/**
 * Reads unrouted ratsnest connections (airwires) on an open .PcbDoc,
 * optionally filtered by net name, with endpoint coordinates and airwire length.
 */
@route("/api/v1/ops/get_unrouted")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_unrouted(@body input: GetUnroutedInput): UnroutedResult | ErrorResult;

/** Input for manage_project_parameters. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_project_parameters_input:a0")
model ManageProjectParametersInput {
  /** Full path of an open project file (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  action: "list" | "set" | "remove";

  /** Parameters to add or update when action=set. */
  @maxItems(200)
  parameters?: NameValue[];

  /** Parameter names to delete when action=remove. */
  @maxItems(200)
  names?: string[];

  /** True to validate and preview without modifying the project. */
  dry_run?: boolean = false;
}

/** Result of manage_project_parameters. */
@jsonSchema
@id("urn:agent-monkey:schema:project_parameters_result:a0")
model ProjectParametersResult {
  type: "agent_monkey.project_parameters";
  version: "a0";
  source: LiveSource;
  project_path: string;
  action: string;
  dry_run: boolean;
  project_modified: boolean;
  parameters: NameValue[];
  notes: string[];
}

/**
 * Lists, adds, updates, or removes project-level parameters on an open .PrjPcb.
 * Leaves the project modified in memory without auto-saving; supports dry_run.
 */
@route("/api/v1/ops/manage_project_parameters")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_project_parameters(@body input: ManageProjectParametersInput): ProjectParametersResult | ErrorResult;

/** One component variation inside a project assembly variant. */
model ComponentVariationRecord {
  designator: string;
  unique_id: string;
  variation_kind: "FITTED" | "NOT_FITTED" | "ALTERNATE";
  alternate_part: string;
  parameters: NameValue[];
}

/** One assembly variant on a project. */
model ProjectVariantRecord {
  name: string;
  description: string;
  allow_variation_past_mask: boolean;
  variations: ComponentVariationRecord[];
}

/** Input for manage_project_variants. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_project_variants_input:a0")
model ManageProjectVariantsInput {
  /** Full path of an open project file (.PrjPcb). */
  @minLength(1)
  project_path: string;

  action: "list" | "create_variant" | "delete_variant" | "set_component" | "clear_component";

  /** Variant name/description for create_variant, delete_variant, set_component, or clear_component (or optional filter for list). */
  variant_name?: string;

  /** Physical designator (e.g. R12) for set_component or clear_component. */
  designator?: string;

  /** Variation kind for set_component. */
  variation_kind?: "FITTED" | "NOT_FITTED" | "ALTERNATE";

  /** Alternate library part name when variation_kind=ALTERNATE. */
  alternate_part?: string;

  /** Optional component parameter overrides for set_component. */
  parameters?: NameValue[];

  /** Optional component parameter override names to remove during set_component. */
  @maxItems(64)
  remove_parameters?: string[];

  /** True to validate and preview without modifying the project. */
  dry_run?: boolean = false;
}

/** Result of manage_project_variants. */
@jsonSchema
@id("urn:agent-monkey:schema:project_variants_result:a0")
model ProjectVariantsResult {
  type: "agent_monkey.project_variants";
  version: "a0";
  source: LiveSource;
  project_path: string;
  action: string;
  dry_run: boolean;
  project_modified: boolean;
  variants: ProjectVariantRecord[];
  notes: string[];
}

/**
 * Lists, creates, or deletes project assembly variants on an open .PrjPcb,
 * and sets or clears component variations (FITTED, NOT_FITTED / DNP,
 * ALTERNATE, and variant parameter overrides). Supports dry_run.
 */
@route("/api/v1/ops/manage_project_variants")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_project_variants(@body input: ManageProjectVariantsInput): ProjectVariantsResult | ErrorResult;

// ---------------------------------------------------------------------------
// Visual capture (Step 10)
// ---------------------------------------------------------------------------

/** Input for capture_view. */
@jsonSchema
@id("urn:agent-monkey:schema:capture_view_input:a0")
model CaptureViewInput {
  /** Full path of an open schematic, library, board, or multi-board document. */
  @minLength(1)
  document_path: string;

  /** Capture mode: auto tries live Altium view capture and falls back to vector render; vector always renders live primitives directly. */
  mode?: "auto" | "window" | "vector" = "auto";

  /** Maximum output width in pixels (64..2048, default 1280). */
  max_width?: int32 = 1280;

  /** Maximum output height in pixels (64..2048, default 960). */
  max_height?: int32 = 960;

  /** Optional object ids to highlight/zoom in the capture. */
  object_ids?: string[];

  /** Optional absolute .png file path to also write the captured image to disk. */
  output_path?: string;

  /** True (default) to include image_base64 (and an MCP image content block); false to return metadata only. */
  include_base64?: boolean = true;
}

/** Result of capture_view. */
@jsonSchema
@id("urn:agent-monkey:schema:capture_view_result:a0")
model CaptureViewResult {
  type: "agent_monkey.capture_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  document_kind: string;
  capture_method: string;
  mime_type: "image/png";
  width: int32;
  height: int32;
  bytes: int32;
  output_path?: string;
  image_base64?: string;
  warnings: string[];
}

/**
 * Captures a PNG image of an open Altium schematic, library, board, or
 * multi-board document without modal dialogs or desktop screen grabs, returning
 * an MCP image content block plus metadata and optional output_path file.
 */
@route("/api/v1/ops/capture_view")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op capture_view(@body input: CaptureViewInput): CaptureViewResult | ErrorResult;

// ---------------------------------------------------------------------------
// Embedded WebView & Agent Guidance
// ---------------------------------------------------------------------------

/** Opens an HTML report or custom page inside Altium's embedded WebView tab. */
@jsonSchema
@id("urn:agent-monkey:schema:open_webview_input:a0")
model OpenWebViewInput {
  /** Absolute path to a local .html file on disk (sibling assets in its folder are served automatically). */
  @minLength(1)
  @maxLength(1024)
  file_path?: string;

  /** Inline HTML document string to serve directly when file_path is omitted. */
  @minLength(1)
  @maxLength(524288)
  html?: string;

  /** Optional Altium document tab title (defaults to "Agent Monkey Report"). */
  @minLength(1)
  @maxLength(120)
  title?: string;

  /** Optional project file path (.PrjPcb/.PrjMbd); when provided with html and save_to_project=true, persists the report under <project_dir>/.agent_monkey/reports/ (with .gitignore). */
  @minLength(1)
  @maxLength(1024)
  project_path?: string;

  /** Optional filename (e.g. power-review.html) under .agent_monkey/reports/ when saving inline html. */
  @minLength(1)
  @maxLength(120)
  file_name?: string;

  /** Persist inline html under <project_dir>/.agent_monkey/reports/ when project_path is provided (default true). */
  save_to_project?: boolean = true;

  /** Open or focus the embedded Altium WebView tab immediately (default true). */
  open_in_altium?: boolean = true;
}

/** Result of opening an HTML report in Altium's embedded WebView. */
@jsonSchema
@id("urn:agent-monkey:schema:open_webview_result:a0")
model OpenWebViewResult {
  type: "agent_monkey.webview_result";
  version: "a0";
  source: LiveSource;
  url: string;
  view_token?: string;
  title: string;
  saved_path?: string;
  opened_in_webview: boolean;
  warnings: string[];
}

/**
 * Serves a local HTML file (plus sibling CSS/JS/images in its folder) or an
 * inline HTML document over Agent Monkey's loopback server (/views/<token>/)
 * and opens it inside Altium Designer's center-pane WebView tab. When
 * project_path is provided with inline html, saves the file into the
 * gitignored <project_dir>/.agent_monkey/reports/ folder so it also appears
 * in the Agent Monkey GUI panel.
 */
@route("/api/v1/ops/open_webview")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op open_webview(@body input: OpenWebViewInput): OpenWebViewResult | ErrorResult;

/** Visual style overrides for canned Agent Monkey HTML reports. */
model ReportStyle {
  /** Base Monkey Kit theme: "amber" (default), "light", or "auto". */
  @maxLength(16)
  theme?: string = "amber";

  /** Preferred typography family: "sans" (default), "stroke", or "serif". */
  @maxLength(16)
  font?: string = "sans";

  /** Optional CSS hex accent color override (e.g. "#e89b2d" or "#2b7de9"). */
  @maxLength(32)
  accent_color?: string;

  /** Optional extra CSS appended inside the report's style block. */
  @maxLength(16384)
  custom_css?: string;
}

/** Summary KPI metric chip shown at the top of a canned report. */
model ReportKpi {
  @minLength(1)
  @maxLength(80)
  label: string;

  @minLength(1)
  @maxLength(80)
  value: string;

  /** Visual tone: "neutral" (default), "ok", "warn", "error", or "info". */
  @maxLength(16)
  tone?: string = "neutral";
}

/** One interactive finding row/card in a canned report with optional screenshot and live Altium cross-probe target. */
model ReportFinding {
  @maxLength(64)
  id?: string;

  /** Finding severity: "error", "warning", "info", or "ok". */
  @minLength(1)
  @maxLength(16)
  severity: string;

  @maxLength(80)
  category?: string;

  @minLength(1)
  @maxLength(200)
  title: string;

  @maxLength(4000)
  notes?: string;

  /** Optional Altium document path for live cross-probe buttons (show_objects, show_net, open_document). */
  @maxLength(1024)
  document_path?: string;

  /** Optional object IDs on document_path to select and zoom in Altium when clicked. */
  @maxItems(64)
  object_ids?: string[];

  /** Optional net name to highlight/probe in Altium when clicked. */
  @maxLength(200)
  net_name?: string;

  /** Optional local PNG/JPG/SVG screenshot path (for example from capture_view) to embed in the report. */
  @maxLength(1024)
  image_path?: string;

  @maxLength(240)
  image_caption?: string;
}

/** Additional structured section (prose, raw HTML block, or data table) in a canned report. */
model ReportSection {
  @minLength(1)
  @maxLength(160)
  heading: string;

  @maxLength(16384)
  text?: string;

  @maxLength(65536)
  html?: string;

  @maxItems(24)
  columns?: string[];

  @maxItems(500)
  rows?: string[][];
}

/** One board module node in a multiboard_system report. */
model ReportMultiboardModule {
  designator: string;
  title?: string;
  project_path?: string;
  shared_source_group?: string;
}

/** One physical inter-board connection edge in a multiboard_system report. */
model ReportMultiboardConnection {
  from_module: string;
  from_connector?: string;
  to_module: string;
  to_connector?: string;
  connection_kind?: string;
  label?: string;
}

/** One system-level net entry in a multiboard_system report showing cross-board aliases. */
model ReportSystemNet {
  system_net: string;
  board_aliases: string[];
  has_alias_mismatch?: boolean;
  repeated_board_fanout?: boolean;
  document_path?: string;
  object_ids?: string[];
  notes?: string;
}

/** Structured multi-board payload for template="multiboard_system". */
model MultiboardReportData {
  @maxItems(128)
  modules?: ReportMultiboardModule[];

  @maxItems(256)
  connections?: ReportMultiboardConnection[];

  @maxItems(1000)
  system_nets?: ReportSystemNet[];

  @maxItems(128)
  hazards?: string[];
}

/** Generates a canned interactive Monkey Kit HTML report with live CSRF-proof Altium cross-probing. */
@jsonSchema
@id("urn:agent-monkey:schema:open_report_input:a0")
model OpenReportInput {
  /** Report template preset: "design_review" (default), "multiboard_system", or "custom". */
  @maxLength(32)
  template?: string = "design_review";

  @minLength(1)
  @maxLength(160)
  title: string;

  @maxLength(300)
  subtitle?: string;

  @maxLength(8000)
  summary?: string;

  /** Optional open project path (.PrjPcb/.PrjMbd); defaults report storage to <project_dir>/.agent_monkey/reports/ (gitignored). */
  @maxLength(1024)
  project_path?: string;

  /** Optional report filename (e.g. drc-review.html) under .agent_monkey/reports/. */
  @maxLength(120)
  file_name?: string;

  /** Persist the generated HTML (and copied screenshots) under <project_dir>/.agent_monkey/reports/ when project_path is provided (default true). */
  save_to_project?: boolean = true;

  /** Open or focus the embedded Altium WebView tab immediately (default true). */
  open_in_altium?: boolean = true;

  style?: ReportStyle;

  @maxItems(16)
  kpis?: ReportKpi[];

  @maxItems(500)
  findings?: ReportFinding[];

  @maxItems(32)
  sections?: ReportSection[];

  multiboard?: MultiboardReportData;
}

/** Result of generating and opening a canned Agent Monkey HTML report. */
@jsonSchema
@id("urn:agent-monkey:schema:open_report_result:a0")
model OpenReportResult {
  type: "agent_monkey.report_result";
  version: "a0";
  source: LiveSource;
  template: string;
  title: string;
  url: string;
  view_token?: string;
  saved_path?: string;
  opened_in_webview: boolean;
  probe_enabled: boolean;
  warnings: string[];
}

/** One structured user response submitted from an interactive WebView page (form, GUI, or drawing canvas) via window.agentMonkey.submit(payload, eventName). */
model WebViewResponseItem {
  sequence: int32;
  response_id: string;
  event: string;
  submitted_at_utc: string;
  payload: unknown;
}

/** Input for get_webview_responses. */
@jsonSchema
@id("urn:agent-monkey:schema:get_webview_responses_input:a0")
model GetWebViewResponsesInput {
  /** View token returned by open_webview or open_report (also the segment after /views/ in url). */
  @minLength(1)
  @maxLength(64)
  view_token: string;

  /** Return only responses with sequence greater than this value (default 0 returns all buffered responses). */
  @minValue(0)
  since_sequence?: int32 = 0;

  /** Optional milliseconds to wait asynchronously (off the Altium UI thread) for a new response before returning (0..25000, default 0). */
  @minValue(0)
  @maxValue(25000)
  wait_ms?: int32 = 0;

  /** True to clear returned responses from the view buffer after reading (default false). */
  clear?: boolean = false;
}

/** Result of get_webview_responses. */
@jsonSchema
@id("urn:agent-monkey:schema:webview_responses_result:a0")
model WebViewResponsesResult {
  type: "agent_monkey.webview_responses";
  version: "a0";
  source: LiveSource;
  view_token: string;
  latest_sequence: int32;
  timed_out: boolean;
  responses: WebViewResponseItem[];
}

/**
 * Reads structured JSON responses submitted by a user from an interactive HTML
 * WebView (form, approval UI, parameter editor, or board-region drawing canvas)
 * via window.agentMonkey.submit(payload, eventName) / POST /views/<token>/submit.
 * Runs off Altium's UI thread so wait_ms long-polling never blocks Altium.
 */
@route("/api/v1/ops/get_webview_responses")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_webview_responses(@body input: GetWebViewResponsesInput): WebViewResponsesResult | ErrorResult;

/**
 * Generates an interactive, Monkey Kit-themed HTML report (design_review,
 * multiboard_system, or custom) with customizable styling, embedded
 * screenshots, and live CSRF-proof Altium cross-probe links (zooming parts,
 * highlighting nets, or opening documents directly from the report). Saves to
 * the gitignored <project_dir>/.agent_monkey/reports/ folder when project_path
 * is provided and opens inside Altium Designer's embedded WebView tab.
 */
@route("/api/v1/ops/open_report")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op open_report(@body input: OpenReportInput): OpenReportResult | ErrorResult;

/** Posts an agent status update, warning, or clickable report/object link to the Agent Monkey Messages panel. */
@jsonSchema
@id("urn:agent-monkey:schema:post_message_input:a0")
model PostMessageInput {
  /** Severity level: "info" (default), "success", "warning", or "error". */
  @maxLength(16)
  level?: string = "info";

  @minLength(1)
  @maxLength(140)
  title: string;

  @maxLength(4000)
  body?: string;

  /** Optional label identifying the agent or workflow posting this message. */
  @maxLength(64)
  source?: string;

  /** Optional local .html report path (clicking opens it inside Altium's WebView tab). */
  @maxLength(1024)
  report_path?: string;

  /** Optional Agent Monkey loopback report URL (/views/... or /docs/...). */
  @maxLength(1024)
  report_url?: string;

  /** Optional Altium document path for click-to-jump cross-probing from the Messages panel. */
  @maxLength(1024)
  document_path?: string;

  /** Optional object IDs on document_path to select and zoom when clicked. */
  @maxItems(64)
  object_ids?: string[];

  /** True to show/focus the Agent Monkey dockable panel in Altium (default false). */
  focus_panel?: boolean = false;
}

/** Result of posting a message to the Agent Monkey Messages panel. */
@jsonSchema
@id("urn:agent-monkey:schema:post_message_result:a0")
model PostMessageResult {
  type: "agent_monkey.post_message_result";
  version: "a0";
  id: string;
  timestamp_utc: string;
  level: string;
  title: string;
  panel_focused: boolean;
}

/**
 * Posts a timestamped message (info, success, warning, or error) to the Agent
 * Monkey GUI panel's Messages tab, optionally attaching a clickable report
 * link or schematic/PCB cross-probe target so the engineer can follow agent
 * progress and jump directly to findings.
 */
@route("/api/v1/ops/post_message")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op post_message(@body input: PostMessageInput): PostMessageResult | ErrorResult;

/** Area topic filter for Agent Monkey co-design tips & gotchas. */
union AgentGuideTopic {
  "all",
  "schematic",
  "pcb",
  "libraries",
  "rules",
  "multiboard",
  "visual",
  "altium_monkey",
  "safety",
}

/** Request for area-organized Altium co-design tips and tricks. */
@jsonSchema
@id("urn:agent-monkey:schema:agent_guide_input:a0")
model AgentGuideInput {
  /** Which co-design area to retrieve guidance for (defaults to "all"). */
  topic?: AgentGuideTopic = "all";
}

/** One area section of actionable agent tips. */
@jsonSchema
@id("urn:agent-monkey:schema:agent_guide_section:a0")
model AgentGuideSection {
  topic: string;
  title: string;
  tips: string[];
}

/** Actionable Altium co-design tips and gotchas organized by area. */
@jsonSchema
@id("urn:agent-monkey:schema:agent_guide_result:a0")
model AgentGuideResult {
  type: "agent_monkey.agent_guide";
  version: "a0";
  topic: string;
  docs_url: string;
  sections: AgentGuideSection[];
}

/**
 * Returns concise, area-organized Altium Designer co-design tips, gotchas, and
 * best practices for AI agents (schematic synthesis & Z-order, PCB routing &
 * component-relative coords, library & STEP footprint linking, rules/DRC,
 * Multi-Board poses, visual reports, safety/Undo, and when to pair live Agent
 * Monkey edits with the offline altium_monkey Python toolkit).
 */
@route("/api/v1/ops/get_agent_guide")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_agent_guide(@body input: AgentGuideInput): AgentGuideResult | ErrorResult;

// ---------------------------------------------------------------------------
// Project Creation & Explicit Document Saving
// ---------------------------------------------------------------------------

/** Project type supported by create_project. */
union ProjectCreateKind {
  "pcb_project",
  "multiboard_project",
}

/** Input to create a new Altium .PrjPcb or .PrjMbd project and open it. */
@jsonSchema
@id("urn:agent-monkey:schema:create_project_input:a0")
model CreateProjectInput {
  /** Absolute folder path where the new project file will be created (created if missing). */
  @minLength(1)
  @maxLength(1024)
  folder_path: string;

  /** Project file name, for example PowerStage.PrjPcb or SystemRack.PrjMbd. */
  @minLength(8)
  @maxLength(200)
  file_name: string;

  /** Project kind: pcb_project (.PrjPcb, default) or multiboard_project (.PrjMbd). */
  kind?: ProjectCreateKind = "pcb_project";

  /** True to validate everything without creating files or opening Altium projects. */
  dry_run?: boolean = false;
}

/** Result of create_project. */
@jsonSchema
@id("urn:agent-monkey:schema:create_project_result:a0")
model CreateProjectResult {
  type: "agent_monkey.create_project_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  kind: ProjectCreateKind;
  dry_run: boolean;
  warnings: string[];
}

/**
 * Creates a new Altium PCB project (.PrjPcb) or Multi-Board project (.PrjMbd)
 * on disk and opens/focuses it in Altium Designer. Refuses if the target file
 * already exists. Supports dry_run: true.
 */
@route("/api/v1/ops/create_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "create")
op create_project(@body input: CreateProjectInput): CreateProjectResult | ErrorResult;

/** Input to explicitly save one or more open Altium documents or a project. */
@jsonSchema
@id("urn:agent-monkey:schema:save_documents_input:a0")
model SaveDocumentsInput {
  /** Explicit absolute paths of open documents or projects to save. */
  @maxItems(200)
  document_paths?: string[];

  /** Optional open project path: saves all modified documents in that project. */
  @minLength(1)
  @maxLength(1024)
  project_path?: string;

  /** True to save all modified open projects (and their child documents) plus all modified Free Documents. Cannot be combined with document_paths or project_path. */
  all_open?: boolean = false;

  /** When project_path or all_open is given, also save the project file(s) themselves (default true). */
  include_project?: boolean = true;

  /** True to report which documents would be saved without writing anything to disk. */
  dry_run?: boolean = false;
}

/** Result of save_documents. */
@jsonSchema
@id("urn:agent-monkey:schema:save_documents_result:a0")
model SaveDocumentsResult {
  type: "agent_monkey.save_documents_result";
  version: "a0";
  source: LiveSource;
  saved: string[];
  skipped_unmodified: string[];
  dry_run: boolean;
  warnings: string[];
}

/**
 * Explicitly saves open, modified Altium design documents (and optionally their
 * project files) to disk without modal dialogs. Pass document_paths,
 * project_path, or all_open: true. Agent Monkey never auto-saves on edits.
 */
@route("/api/v1/ops/save_documents")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op save_documents(@body input: SaveDocumentsInput): SaveDocumentsResult | ErrorResult;

/** Input to close one open project or all open projects without modal prompts. */
@jsonSchema
@id("urn:agent-monkey:schema:close_project_input:a0")
model CloseProjectInput {
  /** Full path of an open project to close. Required unless all is true; cannot be combined with all: true. */
  @minLength(1)
  @maxLength(1024)
  project_path?: string;

  /** True to close every open project in the workspace (excluding Free Documents). */
  all?: boolean = false;

  /** Dirty-state policy: refuse (default, returns 409 listing dirty paths), save (saves before closing), or discard (clears modified flags and closes without saving). */
  unsaved_changes?: UnsavedChangesPolicy = "refuse";

  /** True to validate and return the planned closures without saving, discarding, or closing anything. */
  dry_run?: boolean = false;
}

/** Result of close_project. */
@jsonSchema
@id("urn:agent-monkey:schema:close_project_result:a0")
model CloseProjectResult {
  type: "agent_monkey.close_project_result";
  version: "a0";
  dry_run: boolean;
  closed_projects: string[];
  closed_documents: string[];
  saved_documents: string[];
  discarded_documents: string[];

  /** Focused project path remaining after closing, or empty string if none remain open. */
  focused_project_path: string;

  warnings: string[];
}

/**
 * Closes one open project (or all open projects) and its open child documents
 * non-modally. Pre-checks compilation state, closability, and unsaved edits
 * before mutating anything; defaults to unsaved_changes: "refuse" (409 listing
 * dirty paths). Supports dry_run: true.
 */
@route("/api/v1/ops/close_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op close_project(@body input: CloseProjectInput): CloseProjectResult | ErrorResult;

/** Input to close one or more open document tabs without closing their owning project. */
@jsonSchema
@id("urn:agent-monkey:schema:close_documents_input:a0")
model CloseDocumentsInput {
  /** Specific open document paths to close. Project files (.PrjPcb/.PrjMbd) must be closed via close_project. */
  @maxItems(256)
  document_paths?: string[];

  /** Close all open child documents of this open project while keeping the project open. */
  @minLength(1)
  @maxLength(1024)
  project_path?: string;

  /** True to close all open standalone Free Documents. */
  all_free_documents?: boolean = false;

  /** Dirty-state policy: refuse (default), save, or discard. */
  unsaved_changes?: UnsavedChangesPolicy = "refuse";

  /** True to validate and report planned actions without closing, saving, or discarding anything. */
  dry_run?: boolean = false;
}

/** Result of close_documents. */
@jsonSchema
@id("urn:agent-monkey:schema:close_documents_result:a0")
model CloseDocumentsResult {
  type: "agent_monkey.close_documents_result";
  version: "a0";
  dry_run: boolean;
  closed_documents: string[];
  already_closed: string[];
  saved_documents: string[];
  discarded_documents: string[];
  warnings: string[];
}

/**
 * Closes open document tabs non-modally by document_paths, project_path, and/or
 * all_free_documents. Refuses dirty documents by default (409 unsaved_documents)
 * unless unsaved_changes is "save" or "discard". Supports dry_run: true.
 */
@route("/api/v1/ops/close_documents")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op close_documents(@body input: CloseDocumentsInput): CloseDocumentsResult | ErrorResult;

/** Input to remove a source document from an open project without deleting the file on disk. */
@jsonSchema
@id("urn:agent-monkey:schema:remove_document_input:a0")
model RemoveDocumentInput {
  /** Full path of the open project. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Full path of the source document to detach from the project. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** True (default) to close the editor tab before detaching so the document does not leak into Free Documents. */
  close_if_open?: boolean = true;

  /** Dirty-state policy when the document is open and close_if_open is true: refuse (default), save, or discard. */
  unsaved_changes?: UnsavedChangesPolicy = "refuse";

  /** True to validate and return the planned receipt without mutating the project or closing tabs. */
  dry_run?: boolean = false;
}

/** Result of remove_document. */
@jsonSchema
@id("urn:agent-monkey:schema:remove_document_result:a0")
model RemoveDocumentResult {
  type: "agent_monkey.remove_document_result";
  version: "a0";
  dry_run: boolean;
  project_path: string;
  document_path: string;
  was_open: boolean;
  closed_document: boolean;
  saved_document: boolean;
  discarded_changes: boolean;
  project_modified: boolean;

  /** Always false: remove_document detaches the document from the project without deleting files on disk. */
  file_deleted_on_disk: boolean;

  warnings: string[];
}

/**
 * Removes a source document from an open project without deleting the file on
 * disk. Closes the editor tab first when close_if_open is true (default) so the
 * document does not leak into Free Documents. Leaves the project modified until
 * saved. Supports dry_run: true.
 */
@route("/api/v1/ops/remove_document")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op remove_document(@body input: RemoveDocumentInput): RemoveDocumentResult | ErrorResult;

/** Input to open a design document in an Altium editor tab. */
@jsonSchema
@id("urn:agent-monkey:schema:open_document_input:a0")
model OpenDocumentInput {
  /** Full path of an existing document on disk or already open in Altium. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** True (default) to focus the editor tab; false to open in the background without stealing focus. */
  focus?: boolean = true;

  /** Allow opening a closed 3D .MbaDoc assembly (default false to avoid heavy 3D STEP tessellation stalls). .IntLib is always refused. */
  allow_multiboard_assembly?: boolean = false;
}

/** Result of open_document. */
@jsonSchema
@id("urn:agent-monkey:schema:open_document_result:a0")
model OpenDocumentResult {
  type: "agent_monkey.open_document_result";
  version: "a0";
  document_path: string;
  kind: string;
  was_already_open: boolean;
  focused: boolean;
  state: DocumentState;

  /** Owning open project path, or empty string if opened as a Free Document. */
  project_path: string;
}

/**
 * Opens a design document in an Altium editor tab (or shows it if already open)
 * without modal prompts. Refuses .IntLib unconditionally and refuses closed
 * .MbaDoc assemblies unless allow_multiboard_assembly is true.
 */
@route("/api/v1/ops/open_document")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op open_document(@body input: OpenDocumentInput): OpenDocumentResult | ErrorResult;

/** One compilation violation returned by compile_project. */
model CompileViolationItem {
  level: string;
  code: string;
  description: string;
  document_path: string;
}

/** Input to compile an open project headlessly without popping the Messages panel. */
@jsonSchema
@id("urn:agent-monkey:schema:compile_project_input:a0")
model CompileProjectInput {
  /** Full path of the open project (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** True (default) for a full forced recompile without popping the Messages panel; false for smart incremental compile. */
  force?: boolean = true;

  /** True (default) to include compile violations in the response. */
  include_violations?: boolean = true;

  /** Maximum number of violations to return (default 200). */
  @minValue(0)
  @maxValue(2000)
  max_violations?: int32 = 200;
}

/** Result of compile_project. */
@jsonSchema
@id("urn:agent-monkey:schema:compile_project_result:a0")
model CompileProjectResult {
  type: "agent_monkey.compile_project_result";
  version: "a0";
  project_path: string;
  compiled: boolean;
  forced: boolean;
  seconds: float64;
  hierarchy_mode: string;
  logical_document_count: int32;
  physical_document_count: int32;
  flattened_available: boolean;
  flattened_component_count: int32;
  flattened_net_count: int32;
  violation_count: int32;
  error_count: int32;
  warning_count: int32;
  violations: CompileViolationItem[];
  violations_truncated: boolean;
  warnings: string[];
}

/**
 * Compiles an open single-board project (.PrjPcb) headlessly without modal
 * dialogs or stealing focus to the Messages panel, returning hierarchy counts
 * and optional compile violations.
 */
@route("/api/v1/ops/compile_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op compile_project(@body input: CompileProjectInput): CompileProjectResult | ErrorResult;

// ---------------------------------------------------------------------------
// Stock Installed Libraries, Read-Only A365 Cloud Libraries & Source Lookup
// ---------------------------------------------------------------------------

/** Metadata for one file-based Altium library (installed, project, or search path). */
model InstalledLibraryRecord {
  path: string;
  name: string;
  /** Canonical library kind: schlib, pcblib, intlib, dblib, svndblib, or unknown. */
  kind: string;
  guid?: string;
  activated: boolean;
  is_intlib: boolean;
  /** Scope where Altium discovered this library: installed, project, or available. */
  source_scope: string;
}

/** Input for list_installed_libraries. */
@jsonSchema
@id("urn:agent-monkey:schema:list_installed_libraries_input:a0")
model ListInstalledLibrariesInput {
  /** Optional open project path so project-scoped available libraries are included. */
  @maxLength(1024)
  project_path?: string;

  /** True (default) to also return all available libraries (installed + project + search paths). */
  include_available?: boolean = true;
}

/** Result of list_installed_libraries. */
@jsonSchema
@id("urn:agent-monkey:schema:installed_libraries_result:a0")
model InstalledLibrariesResult {
  type: "agent_monkey.installed_libraries";
  version: "a0";
  source: LiveSource;
  installed: InstalledLibraryRecord[];
  available: InstalledLibraryRecord[];
  warnings: string[];
}

/**
 * Lists Altium's installed file-based libraries (and optionally all available
 * project + search-path libraries) via IIntegratedLibraryManager and
 * ILibraryDataReader without opening any dialogs.
 */
@route("/api/v1/ops/list_installed_libraries")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op list_installed_libraries(@body input: ListInstalledLibrariesInput): InstalledLibrariesResult | ErrorResult;

/** Input for manage_installed_libraries. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_installed_libraries_input:a0")
model ManageInstalledLibrariesInput {
  /** Action: "install", "uninstall", "activate", or "deactivate". */
  @minLength(1)
  @maxLength(24)
  action: string;

  /** Absolute paths to .SchLib, .PcbLib, .IntLib, .DbLib, or .SvnDbLib files. */
  @minItems(1)
  @maxItems(64)
  library_paths: string[];

  /** True to validate paths and preview changes without mutating Altium's installed library list. */
  dry_run?: boolean = false;
}

/** Result of manage_installed_libraries. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_installed_libraries_result:a0")
model ManageInstalledLibrariesResult {
  type: "agent_monkey.manage_libraries_result";
  version: "a0";
  source: LiveSource;
  action: string;
  dry_run: boolean;
  changed: string[];
  skipped: string[];
  installed_count: int32;
  warnings: string[];
}

/**
 * Installs, uninstalls, activates, or deactivates file-based libraries in
 * Altium's global Installed Libraries list non-modally via
 * IIntegratedLibraryManager. Supports dry_run: true.
 */
@route("/api/v1/ops/manage_installed_libraries")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_installed_libraries(@body input: ManageInstalledLibrariesInput): ManageInstalledLibrariesResult | ErrorResult;

/** One component match returned by search_library_components. */
model LibraryComponentMatch {
  name: string;
  library_name: string;
  library_path: string;
  library_guid: string;
  symbol_name: string;
  symbol_path: string;
  is_intlib: boolean;
  models: string[];
  parameters: NameValue[];
}

/** Input for search_library_components. */
@jsonSchema
@id("urn:agent-monkey:schema:search_library_components_input:a0")
model SearchLibraryComponentsInput {
  /** Search substring matched against component name, symbol name, description, and parameters (empty matches all up to limit). */
  @maxLength(256)
  query: string;

  /** Optional list of specific installed/available library file paths to restrict the search. */
  @maxItems(64)
  library_paths?: string[];

  /** Optional open project path to include project-scoped libraries in search. */
  @maxLength(1024)
  project_path?: string;

  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;
}

/** Result of search_library_components. */
@jsonSchema
@id("urn:agent-monkey:schema:search_library_components_result:a0")
model SearchLibraryComponentsResult {
  type: "agent_monkey.library_search_result";
  version: "a0";
  source: LiveSource;
  query: string;
  total_matched: int32;
  returned: int32;
  truncated: boolean;
  components: LibraryComponentMatch[];
  warnings: string[];
}

/**
 * Searches components across Altium's stock installed and project file-based
 * libraries (.SchLib, .PcbLib, .IntLib, .DbLib, .SvnDbLib) non-modally via
 * ILibraryDataReader / IIntegratedLibraryManager.
 */
@route("/api/v1/ops/search_library_components")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op search_library_components(@body input: SearchLibraryComponentsInput): SearchLibraryComponentsResult | ErrorResult;

/** One configured Altium 365 / Managed Vault entry. */
model CloudVaultRecord {
  guid: string;
  description: string;
  host_name: string;
  service_url: string;
  enabled: boolean;
  connected: boolean;
  vault_type_id: string;
}

/** Result of list_cloud_libraries. */
@jsonSchema
@id("urn:agent-monkey:schema:cloud_libraries_result:a0")
model CloudLibrariesResult {
  type: "agent_monkey.cloud_libraries";
  version: "a0";
  source: LiveSource;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  user: string;
  vaults: CloudVaultRecord[];
  warnings: string[];
}

/**
 * Reports Altium 365 / Managed Vault sign-in state and installed cloud
 * workspaces strictly non-modally (never triggers login or workspace dialogs).
 * Degrades cleanly to connected=false, cached_only=true when offline or signed out.
 */
@route("/api/v1/ops/list_cloud_libraries")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op list_cloud_libraries(@body input: NoInput): CloudLibrariesResult | ErrorResult;

/** Parametric filter predicate for search_cloud_components. */
model CloudParameterFilter {
  /** Case-insensitive parameter name (e.g. "Manufacturer", "Package", "Resistance"). */
  @minLength(1)
  @maxLength(128)
  name: string;

  /** Exact case-insensitive value match. */
  @maxLength(256)
  equals?: string;

  /** Case-insensitive substring match. */
  @maxLength(256)
  contains?: string;
}

/** One component/item match from an Altium 365 / Managed Vault search. */
model CloudComponentMatch {
  guid: string;
  hrid: string;
  vault_guid: string;
  object_class: string;
  description: string;
  item_guid?: string;
  revision_guid?: string;
  revision_id?: string;
  lifecycle_state?: string;
  folder_guid?: string;
  parameters: NameValue[];
}

/** Input for search_cloud_components. */
@jsonSchema
@id("urn:agent-monkey:schema:search_cloud_components_input:a0")
model SearchCloudComponentsInput {
  /** Query string searched against connected Altium 365 / Managed Vault items. */
  @minLength(1)
  @maxLength(256)
  query: string;

  /** Optional specific vault GUID (defaults to the active connected Enterprise / A365 workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Zero-based result page index (default 0). */
  @minValue(0)
  @maxValue(1000)
  page_index?: int32 = 0;

  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;

  /** Optional folder GUID filter (restricts returned hits to this folder). */
  @maxLength(128)
  folder_guid?: string;

  /** Optional object-class filter: "all" (default), "item", "item_revision", or "folder". */
  @maxLength(32)
  object_class?: string = "all";

  /** Optional case-insensitive lifecycle state name filter (e.g. "Production", "Draft"). */
  @maxLength(128)
  lifecycle_state?: string;

  /** Optional parametric post-filters applied to returned vault items. */
  @maxItems(16)
  parameter_filters?: CloudParameterFilter[];

  /** Maximum parameters returned per hit (default 64, max 200). */
  @minValue(1)
  @maxValue(200)
  max_parameters?: int32 = 64;
}

/** Result of search_cloud_components. */
@jsonSchema
@id("urn:agent-monkey:schema:search_cloud_components_result:a0")
model SearchCloudComponentsResult {
  type: "agent_monkey.cloud_search_result";
  version: "a0";
  source: LiveSource;
  query: string;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  page_index?: int32;
  total_hits: int32;
  returned: int32;
  truncated: boolean;
  items: CloudComponentMatch[];
  warnings: string[];
}

/**
 * Performs a read-only, strictly non-modal search (edmsWait only, never
 * edmsShowDialog) against connected Altium 365 / Managed Vault libraries.
 * Returns connected=false, cached_only=true gracefully when signed out or offline.
 */
@route("/api/v1/ops/search_cloud_components")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op search_cloud_components(@body input: SearchCloudComponentsInput): SearchCloudComponentsResult | ErrorResult;

/** Input for resolve_component_source. */
@jsonSchema
@id("urn:agent-monkey:schema:resolve_component_source_input:a0")
model ResolveComponentSourceInput {
  /** Full path of an open schematic sheet (.SchDoc) or board (.PcbDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Component UniqueId (from query_objects) or designator (for example "U1" or "R12"). */
  @minLength(1)
  @maxLength(128)
  component_id: string;

  /** Which source(s) to resolve: "both" (default), "symbol", or "footprint". */
  @maxLength(16)
  target?: string = "both";

  /** Optional specific footprint model name override when a component has multiple footprint links. */
  @maxLength(256)
  footprint_name?: string;
}

/** Input for open_component_source. */
@jsonSchema
@id("urn:agent-monkey:schema:open_component_source_input:a0")
model OpenComponentSourceInput {
  /** Full path of an open schematic sheet (.SchDoc) or board (.PcbDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Component UniqueId (from query_objects) or designator (for example "U1" or "R12"). */
  @minLength(1)
  @maxLength(128)
  component_id: string;

  /** Which source library to open: "symbol" (default on .SchDoc), "footprint" (default on .PcbDoc), or "both". */
  @maxLength(16)
  target?: string;

  /** Optional specific footprint model name override. */
  @maxLength(256)
  footprint_name?: string;

  /** Optional absolute folder path to extract an .IntLib's sources into when the component comes from a compiled .IntLib (never opens .IntLib directly). */
  @maxLength(1024)
  extract_intlib_to?: string;
}

/** Resolved (and optionally opened) source symbol/footprint library metadata for a placed component. */
@jsonSchema
@id("urn:agent-monkey:schema:component_source_result:a0")
model ComponentSourceResult {
  type: "agent_monkey.component_source";
  version: "a0";
  source: LiveSource;
  document_path: string;
  component_id: string;
  designator: string;
  lib_reference: string;
  source_library: string;
  symbol_library_path: string;
  symbol_reference: string;
  /** Source kind: schlib, intlib, dblib, cloud, or not_found. */
  symbol_source_kind: string;
  symbol_editable: boolean;
  footprint_name: string;
  footprint_library_path: string;
  /** Source kind: pcblib, intlib, dblib, cloud, or not_found. */
  footprint_source_kind: string;
  footprint_editable: boolean;
  vault_guid?: string;
  item_guid?: string;
  revision_guid?: string;
  revision_hrid?: string;
  revision_state?: string;
  revision_status?: string;
  opened_paths: string[];
  extracted_paths: string[];
  warnings: string[];
}

/**
 * Resolves the source symbol (.SchLib) and/or footprint (.PcbLib) library path
 * for any placed component on a .SchDoc or .PcbDoc using Altium's
 * IIntegratedLibraryManager without opening any editor tabs or dialogs.
 */
@route("/api/v1/ops/resolve_component_source")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op resolve_component_source(@body input: ResolveComponentSourceInput): ComponentSourceResult | ErrorResult;

/**
 * Resolves and opens the source symbol (.SchLib) and/or footprint (.PcbLib)
 * library for a placed component in Altium and selects that symbol/footprint.
 * Safely refuses modal .IntLib opening (unless extract_intlib_to is explicitly provided).
 */
@route("/api/v1/ops/open_component_source")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op open_component_source(@body input: OpenComponentSourceInput): ComponentSourceResult | ErrorResult;

// ---------------------------------------------------------------------------
// Programmatic OutJobs (create_outjob & run_outjob)
// ---------------------------------------------------------------------------

/** Input for create_outjob. */
@jsonSchema
@id("urn:agent-monkey:schema:create_outjob_input:a0")
model CreateOutJobInput {
  /** Absolute path of the .OutJob file to create (must end in .OutJob). */
  @minLength(1)
  @maxLength(1024)
  file_path: string;

  /** Optional open project path (.PrjPcb) used to auto-discover .PcbDoc/.SchDoc documents and optionally attach the .OutJob. */
  @maxLength(1024)
  project_path?: string;

  /** Optional preset: "fab_pack" (gerber + nc_drill + pick_place + bom + step + schematic_pdf), "fabrication", "assembly", or "documentation". */
  @maxLength(32)
  preset?: string;

  /** Explicit output kinds to include: "gerber", "gerber_x2", "nc_drill", "odb", "ipc2581", "pick_place", "bom", "step", "schematic_pdf", "pcb_pdf". */
  @maxItems(24)
  outputs?: string[];

  /** Optional PCB document path (relative or filename; auto-discovered from project_path when omitted). */
  @maxLength(1024)
  pcb_document?: string;

  /** Optional schematic document path (defaults to "[Project Physical Documents]"). */
  @maxLength(1024)
  schematic_document?: string;

  /** Output folder configured inside the .OutJob (relative or absolute; defaults to "Outputs"). */
  @maxLength(512)
  output_dir?: string = "Outputs";

  /** Assembly variant name (defaults to "[No Variations]"). */
  @maxLength(128)
  variant_name?: string;

  /** Measurement units for Gerber/Drill/Pick-and-Place: "Imperial" or "Metric" (defaults to "Imperial" for Gerber/Drill, "Metric" for Pick-and-Place). */
  @maxLength(16)
  units?: string;

  /** True to overwrite an existing .OutJob file at file_path (default false). */
  overwrite?: boolean = false;

  /** True to attach the created .OutJob to project_path in Altium (default false). */
  add_to_project?: boolean = false;

  /** True to validate and preview configured outputs without writing the .OutJob file. */
  dry_run?: boolean = false;
}

/** Result of create_outjob. */
@jsonSchema
@id("urn:agent-monkey:schema:create_outjob_result:a0")
model CreateOutJobResult {
  type: "agent_monkey.create_outjob_result";
  version: "a0";
  source: LiveSource;
  file_path: string;
  outputs_configured: string[];
  added_to_project: boolean;
  dry_run: boolean;
  warnings: string[];
}

/**
 * Generates a clean, non-modal Altium .OutJob INI file with all viewer-open,
 * overwrite-prompt, and add-to-project flags disabled (OpenOutputs=0,
 * PromptOverwrite=0, OpenExported=False). Supports presets ("fab_pack",
 * "fabrication", "assembly", "documentation") or explicit output lists.
 */
@route("/api/v1/ops/create_outjob")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "create")
op create_outjob(@body input: CreateOutJobInput): CreateOutJobResult | ErrorResult;

/** One output generator execution status inside run_outjob. */
model OutJobRunItem {
  name: string;
  generator: string;
  category: string;
  succeeded: boolean;
  message: string;
}

/** One generated output file produced by run_outjob. */
model OutJobGeneratedFile {
  path: string;
  relative_path: string;
  bytes: int64;
}

/** Input for run_outjob. */
@jsonSchema
@id("urn:agent-monkey:schema:run_outjob_input:a0")
model RunOutJobInput {
  /** Absolute path of an open Altium project (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Absolute path of the .OutJob file to execute (never mutated; Agent Monkey stages a sanitized copy). */
  @minLength(1)
  @maxLength(1024)
  outjob_path: string;

  /** Absolute destination directory where generated files will be written (created if missing). */
  @minLength(1)
  @maxLength(1024)
  output_dir: string;

  /** Optional filter matching outputer names, generator names, or categories (case-insensitive substring). */
  @maxItems(32)
  outputs?: string[];

  /** Optional assembly variant name override applied to executed outputers. */
  @maxLength(128)
  variant_name?: string;

  /** True (default) to compile the project in memory before generating outputs. */
  compile_first?: boolean = true;

  /** True to list which outputs would run without generating any files. */
  dry_run?: boolean = false;
}

/** Result of run_outjob. */
@jsonSchema
@id("urn:agent-monkey:schema:run_outjob_result:a0")
model RunOutJobResult {
  type: "agent_monkey.run_outjob_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  outjob_path: string;
  output_dir: string;
  dry_run: boolean;
  executed: OutJobRunItem[];
  generated_files: OutJobGeneratedFile[];
  warnings: string[];
}

/**
 * Executes an Altium .OutJob non-modally via IWSM_OutputJobDocument / IOutputer
 * using a sanitized staged copy (forcing all OpenOutputs/PromptOverwrite/AddToProject
 * flags to 0 so CAMtastic, PDF viewers, and modal dialogs never pop) and returns
 * a manifest of every generated file.
 */
@route("/api/v1/ops/run_outjob")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op run_outjob(@body input: RunOutJobInput): RunOutJobResult | ErrorResult;

// ---------------------------------------------------------------------------
// Multi-Board System Oracle, Cross-Board Net Refactor & MBA Assembly Helpers
// ---------------------------------------------------------------------------

/** One board module in a compiled Multi-Board system (.MbsDoc / .PrjMbd). */
model MultiBoardSystemModule {
  designator: string;
  title: string;
  source_project_path: string;
  board_file_name: string;
  shared_source_group?: string;
  entry_count: int32;
}

/** One inter-board physical connection in a Multi-Board system. */
model MultiBoardSystemConnection {
  id: string;
  designator: string;
  connection_kind: string;
  from_module: string;
  from_entry: string;
  to_module: string;
  to_entry: string;
  pin_pair_count: int32;
}

/** One system-level connected net computed via Union-Find across child boards. */
model MultiBoardSystemNet {
  system_net: string;
  board_aliases: string[];
  module_endpoints: string[];
  has_alias_mismatch: boolean;
  repeated_board_fanout: boolean;
  notes: string;
}

/** One C0 shared-source group where multiple module instances reference one child .PrjPcb. */
model MultiBoardC0Group {
  group_id: string;
  source_project_path: string;
  modules: string[];
}

/** One .MbsDoc conflict (for example ISdPinNetNameConflict). */
model MultiBoardConflictRecord {
  id: string;
  kind: string;
  path: string;
  old_value: string;
  current_value: string;
  is_resolved: boolean;
}

/** One System ERC violation (eError_Sd*) from IErcPerformer. */
model MultiBoardErcViolation {
  severity: string;
  kind: string;
  description: string;
  document_path: string;
}

/** Input for get_multiboard_system. */
@jsonSchema
@id("urn:agent-monkey:schema:get_multiboard_system_input:a0")
model GetMultiBoardSystemInput {
  /** Absolute path of an open Multi-Board project (.PrjMbd). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** True (default) to run System ERC via late-bound WS_Interfaces.IErcPerformer when available on this Altium runtime. */
  run_system_erc?: boolean = true;

  /** True to also render and open the interactive multiboard_system WebView report under <project_dir>/.agent_monkey/reports/. */
  open_report?: boolean = false;

  /** Optional filename (for example system-netlist.html) when open_report=true. */
  @maxLength(120)
  report_file_name?: string;
}

/** Result of get_multiboard_system. */
@jsonSchema
@id("urn:agent-monkey:schema:multiboard_system_result:a0")
model MultiBoardSystemResult {
  type: "agent_monkey.multiboard_system";
  version: "a0";
  source: LiveSource;
  project_path: string;
  mbs_document_path: string;
  modules: MultiBoardSystemModule[];
  connections: MultiBoardSystemConnection[];
  system_nets: MultiBoardSystemNet[];
  c0_shared_groups: MultiBoardC0Group[];
  conflicts: MultiBoardConflictRecord[];
  system_erc: MultiBoardErcViolation[];
  hazards: string[];
  report_url?: string;
  report_saved_path?: string;
  warnings: string[];
}

/**
 * Compiles only the .MbsDoc schematic (never touching .MbaDoc 3D assemblies)
 * and reads a live Multi-Board System (.PrjMbd + .MbsDoc via pinned
 * Rt_SystemDesign.Interfaces.ISdDocument), computes cross-board Union-Find
 * system netlists with per-board alias diffs and C0 repeated-board fanout
 * hazards, runs System ERC when supported, and can optionally open the
 * interactive multiboard_system WebView report. For headless offline
 * Multi-Board compilation and inspection on saved files without opening Altium,
 * prefer `x3 compile <project.PrjMbd>` and `x3 inspect system-nets|mba` when
 * get_session.companion_tools.x3.available is true.
 */
@route("/api/v1/ops/get_multiboard_system")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_multiboard_system(@body input: GetMultiBoardSystemInput): MultiBoardSystemResult | ErrorResult;

/** One planned or applied schematic net-identifier edit from refactor_net. */
model RefactorNetEdit {
  project_path: string;
  document_path: string;
  object_id: string;
  kind: string;
  old_text: string;
  new_text: string;
  applied: boolean;
}

/** Input for refactor_net. */
@jsonSchema
@id("urn:agent-monkey:schema:refactor_net_input:a0")
model RefactorNetInput {
  /** Absolute path of an open .PrjMbd (cross-board) or .PrjPcb (single-board). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Existing net identifier name to rename (case-insensitive exact match). */
  @minLength(1)
  @maxLength(200)
  old_name: string;

  /** Replacement net identifier name. */
  @minLength(1)
  @maxLength(200)
  new_name: string;

  /** Optional subset of open child .PrjPcb paths when refactoring inside a .PrjMbd. */
  @maxItems(64)
  target_projects?: string[];

  /** Explicitly acknowledge and allow renaming a net on a C0 shared child board used by multiple modules (default false). */
  allow_c0_fanout?: boolean = false;

  /** Explicitly acknowledge and allow renaming even if new_name already exists on a targeted board (default false). */
  allow_net_collision?: boolean = false;

  /** True (default) to return the full per-sheet diff plan and hazard checks without mutating Altium memory. */
  dry_run?: boolean = true;
}

/** Result of refactor_net. */
@jsonSchema
@id("urn:agent-monkey:schema:refactor_net_result:a0")
model RefactorNetResult {
  type: "agent_monkey.refactor_net_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  old_name: string;
  new_name: string;
  dry_run: boolean;
  refused: boolean;
  hazards: string[];
  edits: RefactorNetEdit[];
  modified_documents: string[];
  warnings: string[];
}

/**
 * Safely renames a net across schematic sheets (net_label, port, sheet_entry,
 * off_sheet_connector, power_port, harness_entry, and hidden pin net names) on
 * one .PrjPcb or across child projects of a .PrjMbd. Enforces C0 repeated-board
 * fanout and target-net collision gates, defaults to dry_run: true, groups each
 * sheet into one Ctrl+Z Undo step, and never auto-saves.
 */
@route("/api/v1/ops/refactor_net")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op refactor_net(@body input: RefactorNetInput): RefactorNetResult | ErrorResult;

/** Input for manage_multiboard_assembly. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_multiboard_assembly_input:a0")
model ManageMultiBoardAssemblyInput {
  /** Absolute path of an open Multi-Board Assembly (.MbaDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Action: "update_all_parts", "update_part", "export_step", or "measure_clearance". */
  @minLength(1)
  @maxLength(32)
  action: string;

  /** Part name or id (for update_part and measure_clearance). */
  @maxLength(200)
  part_name?: string;

  /** Second part name or id (for measure_clearance). */
  @maxLength(200)
  part_name_b?: string;

  /** Absolute .step/.stp output file path (for export_step). */
  @maxLength(1024)
  output_path?: string;

  /** True to validate and preview without mutating the .MbaDoc or writing STEP files. */
  dry_run?: boolean = false;
}

/** Result of manage_multiboard_assembly. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_multiboard_assembly_result:a0")
model ManageMultiBoardAssemblyResult {
  type: "agent_monkey.mba_action_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  action: string;
  dry_run: boolean;
  part_count: int32;
  output_path?: string;
  clearance_mm?: float64;

  /** True when measure_clearance reached its 30-second UI-thread wall-clock budget and returned the best clearance measured so far. */
  truncated?: boolean;

  notes: string[];
  warnings: string[];
}

/**
 * Performs assembly-level actions on an ALREADY OPEN Multi-Board Assembly (.MbaDoc):
 * syncing child PCB updates (update_all_parts / update_part), exporting the full
 * 3D multi-board STEP assembly (export_step), or measuring 3D part-to-part
 * mechanical clearance in millimetres (measure_clearance, bounded by a 30-second
 * UI-thread wall-clock budget returning truncated: true if exceeded).
 * WARNING: Heavy 3D STEP/geometry rebuilds block Altium's UI thread for 30-120+ seconds
 * on large assemblies. Closed .MbaDoc files are never auto-opened (returns 409 mba_not_open).
 * For read-only .MbaDoc structure, pose, mate, and 3D cache inspection without opening Altium,
 * run headless `x3 inspect mba <file.MbaDoc|project.PrjMbd> --json`; use get_multiboard_system
 * on the .PrjMbd for live electrical multi-board review, and preview with dry_run: true first.
 */
@route("/api/v1/ops/manage_multiboard_assembly")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_multiboard_assembly(@body input: ManageMultiBoardAssemblyInput): ManageMultiBoardAssemblyResult | ErrorResult;

// ===========================================================================
// Schematic-to-PCB ECO Comparator (compare_sch_pcb)
// ===========================================================================

/** One component-level difference between compiled schematic and live PCB. */
model SchPcbComponentDiff {
  kind: string;
  designator: string;
  schematic_value?: string;
  pcb_value?: string;
  schematic_document?: string;
  pcb_object_id?: string;
  details: string;
}

/** One pin-to-net mismatch between compiled schematic and live PCB pad. */
model SchPcbPinNetDiff {
  designator: string;
  pin: string;
  schematic_net: string;
  pcb_net: string;
  pcb_pad_id?: string;
}

/** One PCB component whose designator matches the compiled schematic but whose ECO SourceUniqueId link is empty. */
model SchPcbUnlinkedComponent {
  designator: string;
  schematic_unique_id: string;
  pcb_object_id: string;
  schematic_document?: string;
  details: string;
}

/** Input for compare_sch_pcb. */
@jsonSchema
@id("urn:agent-monkey:schema:compare_sch_pcb_input:a0")
model CompareSchPcbInput {
  /** Absolute path of an open .PrjPcb project. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional absolute path of a specific .PcbDoc in the project (defaults to the project's first PCB document). */
  @maxLength(1024)
  pcb_path?: string;

  /** Optional assembly variant name (defaults to base design / active variant). */
  @maxLength(200)
  variant?: string;

  /** True to check pin-to-pad net assignments in addition to component/footprint/net presence (default true). */
  check_pins?: boolean = true;

  /** True to also check component comment/value text mismatches (default true). */
  check_comments?: boolean = true;

  /** True to render and open an interactive HTML diff report inside Altium's WebView tab (default false). */
  open_report?: boolean = false;
}

/** Result of compare_sch_pcb. */
@jsonSchema
@id("urn:agent-monkey:schema:compare_sch_pcb_result:a0")
model CompareSchPcbResult {
  type: "agent_monkey.sch_pcb_diff";
  version: "a0";
  source: LiveSource;
  project_path: string;
  pcb_path: string;
  variant: string;
  is_in_sync: boolean;
  schematic_component_count: int32;
  pcb_component_count: int32;
  schematic_net_count: int32;
  pcb_net_count: int32;
  component_diffs: SchPcbComponentDiff[];
  missing_nets_on_pcb: string[];
  extra_nets_on_pcb: string[];
  pin_net_diffs: SchPcbPinNetDiff[];
  /** PCB components whose designator matches the compiled schematic but whose SourceUniqueId link is blank. */
  unlinked_on_pcb?: SchPcbUnlinkedComponent[];
  report_url?: string;
  report_file_path?: string;
  warnings: string[];
}

/**
 * Performs a non-modal Schematic-to-PCB ECO comparison between the compiled
 * schematic and live PCB document: missing/extra components, footprint and
 * comment mismatches, broken or blank UniqueID links, missing/extra nets, and
 * pin-to-pad net mismatches. Never triggers Altium's modal ECO dialog.
 */
@route("/api/v1/ops/compare_sch_pcb")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op compare_sch_pcb(@body input: CompareSchPcbInput): CompareSchPcbResult | ErrorResult;

// ===========================================================================
// Headless Schematic-to-PCB ECO & Component Linking (update_pcb, link_components)
// ===========================================================================

/** Canonical ECO modification family token used by update_pcb receipts and filters. */
union EcoModificationKind {
  "add_component",
  "remove_component",
  "change_component_designator",
  "change_component_comment",
  "change_component_footprint",
  "change_component_parameter",
  "add_component_parameter",
  "remove_component_parameter",
  "add_net",
  "remove_net",
  "rename_net",
  "change_pad_net",
  "add_pin_to_net",
  "remove_pin_from_net",
  "add_component_class",
  "remove_component_class",
  "add_component_class_member",
  "remove_component_class_member",
  "add_net_class",
  "remove_net_class",
  "add_net_class_member",
  "remove_net_class_member",
  "add_diff_pair",
  "remove_diff_pair",
  "add_room",
  "remove_room",
  "modify_room",
  "add_rule",
  "remove_rule",
  "modify_rule",
  "other",
}

/** Input for headless Schematic-to-PCB ECO (update_pcb). */
@jsonSchema
@id("urn:agent-monkey:schema:update_pcb_input:a0")
model UpdatePcbInput {
  /** Absolute path of an open .PrjPcb project. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional absolute path of a specific .PcbDoc in the project (defaults to the project's first PCB document). */
  @maxLength(1024)
  pcb_path?: string;

  /** True to compile, generate, and validate ECO modifications without executing them on the PCB (default false). */
  dry_run?: boolean = false;

  /** True to keep room ECO modifications enabled; false disables room modifications (default false). */
  include_rooms?: boolean = false;

  /** True to link unlinked PCB components by unambiguous designator before running ECO; refused when dry_run is true (default false). */
  auto_link_by_designator?: boolean = false;

  /** True to proceed even when compiled schematic components still have '?' designators (default false). */
  allow_unannotated?: boolean = false;

  /** Canonical modification kinds to disable before validation and execution. */
  @maxItems(64)
  exclude_modification_kinds?: EcoModificationKind[];
}

/** Aggregate counts of enabled, disabled, and failed ECO modifications. */
model EcoSummary {
  added_components: int32;
  removed_components: int32;
  modified_components: int32;
  added_nets: int32;
  removed_nets: int32;
  modified_pad_nets: int32;
  added_classes: int32;
  modified_classes: int32;
  added_rooms: int32;
  modified_rooms: int32;
  added_rules: int32;
  modified_rules: int32;
  other_modifications: int32;
  disabled_count: int32;
  failed_count: int32;
}

/** One generated ECO modification and its validation/execution status. */
model EcoModification {
  index: int32;
  kind: EcoModificationKind;
  raw_kind?: string;
  verb: string;
  object_descriptor: string;
  details: string;
  enabled: boolean;
  status: "pending" | "ok" | "warning" | "error" | "skipped";
  error_message?: string;
}

/** Result of headless Schematic-to-PCB ECO (update_pcb). */
@jsonSchema
@id("urn:agent-monkey:schema:update_pcb_result:a0")
model UpdatePcbResult {
  type: "agent_monkey.update_pcb_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  pcb_path: string;
  dry_run: boolean;
  document_modified: boolean;
  compiled_schematic_ok: boolean;
  compiled_pcb_ok: boolean;
  auto_linked_count: int32;
  difference_count: int32;
  modification_count: int32;
  enabled_modification_count: int32;
  validated_ok: boolean;
  executed_ok: boolean;
  summary: EcoSummary;
  modifications: EcoModification[];
  warnings: string[];
  notes: string[];
}

/**
 * Runs Altium's Schematic-to-PCB Engineering Change Order (ECO) headlessly
 * without opening the modal ECO dialog: compiles schematic and PCB, generates
 * differences and modifications, applies optional filters, validates or
 * executes enabled changes in memory, and leaves the PCB unsaved.
 */
@route("/api/v1/ops/update_pcb")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op update_pcb(@body input: UpdatePcbInput): UpdatePcbResult | ErrorResult;

/** Explicit pairing of one compiled schematic component to one live PCB component. */
model ExplicitComponentLink {
  /** Compiled schematic component UniqueId (flattened DM_UniqueId). */
  @maxLength(128)
  sch_unique_id?: string;

  /** Compiled schematic component physical designator. */
  @maxLength(128)
  designator?: string;

  /** Live PCB component object id (GUID returned by query_objects). */
  @minLength(1)
  @maxLength(128)
  pcb_id: string;
}

/** Input for headless schematic-to-PCB component linking (link_components). */
@jsonSchema
@id("urn:agent-monkey:schema:link_components_input:a0")
model LinkComponentsInput {
  /** Absolute path of an open .PrjPcb project. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional absolute path of a specific .PcbDoc in the project (defaults to the project's first PCB document). */
  @maxLength(1024)
  pcb_path?: string;

  /** True to plan and report component links without mutating the PCB (default false). */
  dry_run?: boolean = false;

  /** True to match remaining unlinked components by unambiguous case-insensitive physical designator (default true). */
  match_by_designator?: boolean = true;

  /** True to allow replacing non-empty existing SourceUniqueId links (default false). */
  overwrite_existing_links?: boolean = false;

  /** Explicit component link overrides applied before automatic designator matching. */
  @maxItems(2000)
  explicit_links?: ExplicitComponentLink[];
}

/** One schematic-to-PCB component link planned or applied by link_components. */
model LinkedComponentEntry {
  designator: string;
  sch_unique_id: string;
  pcb_id: string;
  previous_source_unique_id: string;
  source_hierarchical_path: string;
  match_basis: "explicit" | "designator";
}

/** One designator that could not be auto-linked because multiple schematic or PCB components share it. */
model AmbiguousComponentLink {
  designator: string;
  schematic_unique_ids: string[];
  pcb_ids: string[];
  reason: string;
}

/** One compiled schematic component left unmatched by link_components. */
model UnmatchedSchematicComponent {
  designator: string;
  sch_unique_id: string;
  footprint?: string;
  schematic_document?: string;
}

/** One live PCB component left unmatched by link_components. */
model UnmatchedPcbComponent {
  designator: string;
  pcb_id: string;
  footprint?: string;
  source_unique_id?: string;
}

/** Result of headless schematic-to-PCB component linking (link_components). */
@jsonSchema
@id("urn:agent-monkey:schema:link_components_result:a0")
model LinkComponentsResult {
  type: "agent_monkey.link_components_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  pcb_path: string;
  dry_run: boolean;
  document_modified: boolean;
  linked: LinkedComponentEntry[];
  already_linked_count: int32;
  ambiguous: AmbiguousComponentLink[];
  unmatched_schematic: UnmatchedSchematicComponent[];
  unmatched_pcb: UnmatchedPcbComponent[];
  warnings: string[];
  notes: string[];
}

/**
 * Links compiled schematic components to existing PCB components in memory by
 * setting Altium's ECO link metadata (SourceUniqueId, SourceDesignator,
 * SourceHierarchicalPath, channel offset, and source library fields) in a
 * single Undo step without opening the modal Component Links dialog.
 */
@route("/api/v1/ops/link_components")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op link_components(@body input: LinkComponentsInput): LinkComponentsResult | ErrorResult;

// ===========================================================================
// Layer Stack, Controlled Impedance, Simbeor & LSM (get_layer_stack,
// evaluate_impedance, manage_layer_stack)
// ===========================================================================

/** Copper surface roughness model used by Altium's Simbeor field solver. */
alias RoughnessModel =
  | "NONE"
  | "MODIFIED_HAMMERSTAD"
  | "HURAY_SNOWBALL"
  | "MODIFIED_GROISS"
  | "HEMISPHERICAL"
  | "HURAY_BRACKEN";

/** Stackup copper surface roughness settings. */
model RoughnessSettings {
  `model`: RoughnessModel;
  surface_roughness_mm?: float64;
  roughness_factor_percent?: float64;
}

/** Global stackup electrical and thermal settings from Layer Stack Manager. */
model StackupElectricalSettings {
  copper_resistance?: float64;
  via_plating_thickness?: float64;
  ambient_temperature_c?: float64;
  temperature_rise_c?: float64;
  is_symmetric?: boolean;
  stackup_type?: string;
}

/** One rigid or flex substack within the PCB master layer stack. */
model SubStackInfo {
  id: string;
  name: string;
  is_flex: boolean;
  is_symmetric?: boolean;
  is_main?: boolean;
  top_signal_layer?: string;
  bottom_signal_layer?: string;
  layer_tokens?: string[];
  total_thickness?: float64;
}

/** One physical layer in the PCB master layer stack. */
model PhysicalStackLayer {
  index: int32;
  layer_id?: string;
  name: string;
  layer_token: string;
  kind: string;
  thickness: float64;
  z_top?: float64;
  z_bottom?: float64;
  material?: string;
  dielectric_type?: string;
  dielectric_constant?: float64;
  loss_tangent?: float64;
  pullback?: float64;
  solder_mask_expansion?: float64;
  copper_weight_oz?: float64;
  copper_orientation?: string;
  is_stiffener?: boolean;
  enabled?: boolean;
  used_by_primitives?: boolean;
  note?: string;
  comment?: string;
}

/** Per-layer calculated trace geometry and Simbeor electrical parameters for one impedance profile. */
model TraceImpedanceEntry {
  layer: string;
  sub_stack?: string;
  ref_top_layer?: string;
  ref_bottom_layer?: string;
  enabled: boolean;
  calculated_ohm: float64;
  error_percent: float64;
  trace_width: float64;
  diff_pair_gap?: float64;
  clearance_to_plane?: float64;
  etch_factor?: float64;
  use_solder_mask?: boolean;
  solder_mask_thickness_between_traces?: float64;
  solder_mask_thickness_on_top_of_traces?: float64;
  trace_width_locked?: boolean;
  diff_pair_gap_locked?: boolean;
  trace_min_width?: float64;
  trace_max_width?: float64;
  diff_pair_min_gap?: float64;
  diff_pair_max_gap?: float64;
  propagation_speed?: float64;
  tl_type_name?: string;
  calc_mode?: string;
  has_plating?: boolean;
  ze_ohm?: float64;
  zo_ohm?: float64;
  z_common_ohm?: float64;
  propagation_delay_ns_per_m?: float64;
  inductance_nh_per_m?: float64;
  capacitance_pf_per_m?: float64;
  calculation_error?: string;
}

/** One controlled impedance profile from the Layer Stack Manager. */
model ImpedanceProfileInfo {
  id: string;
  name: string;
  display_name: string;
  profile_type?: string;
  target_ohm: float64;
  tolerance_percent: float64;
  is_diff_pair: boolean;
  is_coplanar: boolean;
  traces: TraceImpedanceEntry[];
}

/** One PCB drill layer pair / via span (through-hole, blind, buried, microvia, or backdrill). */
model DrillPairInfo {
  id?: string;
  name?: string;
  description: string;
  start_layer: string;
  stop_layer: string;
  pair_type: string;
  via_type?: string;
  is_backdrill: boolean;
  is_microvia?: boolean;
  is_counter_hole?: boolean;
  is_symmetric?: boolean;
  substacks?: string[];
}

/** One PCB pin-pair / xSignal length and delay measurement. */
model PinPairInfo {
  name: string;
  total_length: float64;
  routed_length: float64;
  unrouted_length: float64;
  pin_package_length?: float64;
  delay_total_ps?: float64;
  node_count: int32;
  is_broken?: boolean;
  pins?: string[];
}

/** One entry from Altium's Material Library. */
model StackupMaterialInfo {
  id: string;
  name: string;
  category?: string;
  dielectric_constant?: float64;
  loss_tangent?: float64;
  thickness?: float64;
  properties?: Record<string>;
}

/** One built-in or workspace Layer Stack Manager template. */
model StackupTemplateInfo {
  name: string;
  category?: string;
  uri: string;
  is_default?: boolean;
  is_printed?: boolean;
  is_single_layer?: boolean;
}

/** Input for get_layer_stack. */
@jsonSchema
@id("urn:agent-monkey:schema:get_layer_stack_input:a0")
model GetLayerStackInput {
  /** Absolute path of an open PCB document (.PcbDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Length unit for thicknesses, trace widths, gaps, and pin-pair lengths ("mil", "mm", or "nm", default "mil"). */
  units?: LengthUnit = "mil";

  /** True to include controlled impedance profiles and per-layer trace calculations (default true). */
  include_impedance?: boolean = true;

  /** True to include drill layer pairs / via spans (default true). */
  include_drill_pairs?: boolean = true;

  /** True to include PCB pin-pairs / xSignal routed lengths and delays (default false). */
  include_pin_pairs?: boolean = false;

  /** True to enrich with Layer Stack Manager electrical settings, substacks, and RLGC/Ze/Zo/Tp parameters (default true). */
  include_lsm_details?: boolean = true;

  /** True to include Altium Material Library entries (default false). */
  include_materials?: boolean = false;

  /** Optional case-insensitive substring filter applied when include_materials is true. */
  @maxLength(128)
  material_filter?: string;

  /** True to include available Layer Stack Manager preset templates (default false). */
  include_templates?: boolean = false;
}

/** Result of get_layer_stack. */
@jsonSchema
@id("urn:agent-monkey:schema:layer_stack_result:a0")
model LayerStackResult {
  type: "agent_monkey.layer_stack";
  version: "a0";
  source: LiveSource;
  document_path: string;
  units: LengthUnit;
  stack_name: string;
  stack_style: string;
  is_flex: boolean;
  copper_layer_count: int32;
  total_thickness: float64;
  roughness?: RoughnessSettings;
  electrical_settings?: StackupElectricalSettings;
  substacks?: SubStackInfo[];
  layers: PhysicalStackLayer[];
  impedance_profiles: ImpedanceProfileInfo[];
  drill_pairs: DrillPairInfo[];
  pin_pairs: PinPairInfo[];
  materials?: StackupMaterialInfo[];
  templates?: StackupTemplateInfo[];
  warnings: string[];
}

/**
 * Inspects a live PCB's physical layer stackup (copper, dielectric, and solder mask
 * layers, roughness, electrical settings, substacks), controlled impedance profiles
 * with Simbeor RLGC/Ze/Zo/Tp electrical parameters, drill/via spans, xSignal
 * pin-pairs, and optional Altium Material Library / template catalogs.
 */
@route("/api/v1/ops/get_layer_stack")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_layer_stack(@body input: GetLayerStackInput): LayerStackResult | ErrorResult;

/** One physical layer for a standalone custom_stackup in evaluate_impedance (ordered top to bottom). */
model CustomStackupLayer {
  kind: "signal" | "plane" | "dielectric" | "solder_mask";
  @minLength(1)
  @maxLength(128)
  name: string;
  thickness: float64;
  dielectric_constant?: float64;
  loss_tangent?: float64;
  frequency_ghz?: float64;
  copper_orientation?: "ABOVE" | "BELOW";
}

/** Per-layer dielectric, thickness, or solder-mask override for what-if Simbeor evaluation. */
model StackupLayerOverride {
  /** 1-based physical stack index (preferred for dielectrics with duplicate names). */
  layer_index?: int32;
  /** Layer token, unique name, or LSM GUID (e.g., "TOP", "TOPSOLDER", "Core"). */
  @maxLength(128)
  layer?: string;
  thickness?: float64;
  dielectric_constant?: float64;
  loss_tangent?: float64;
  frequency_ghz?: float64;
}

/** One what-if sweep point in evaluate_impedance.batch_sweeps (supports multi-layer & split-plane sweeps in one call). */
model ImpedanceSweepPoint {
  @maxLength(128)
  label?: string;
  mode?: "forward" | "reverse_width" | "reverse_gap";
  @maxLength(128)
  layer?: string;
  @maxLength(128)
  ref_top_layer?: string;
  @maxLength(128)
  ref_bottom_layer?: string;
  is_diff_pair?: boolean;
  is_coplanar?: boolean;
  trace_width?: float64;
  diff_pair_gap?: float64;
  clearance_to_plane?: float64;
  target_ohm?: float64;
  etch_factor?: float64;
  use_solder_mask?: boolean;
  solder_mask_thickness_between_traces?: float64;
  solder_mask_thickness_on_top_of_traces?: float64;
  roughness?: RoughnessSettings;
  @maxItems(64)
  stackup_overrides?: StackupLayerOverride[];
}

/** Solved electromagnetic transmission-line parameters from Simbeor. */
model ImpedanceSolvedResult {
  trace_width: float64;
  diff_pair_gap?: float64;
  clearance_to_plane?: float64;
  etch_factor: float64;
  z_ohm: float64;
  z_diff_ohm?: float64;
  z_common_ohm?: float64;
  ze_ohm?: float64;
  zo_ohm?: float64;
  error_percent?: float64;
  propagation_delay_ns_per_m?: float64;
  propagation_speed_m_per_s?: float64;
  inductance_nh_per_m?: float64;
  capacitance_pf_per_m?: float64;
}

/** Result of one sweep point in evaluate_impedance.sweep_results. */
model ImpedanceSweepEntry {
  label?: string;
  supported: boolean;
  topology?: string;
  solved?: ImpedanceSolvedResult;
  error?: string;
}

/** Input for evaluate_impedance. */
@jsonSchema
@id("urn:agent-monkey:schema:evaluate_impedance_input:a0")
model EvaluateImpedanceInput {
  /** Solve mode: "forward" (geometry -> Z/RLGC/delay), "reverse_width" (target Z -> width), or "reverse_gap" (diff-pair target Z + fixed width -> gap). */
  mode?: "forward" | "reverse_width" | "reverse_gap" = "forward";

  /** Length unit for thicknesses, widths, gaps, and clearances ("mil", "mm", or "nm", default "mil"). */
  units?: LengthUnit = "mil";

  /** Absolute path of an open .PcbDoc whose stackup is evaluated (mutually exclusive with custom_stackup). */
  @maxLength(1024)
  document_path?: string;

  /** Optional substack name or GUID when document_path has multiple rigid-flex substacks. */
  @maxLength(128)
  sub_stack?: string;

  /** Standalone ordered top-to-bottom physical stackup (mutually exclusive with document_path). */
  @maxItems(256)
  custom_stackup?: CustomStackupLayer[];

  /** Signal layer token, name, LSM GUID, or 1-based physical index to evaluate. */
  @minLength(1)
  @maxLength(128)
  layer: string;

  /** Optional top reference copper layer (auto-inferred from nearest copper layer above if omitted). */
  @maxLength(128)
  ref_top_layer?: string;

  /** Optional bottom reference copper layer (auto-inferred from nearest copper layer below if omitted). */
  @maxLength(128)
  ref_bottom_layer?: string;

  /** True for edge-coupled differential pair, false for single-ended (default false). */
  is_diff_pair?: boolean = false;

  /** True for coplanar waveguide with adjacent copper pour clearance (default false). */
  is_coplanar?: boolean = false;

  /** Trace width in requested units (required for forward and reverse_gap). */
  trace_width?: float64;

  /** Edge-to-edge differential pair gap in requested units (required for diff-pair forward and reverse_width). */
  diff_pair_gap?: float64;

  /** Coplanar trace-to-plane clearance in requested units (required when is_coplanar is true). */
  clearance_to_plane?: float64;

  /** Target single-ended or differential impedance in ohms (required for reverse_width / reverse_gap; optional for forward error_percent). */
  target_ohm?: float64;

  /** IPC etch factor (height/undercut); omitted or 0 means rectangular vertical walls. */
  etch_factor?: float64;

  /** Override conformal solder mask coating on outer layers (defaults to true when solder mask exists). */
  use_solder_mask?: boolean;

  /** Conformal solder mask thickness between traces in requested units (Simbeor CoatedHeight1). */
  solder_mask_thickness_between_traces?: float64;

  /** Conformal solder mask thickness on top of traces in requested units (Simbeor CoatedHeight2). */
  solder_mask_thickness_on_top_of_traces?: float64;

  /** Optional copper roughness model override (defaults to board stackup roughness or NONE). */
  roughness?: RoughnessSettings;

  /** Optional dielectric evaluation frequency in GHz (default 1.0 GHz). */
  frequency_ghz?: float64;

  /** Optional per-layer thickness, Dk, Df, or frequency overrides for sensitivity analysis. */
  @maxItems(256)
  stackup_overrides?: StackupLayerOverride[];

  /** Optional batch of up to 64 what-if sweep points evaluated in one call. */
  @maxItems(64)
  batch_sweeps?: ImpedanceSweepPoint[];

  /** Optional absolute .sls file path to export a native Simbeor solution project. */
  @maxLength(1024)
  export_simbeor_solution_path?: string;
}

/** Result of evaluate_impedance. */
@jsonSchema
@id("urn:agent-monkey:schema:evaluate_impedance_result:a0")
model EvaluateImpedanceResult {
  type: "agent_monkey.impedance_evaluation";
  version: "a0";
  source: LiveSource;
  document_path?: string;
  units: LengthUnit;
  mode: "forward" | "reverse_width" | "reverse_gap";
  supported: boolean;
  topology: string;
  solved?: ImpedanceSolvedResult;
  effective_stackup: PhysicalStackLayer[];
  effective_roughness: RoughnessSettings;
  sweep_results?: ImpedanceSweepEntry[];
  exported_solution_path?: string;
  warnings: string[];
}

/**
 * Runs Altium's built-in Simbeor 2D field solver read-only without modifying the
 * PCB. Supports forward Z/Ze/Zo/Zcom/RLGC/delay evaluation, reverse width or
 * differential gap synthesis, per-layer dielectric/solder-mask overrides,
 * standalone custom stackups, batch parameter sweeps, and optional .sls export.
 */
@route("/api/v1/ops/evaluate_impedance")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op evaluate_impedance(@body input: EvaluateImpedanceInput): EvaluateImpedanceResult | ErrorResult;

/** Input for manage_layer_stack. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_layer_stack_input:a0")
model ManageLayerStackInput {
  /** Action to execute against Altium's Layer Stack Manager and live PCB stackup. */
  action:
    | "export_stackup"
    | "render_diagram"
    | "list_materials"
    | "list_templates"
    | "update_stackup_settings"
    | "load_stackup"
    | "add_layer"
    | "update_layer"
    | "move_layer"
    | "delete_layer"
    | "add_substack"
    | "update_substack"
    | "delete_substack"
    | "create_impedance_profile"
    | "update_impedance_profile"
    | "delete_impedance_profile"
    | "update_trace_impedance"
    | "compute_impedance"
    | "create_via_span"
    | "update_via_span"
    | "delete_via_span"
    | "create_pin_pair"
    | "delete_pin_pair";

  /** Absolute path of an open .PcbDoc (required for all board actions; optional for list_materials/list_templates). */
  @maxLength(1024)
  document_path?: string;

  /** Length unit for thicknesses, widths, gaps, clearances, and pin-pair lengths ("mil", "mm", or "nm", default "mil"). */
  units?: LengthUnit = "mil";

  /** When true, validate inputs and preview the planned mutation without modifying the PCB. */
  dry_run?: boolean = false;

  /** Optional substack name or GUID for multi-substack rigid-flex boards. */
  @maxLength(128)
  sub_stack?: string;

  /** Format for export_stackup ("stackup", "xml", "xml_ext", "csv", "xlsx", or "simbeor"). */
  export_format?: "stackup" | "xml" | "xml_ext" | "csv" | "xlsx" | "simbeor";

  /** Destination file path for export_stackup or render_diagram. */
  @maxLength(1024)
  output_path?: string;

  /** Source .stackup/.xml file path for load_stackup (mutually exclusive with A365 cloud template_hrid / item_revision_guid). */
  @maxLength(1024)
  file_path?: string;

  /** Optional Altium 365 vault GUID for load_stackup from a workspace stackup template (defaults to active connected workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Altium 365 stackup template item revision GUID for load_stackup. */
  @maxLength(128)
  item_revision_guid?: string;

  /** Altium 365 stackup template item or revision HRID for load_stackup. */
  @maxLength(256)
  template_hrid?: string;

  /** For export_stackup: true to return serialized text inline (defaults to true when output_path is omitted, false when output_path is given). */
  include_content?: boolean;

  /** For render_diagram: "transmission_line" (cross-section) or "board_stackup" (full board stack diagram). */
  diagram_kind?: "transmission_line" | "board_stackup";

  /** Diagram width in pixels (64..2048, default 640 for transmission_line). */
  @minValue(64)
  @maxValue(2048)
  width?: int32;

  /** Diagram height in pixels (64..2048, default 420 for transmission_line / 600 for board_stackup). */
  @minValue(64)
  @maxValue(2048)
  height?: int32;

  /** For render_diagram: include base64 PNG in HTTP response and native MCP image content block (default true). */
  include_base64?: boolean = true;

  /** Case-insensitive substring filter for list_materials. */
  @maxLength(128)
  material_filter?: string;

  /** Copper roughness settings for update_stackup_settings. */
  roughness?: RoughnessSettings;
  copper_resistance?: float64;
  via_plating_thickness?: float64;
  ambient_temperature_c?: float64;
  temperature_rise_c?: float64;
  make_symmetric?:
    | "MIRROR_TOP_HALF_DOWN"
    | "MIRROR_BOTTOM_HALF_UP"
    | "MIRROR_ALL_DOWN"
    | "MIRROR_ALL_UP";

  /** Target layer token, unique name, or LSM GUID. */
  @maxLength(128)
  layer?: string;

  /** 1-based physical stack index (preferred when addressing dielectrics with duplicate names). */
  layer_index?: int32;

  /** Layer kind for add_layer. */
  layer_type?:
    | "SIGNAL"
    | "PLANE"
    | "CORE"
    | "PREPREG"
    | "DIELECTRIC"
    | "SOLDER_MASK"
    | "OVERLAY"
    | "COVERLAY"
    | "ADHESIVE"
    | "STIFFENER";

  /** Anchor layer token/name/GUID for add_layer or move_layer. */
  @maxLength(128)
  ref_layer?: string;

  /** 1-based anchor physical stack index for add_layer or move_layer. */
  ref_layer_index?: int32;

  /** Insert/move before ref_layer when true, after ref_layer when false (default false). */
  insert_before?: boolean = false;

  /** Layer, profile, substack, via-span, or pin-pair name. */
  @maxLength(128)
  name?: string;

  /** Material display name for layer edits. */
  @maxLength(128)
  material?: string;

  /** Altium Material Library entity GUID to bind to a layer via EditLayerMaterialProperty. */
  @maxLength(64)
  material_id?: string;

  thickness?: float64;
  dielectric_constant?: float64;
  loss_tangent?: float64;
  pullback?: float64;
  coverlay_expansion?: float64;
  copper_weight_oz?: float64;
  copper_orientation?: "ABOVE" | "BELOW";
  enabled?: boolean;
  @maxLength(512)
  note?: string;
  @maxLength(512)
  comment?: string;

  /** Substack settings for add_substack / update_substack. */
  is_flex?: boolean;
  is_symmetric?: boolean;
  @maxLength(128)
  ref_sub_stack?: string;

  /** Target impedance profile ID or name. */
  @maxLength(128)
  profile?: string;
  profile_type?: "SINGLE" | "DIFFERENTIAL" | "SINGLE_COPLANAR" | "DIFFERENTIAL_COPLANAR";
  target_ohm?: float64;
  tolerance_percent?: float64;

  /** Trace configuration fields for update_trace_impedance. */
  @maxLength(128)
  ref_top_layer?: string;
  @maxLength(128)
  ref_bottom_layer?: string;
  calc_mode?: "MANUAL" | "TRACE_WIDTH" | "TRACE_CLEARANCE" | "IMPEDANCE";
  trace_width?: float64;
  diff_pair_gap?: float64;
  clearance_to_plane?: float64;
  etch_factor?: float64;
  use_solder_mask?: boolean;
  solder_mask_thickness_between_traces?: float64;
  solder_mask_thickness_on_top_of_traces?: float64;
  has_plating?: boolean;

  /** Via span / backdrill fields. */
  @maxLength(128)
  via_span?: string;
  via_type?: "THRU" | "BLIND" | "BURIED" | "STACKED_MICROVIA" | "SKIP_MICROVIA" | "BACKDRILL";
  @maxLength(128)
  start_layer?: string;
  @maxLength(128)
  stop_layer?: string;

  /** Pin-pair / xSignal fields for create_pin_pair / delete_pin_pair. */
  @maxLength(128)
  pin_pair?: string;
  /** Pad/pin descriptors (e.g., ["U1-1", "U2-4"]) for create_pin_pair. */
  @maxItems(64)
  pins?: string[];
}

/** Result of manage_layer_stack. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_layer_stack_result:a0")
model ManageLayerStackResult {
  type: "agent_monkey.layer_stack_manage_result";
  version: "a0";
  source: LiveSource;
  document_path?: string;
  action: string;
  units: LengthUnit;
  dry_run: boolean;
  applied: boolean;
  document_modified: boolean;
  layer?: PhysicalStackLayer;
  substack?: SubStackInfo;
  profile?: ImpedanceProfileInfo;
  profiles?: ImpedanceProfileInfo[];
  via_span?: DrillPairInfo;
  pin_pair?: PinPairInfo;
  roughness?: RoughnessSettings;
  electrical_settings?: StackupElectricalSettings;
  materials?: StackupMaterialInfo[];
  templates?: StackupTemplateInfo[];
  output_path?: string;
  content?: string;
  mime_type?: "image/png";
  image_base64?: string;
  image_width?: int32;
  image_height?: int32;
  image_bytes?: int32;
  notes: string[];
  warnings: string[];
}

/**
 * Manages a live PCB's Layer Stack Manager stackup, controlled impedance profiles,
 * Simbeor recalculation, via spans/backdrills, xSignal pin-pairs, material/template
 * catalogs, .stackup/XML/CSV/XLSX/Simbeor exports, and cross-section/stackup PNG
 * diagrams (returning native MCP image blocks). Mutating actions support dry_run,
 * leave the PCB unsaved, and note that LSM stackup edits sit outside Altium PCB:Undo.
 */
@route("/api/v1/ops/manage_layer_stack")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_layer_stack(@body input: ManageLayerStackInput): ManageLayerStackResult | ErrorResult;

// ===========================================================================
// Live BOM & ActiveBOM Supply Chain Inspection (get_bom)
// ===========================================================================

/** One supplier / manufacturer part choice attached to a BOM line item. */
model BomPartChoice {
  rank: int32;
  manufacturer: string;
  mpn: string;
  supplier: string;
  supplier_part_no: string;
  unit_price?: float64;
  currency?: string;
  available_quantity?: int32;
  lifecycle_status?: string;
}

/** One grouped or ungrouped BOM line item. */
model BomLineItem {
  line_number: int32;
  quantity: int32;
  designators: string[];
  comment: string;
  description: string;
  footprint: string;
  lib_reference: string;
  manufacturer?: string;
  mpn?: string;
  supplier?: string;
  supplier_part_no?: string;
  fitted: boolean;
  variant_state: string;
  parameters?: Record<string>;
  part_choices?: BomPartChoice[];
}

/** Input for get_bom. */
@jsonSchema
@id("urn:agent-monkey:schema:get_bom_input:a0")
model GetBomInput {
  /** Absolute path of an open .PrjPcb project. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional assembly variant name (defaults to base design / active variant). */
  @maxLength(200)
  variant?: string;

  /** True to group identical parts into consolidated BOM lines (default true); false for one line per designator. */
  grouped?: boolean = true;

  /** True to include Not Fitted / DNP components in the output (default false). */
  include_not_fitted?: boolean = false;

  /** True to query Altium's ActiveBOM / BOM manager supplier part choices when available (default true). */
  include_supplier_data?: boolean = true;

  /** Optional extra schematic component parameter names to include per row. */
  @maxItems(32)
  parameters?: string[];

  /** True to render and open an interactive HTML BOM report inside Altium's WebView tab (default false). */
  open_report?: boolean = false;
}

/** Result of get_bom. */
@jsonSchema
@id("urn:agent-monkey:schema:bom_result:a0")
model BomResult {
  type: "agent_monkey.bom";
  version: "a0";
  source: LiveSource;
  bom_engine: string;
  project_path: string;
  variant: string;
  grouped: boolean;
  line_count: int32;
  total_fitted_parts: int32;
  not_fitted_parts: int32;
  missing_mpn_lines: int32;
  items: BomLineItem[];
  report_url?: string;
  report_file_path?: string;
  warnings: string[];
}

/**
 * Extracts a live Bill of Materials from an open project with variant support
 * (FITTED, NOT_FITTED/DNP, ALTERNATE), grouping, MPN/footprint/parameter fields,
 * and live ActiveBOM supplier part choices (pricing, stock, lifecycle) when
 * available. Optionally opens an interactive HTML BOM report with cross-probing.
 */
@route("/api/v1/ops/get_bom")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_bom(@body input: GetBomInput): BomResult | ErrorResult;

// ===========================================================================
// Low-Token Project Orientation Summary (get_project_summary)
// ===========================================================================

/** Compact PCB snapshot included in get_project_summary when a PCB is open. */
model PcbSummarySnapshot {
  pcb_path: string;
  units: LengthUnit;
  board_width: float64;
  board_height: float64;
  copper_layer_count: int32;
  component_count: int32;
  net_count: int32;
  impedance_profile_count: int32;
  drill_pair_count: int32;
}

/** Input for get_project_summary. */
@jsonSchema
@id("urn:agent-monkey:schema:get_project_summary_input:a0")
model GetProjectSummaryInput {
  /** Absolute path of an open Altium project (.PrjPcb, .PrjMbd, or .PrjHar). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional length unit for PCB dimensions ("mil" or "mm", default "mm"). */
  units?: LengthUnit = "mm";
}

/** Result of get_project_summary. */
@jsonSchema
@id("urn:agent-monkey:schema:project_summary_result:a0")
model ProjectSummaryResult {
  type: "agent_monkey.project_summary";
  version: "a0";
  source: LiveSource;
  project_path: string;
  project_kind: string;
  active_variant: string;
  variants: string[];
  document_counts: Record<int32>;
  schematic_sheets: string[];
  component_count: int32;
  component_prefix_counts: Record<int32>;
  net_count: int32;
  power_rails: string[];
  ground_rails: string[];
  differential_pair_count: int32;
  net_classes: string[];
  available_parameters: string[];
  pcb?: PcbSummarySnapshot;
  warnings: string[];
}

/**
 * Returns a compact, low-token orientation summary of an open project: document
 * hierarchy, variants, component counts by designator prefix, net count, power
 * and ground rails, net classes, available parameter names, and an open PCB
 * snapshot. Ideal first call before querying large designs.
 */
@route("/api/v1/ops/get_project_summary")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_project_summary(@body input: GetProjectSummaryInput): ProjectSummaryResult | ErrorResult;

// ===========================================================================
// A365 Collaboration Comments (manage_comments)
// ===========================================================================

/** Structured document/object/coordinate anchor for an A365 comment thread. */
model CommentAnchor {
  @maxLength(1024)
  document_path?: string;

  @maxLength(256)
  document_name?: string;

  @maxLength(128)
  object_id?: string;

  @maxLength(128)
  designator?: string;

  x?: float64;
  y?: float64;
  area_x1?: float64;
  area_y1?: float64;
  area_x2?: float64;
  area_y2?: float64;

  @maxLength(16)
  units?: string;
}

/** One reply inside an A365 collaboration comment thread. */
model CommentEntry {
  id: string;
  author: string;
  author_guid?: string;
  text: string;
  created_at: string;
}

/** One A365 collaboration comment thread on a project or document. */
model CommentThreadInfo {
  thread_id: string;
  entity_id: string;
  status: string;
  created_by: string;
  created_by_guid?: string;
  created_at: string;
  modified_at: string;
  data: string;
  anchor?: CommentAnchor;
  comments: CommentEntry[];
}

/** Input for manage_comments. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_comments_input:a0")
model ManageCommentsInput {
  /** Absolute path of an open Altium project managed in an Altium 365 workspace. */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Action: "list", "create_thread", "add_reply", "edit_comment", "delete_comment", "resolve", "reopen", or "delete_thread". */
  @minLength(1)
  @maxLength(32)
  action: string;

  /** Thread ID (required for add_reply, resolve, reopen, delete_thread). */
  @maxLength(128)
  thread_id?: string;

  /** Comment ID (required for edit_comment and delete_comment). */
  @maxLength(128)
  comment_id?: string;

  /** Comment text (required for create_thread, add_reply, edit_comment). */
  @maxLength(4000)
  text?: string;

  /** Optional thread metadata / target payload string (used by create_thread). */
  @maxLength(4000)
  thread_data?: string;

  /** Optional structured document/object/coordinate anchor (encoded into thread_data on create_thread). */
  anchor?: CommentAnchor;

  /** Optional status filter for action="list": "all" (default), "open", or "resolved". */
  @maxLength(16)
  status_filter?: string = "all";

  /** True to validate without posting or modifying comments (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_comments. */
@jsonSchema
@id("urn:agent-monkey:schema:comments_result:a0")
model CommentsResult {
  type: "agent_monkey.comments_result";
  version: "a0";
  source: LiveSource;
  project_path: string;
  action: string;
  managed_project_guid: string;
  dry_run: boolean;
  thread_count: int32;
  threads: CommentThreadInfo[];
  affected_thread_id?: string;
  affected_comment_id?: string;
  warnings: string[];
}

/**
 * Lists, creates, replies to, edits, deletes, resolves, or reopens Altium 365
 * collaboration comment threads (with optional structured anchors and status
 * filtering) on a workspace-managed project using Altium's native
 * IEDMS_CommentsService (non-modal). Gracefully reports when a project is local
 * or A365 is disconnected.
 */
@route("/api/v1/ops/manage_comments")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_comments(@body input: ManageCommentsInput): CommentsResult | ErrorResult;

// ===========================================================================
// Harness Design Inspection (get_harness)
// ===========================================================================

/** One wire inside a Harness Wiring Diagram (.HarDoc). */
model HarnessWireInfo {
  id: string;
  designator: string;
  comment: string;
  primary_color: string;
  secondary_color: string;
  tertiary_color: string;
  end1_object_id: string;
  end2_object_id: string;
  connected_cables: string[];
  connected_splices: string[];
  connected_shields: string[];
}

/** One cable inside a Harness Wiring Diagram (.HarDoc). */
model HarnessCableInfo {
  id: string;
  designator: string;
  comment: string;
  connected_wires: string[];
}

/** One splice inside a Harness Wiring Diagram (.HarDoc). */
model HarnessSpliceInfo {
  id: string;
  designator: string;
  connected_wires: string[];
}

/** One harness bundle inside a Harness Layout Drawing (.LdrDoc). */
model HarnessBundleInfo {
  id: string;
  designator: string;
  comment: string;
  length: float64;
  drawn_length: float64;
  manual_length: boolean;
  end1_connection_point_id: string;
  end2_connection_point_id: string;
}

/** One harness connector / component inside a Harness document. */
model HarnessComponentInfo {
  id: string;
  designator: string;
  comment: string;
  lib_reference: string;
  kind: string;
}

/** Input for get_harness. */
@jsonSchema
@id("urn:agent-monkey:schema:get_harness_input:a0")
model GetHarnessInput {
  /** Absolute path of an open Harness Wiring Diagram (.HarDoc) or Harness Layout Drawing (.LdrDoc). */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /** Length unit for bundle lengths ("mm" or "mil", default "mm"). */
  units?: LengthUnit = "mm";
}

/** Result of get_harness. */
@jsonSchema
@id("urn:agent-monkey:schema:harness_result:a0")
model HarnessResult {
  type: "agent_monkey.harness";
  version: "a0";
  source: LiveSource;
  document_path: string;
  document_kind: string;
  units: LengthUnit;
  components: HarnessComponentInfo[];
  wires: HarnessWireInfo[];
  cables: HarnessCableInfo[];
  splices: HarnessSpliceInfo[];
  bundles: HarnessBundleInfo[];
  warnings: string[];
}

/**
 * Inspects an open Altium Harness Wiring Diagram (.HarDoc) or Harness Layout
 * Drawing (.LdrDoc): connectors, wires (colors, endpoints, attached cables/
 * splices/shields), cables, splices, and layout bundles with drawn/manual lengths.
 */
@route("/api/v1/ops/get_harness")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_harness(@body input: GetHarnessInput): HarnessResult | ErrorResult;

// ===========================================================================
// Altium Preferences & Settings (get_preferences / update_preferences)
// ===========================================================================

/** Scope for get_preferences. */
union PreferencesScope {
  "summary",
  "servers",
  "server",
  "internal",
  "typed",
}

/** Domain filter for get_preferences with scope "typed". */
union PreferencesTypedDomain {
  "all",
  "system",
  "workspace",
  "schematic",
  "pcb",
  "board",
}

/** Scalar value type for Altium preference entries. */
union PreferenceValueType {
  "bool",
  "int",
  "double",
  "string",
}

/** Scope for update_preferences. */
union UpdatePreferencesScope {
  "server",
  "internal",
}

/** How update_preferences applied changes to the live Altium session. */
union PreferencesApplyStatus {
  "applied_live",
  "restart_required",
  "dry_run",
}

/** Scalar preference value accepted on writes, expect checks, and typed snapshots. */
union PreferenceScalar {
  boolean,
  float64,
  string,
}

/** Metadata about one Altium preference server root. */
model PreferenceServerInfo {
  name: string;
  exists: boolean;
  read_only: boolean;

  /** True when reading or writing this server is blocked for security (for example AltiumPortal or LicenseManager). */
  blocked: boolean;

  /** Number of top-level sections discovered under this server, or 0 when absent/blocked. */
  @minValue(0)
  section_count: int32;
}

/** One key/value entry inside a server preference section. */
model PreferenceKeyValue {
  section: string;
  key: string;
  value: string;

  /** True when the live value was replaced with "[REDACTED]" by the secret denylist. */
  redacted: boolean;
}

/** One Advanced Settings / Internal Option entry from IClient.GetInternalOptions(). */
model InternalOptionInfo {
  name: string;
  option_type: string;
  value: string;
  default_value: string;
  is_modified: boolean;
  visible: boolean;
  description: string;
  redacted: boolean;
}

/** Strongly-typed domain preference snapshots from live Altium SDK objects. */
model TypedPreferencesSnapshot {
  system?: Record<PreferenceScalar>;
  workspace?: Record<PreferenceScalar>;
  schematic?: Record<PreferenceScalar>;
  pcb?: Record<PreferenceScalar>;
  board?: Record<PreferenceScalar>;
}

/** Input for get_preferences. */
@jsonSchema
@id("urn:agent-monkey:schema:get_preferences_input:a0")
model GetPreferencesInput {
  /**
   * Inspection scope:
   * - summary (default): low-token orientation snapshot (UI theme, servers list, key Workspace/Schematic/PCB settings, internal options count);
   * - servers: list loaded and well-known preference servers with exists/read_only/section_count;
   * - server: inspect a specific preference server via IOptionsManager (lists sections if section is omitted, or reads entries if section is provided);
   * - internal: read Altium Advanced Settings / Internal Options (IClient.GetInternalOptions);
   * - typed: strongly-typed domain dump (system, workspace, schematic, pcb, board).
   */
  scope?: PreferencesScope = "summary";

  /** Preference server root name for scope "server" (for example "Client", "SCH", "PCB", "AdvPCB", "WorkspaceManager"). */
  @maxLength(128)
  server?: string;

  /** Section name under server for scope "server". Omit to enumerate sections. */
  @maxLength(256)
  section?: string;

  /** Optional specific key names to read when scope is "server" and section is provided. */
  @maxItems(200)
  keys?: string[];

  /** When true with scope "server", reads via IOptionsManager.GetGlobalOptionsReader(server). */
  global?: boolean = false;

  /** Case-insensitive substring filter applied to section names, key names, or internal option names/descriptions. */
  @maxLength(256)
  filter?: string;

  /** When true with scope "internal", returns only options whose current value differs from default. */
  modified_only?: boolean = false;

  /** Maximum number of sections, entries, or internal options returned (default 200 for server, 100 for internal; max 500). */
  @minValue(1)
  @maxValue(500)
  limit?: int32;

  /** Domain filter for scope "typed" ("all", "system", "workspace", "schematic", "pcb", or "board"; default "all"). */
  domain?: PreferencesTypedDomain = "all";

  /** Optional absolute path of an open .PcbDoc for scope "typed" domain "board" (defaults to the active PCB board). */
  @maxLength(1024)
  board_path?: string;
}

/** Result of get_preferences. */
@jsonSchema
@id("urn:agent-monkey:schema:preferences_result:a0")
model PreferencesResult {
  type: "agent_monkey.preferences";
  version: "a0";
  source: LiveSource;
  scope: PreferencesScope;

  /** Currently rendered Altium Designer UI theme ("dark" or "light"). */
  ui_theme?: UiTheme;

  /** Exact HRID of the currently rendered Altium UI theme. */
  ui_theme_name?: string;

  /** Selected UI theme HRID when a theme change is pending an Altium restart. */
  ui_theme_pending_name?: string;

  /** Server name inspected when scope is "server". */
  server?: string;

  /** Section name inspected when scope is "server" and section was provided. */
  section?: string;

  /** Whether global options reader was used when scope is "server". */
  global?: boolean;

  /** Whether preferences for the requested server are read-only / managed. */
  read_only?: boolean;

  /** Preference servers inventory (populated for scope "servers" and "summary"). */
  servers?: PreferenceServerInfo[];

  /** Section names under the requested server (populated for scope "server" when section is omitted). */
  sections?: string[];

  /** Key/value entries under the requested server section (populated for scope "server" when section is provided). */
  entries?: PreferenceKeyValue[];

  /** Total registered Altium internal/advanced options count (populated for scope "summary" and "internal"). */
  @minValue(0)
  internal_options_count?: int32;

  /** True when Altium beta features are enabled (populated for scope "summary" and "internal"). */
  beta_features_enabled?: boolean;

  /** Matching Altium internal/advanced options (populated for scope "internal"). */
  internal_options?: InternalOptionInfo[];

  /** Total matching items before limit truncation. */
  @minValue(0)
  total_matched?: int32;

  /** True when the returned list was truncated by limit. */
  truncated?: boolean;

  /** Strongly-typed preference snapshots (populated for scope "typed" and key settings for "summary"). */
  typed?: TypedPreferencesSnapshot;

  warnings: string[];
}

/**
 * Reads Altium Designer preferences, UI theme, generic server options
 * (IOptionsManager), Advanced Settings / Internal Options
 * (IClient.GetInternalOptions), and strongly-typed System / Workspace /
 * Schematic / PCB / active-board preference snapshots. Sensitive servers and
 * secret/credential/token/license keys are redacted or blocked automatically.
 */
@route("/api/v1/ops/get_preferences")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_preferences(@body input: GetPreferencesInput): PreferencesResult | ErrorResult;

/** One preference entry to update in update_preferences. */
model PreferenceUpdateEntry {
  /** Preference server name (required when scope is "server"). */
  @maxLength(128)
  server?: string;

  /** Preference section name (required when scope is "server"). */
  @maxLength(256)
  section?: string;

  /** Key name (or internal option name when scope is "internal"). */
  @minLength(1)
  @maxLength(256)
  key: string;

  /** Value type written to Altium ("bool", "int", "double", or "string"). */
  type: PreferenceValueType;

  /** New value to write. */
  value: PreferenceScalar;

  /** Optional optimistic precondition: every expect check in the batch must match live values before any entry is written. */
  expect?: PreferenceScalar;
}

/** Input for update_preferences. */
@jsonSchema
@id("urn:agent-monkey:schema:update_preferences_input:a0")
model UpdatePreferencesInput {
  /** Target store: "server" (IOptionsWriter) or "internal" (IInternalOptions). */
  scope: UpdatePreferencesScope;

  /** Non-empty batch of preference updates. Validated atomically before mutating anything. */
  @minItems(1)
  @maxItems(100)
  entries: PreferenceUpdateEntry[];

  /** When true, validates guardrails, read-only status, and expect preconditions without writing (default false). */
  dry_run?: boolean = false;

  /** When true (default) and dry_run is false, reloads affected server options and broadcasts preference-changed notifications. */
  apply_live?: boolean = true;

  /**
   * Optional absolute file path for a pre-change backup snapshot. Paths ending
   * in .dxpprf use Altium's native SavePreferencesToFile on Altium 26.1+ (falling
   * back to an INI snapshot on AD25); other extensions write a pre-change INI
   * snapshot via IOptionsManager.GetOptionsWriter_ForIniFile.
   */
  @maxLength(1024)
  backup_path?: string;
}

/** Recorded before/after state for one entry in update_preferences, enabling 1-call rollback. */
model PreferencePreviousValue {
  server?: string;
  section?: string;
  key: string;
  type: PreferenceValueType;
  existed: boolean;
  previous_value: string;
  new_value: string;
  changed: boolean;
  restart_required: boolean;
}

/** Result of update_preferences. */
@jsonSchema
@id("urn:agent-monkey:schema:update_preferences_result:a0")
model UpdatePreferencesResult {
  type: "agent_monkey.preferences_update";
  version: "a0";
  source: LiveSource;
  scope: UpdatePreferencesScope;
  dry_run: boolean;
  apply_status: PreferencesApplyStatus;

  @minValue(0)
  changed_count: int32;

  /** Path of the backup snapshot written before mutation, when backup_path was provided. */
  backup_path?: string;

  /** Pre-change and post-change values for every entry so callers can roll back in one call. */
  previous_values: PreferencePreviousValue[];

  warnings: string[];
}

/**
 * Safely updates Altium Designer server preferences (IOptionsWriter) or
 * Advanced Settings / Internal Options (IInternalOptions). Hard-blocks writes
 * to sensitive/security servers and secret/credential/license/access keys,
 * respects ArePreferencesReadOnly, validates all optimistic expect
 * preconditions atomically before mutating, supports dry_run and optional
 * pre-change backup snapshots, returns previous_values for 1-call rollback,
 * and reloads/notifies affected Altium servers.
 */
@route("/api/v1/ops/update_preferences")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op update_preferences(@body input: UpdatePreferencesInput): UpdatePreferencesResult | ErrorResult;

// ---------------------------------------------------------------------------
// PCB Routing Context & Non-Modal Routing Assist
// ---------------------------------------------------------------------------

/** Primitive pair to trace via Altium's live connectivity graph. */
model ConnectivityPathQuery {
  @minLength(1)
  @maxLength(128)
  from_id: string;

  @minLength(1)
  @maxLength(128)
  to_id: string;
}

/** Shortest routed path result from IPCB_ConnectivityGraph. */
model ConnectivityPathResult {
  supported: boolean;
  found: boolean;
  primitive_ids: string[];
  length?: float64;
  note?: string;
}

/** One PCB differential pair with live P/N lengths, signed skew, and matching rule bounds (widths/gaps read from the TOP layer). */
model RoutingDiffPair {
  id: string;
  name: string;
  positive_net: string;
  negative_net: string;
  positive_net_found: boolean;
  negative_net_found: boolean;
  positive_length: float64;
  negative_length: float64;
  /** Signed length difference: positive_length - negative_length (positive means P is longer). */
  length_delta: float64;
  /** Absolute length difference: |positive_length - negative_length|. */
  abs_length_delta: float64;
  pair_average_length: float64;
  matching_rule_name?: string;
  min_gap?: float64;
  preferred_gap?: float64;
  max_gap?: float64;
  min_width?: float64;
  preferred_width?: float64;
  max_width?: float64;
  max_uncoupled_length?: float64;
}

/** Per-net routing lengths, net classes, and primitive counts. */
model RoutingNetInfo {
  id: string;
  name: string;
  in_diff_pair: boolean;
  diff_pair_name?: string;
  net_classes: string[];
  routed_length: float64;
  signal_length: float64;
  manhattan_length: float64;
  estimated_length: float64;
  target_length?: float64;
  unrouted_count: int32;
  /** Count of free copper signal-layer tracks and arcs on this net (excludes keepouts and footprint graphics). */
  track_count: int32;
  via_count: int32;
  pad_count: int32;
}

/**
 * Compact summary of an enabled PCB routing rule (rule_kind uses uppercase tokens
 * such as CLEARANCE, WIDTH, ROUTING_VIA_STYLE, DIFFERENTIAL_PAIRS_ROUTING,
 * MATCHED_LENGTHS, MAX_MIN_LENGTH). Per-layer width/gap bounds read from the TOP
 * layer; delay-unit matched/min-max length rules omit length-unit tolerance/min/max fields.
 */
@jsonSchema
@id("urn:agent-monkey:schema:routing_rule_summary:a0")
model RoutingRuleSummary {
  id: string;
  name: string;
  rule_kind: string;
  priority: int32;
  scope1: string;
  scope2: string;
  net_scope: string;
  summary: string;
  clearance?: float64;
  min_width?: float64;
  preferred_width?: float64;
  max_width?: float64;
  min_gap?: float64;
  preferred_gap?: float64;
  max_gap?: float64;
  max_uncoupled_length?: float64;
  min_hole?: float64;
  preferred_hole?: float64;
  max_hole?: float64;
  min_diameter?: float64;
  preferred_diameter?: float64;
  max_diameter?: float64;
  tolerance?: float64;
  min_length?: float64;
  max_length?: float64;
}

/** Enabled routing-relevant PCB design rules grouped by rule family. */
model RoutingRulesContext {
  clearance: RoutingRuleSummary[];
  width: RoutingRuleSummary[];
  routing_via_style: RoutingRuleSummary[];
  differential_pairs_routing: RoutingRuleSummary[];
  matched_lengths: RoutingRuleSummary[];
  max_min_length: RoutingRuleSummary[];
}

/** Input for get_routing_context. */
@jsonSchema
@id("urn:agent-monkey:schema:get_routing_context_input:a0")
model GetRoutingContextInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  units?: LengthUnit = "mil";

  /** Optional filter: net names to include (case-insensitive). Unknown names add warnings[] rather than failing. When combined with diff_pairs, nets[] includes the union of both filters; when given alone, diff_pairs[] also narrows to pairs touching these nets. */
  @maxItems(200)
  nets?: string[];

  /** Optional filter: differential pair names to include (case-insensitive); also includes those pairs' P/N nets in nets[]. Unknown names add warnings[]. */
  @maxItems(100)
  diff_pairs?: string[];

  /** When true, only nets belonging to a differential pair are returned in nets[]. */
  diff_pairs_only?: boolean = false;

  /** When true, only nets with unrouted_count > 0 are returned in nets[]. */
  unrouted_only?: boolean = false;

  /** When true (default), includes enabled routing rule summaries (clearance, width, via, diff-pair, matched/min-max length). */
  include_rules?: boolean = true;

  /** Optional primitive-id pair to trace through Altium's live connectivity graph. */
  connectivity_path?: ConnectivityPathQuery;

  /** When true (default), calls ConnectivelyValidateNets() before reading lengths and unrouted counts. */
  refresh?: boolean = true;

  /** Maximum number of nets returned in nets[] (default 200). */
  @minValue(1)
  @maxValue(2000)
  limit?: int32 = 200;
}

/** Result of get_routing_context. */
@jsonSchema
@id("urn:agent-monkey:schema:routing_context_result:a0")
model RoutingContextResult {
  type: "agent_monkey.routing_context";
  version: "a0";
  source: LiveSource;
  document_path: string;
  units: LengthUnit;
  total_nets: int32;
  returned_nets: int32;
  total_diff_pairs: int32;
  total_unrouted_connections: int32;
  truncated: boolean;
  diff_pairs: RoutingDiffPair[];
  nets: RoutingNetInfo[];
  rules?: RoutingRulesContext;
  connectivity_path?: ConnectivityPathResult;
  warnings: string[];
}

/**
 * Reads live PCB routing context on an open .PcbDoc: differential pairs with
 * signed P/N skew and rule bounds, per-net routed/signal/Manhattan lengths,
 * net classes, unrouted counts, enabled routing rules, and an optional
 * connectivity-graph shortest path. Pair with get_unrouted for airwire
 * endpoints and get_layer_stack(include_pin_pairs: true) for xSignal delays.
 */
@route("/api/v1/ops/get_routing_context")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_routing_context(@body input: GetRoutingContextInput): RoutingContextResult | ErrorResult;

/** Non-modal, target-scoped PCB routing assist actions. */
@jsonSchema
@id("urn:agent-monkey:schema:route_assist_action:a0")
union RouteAssistAction {
  "unroute",
  "gloss",
  "retrace",
}

/** Routing metrics snapshot scoped to resolved_nets before or after route_assist. */
@jsonSchema
@id("urn:agent-monkey:schema:route_assist_snapshot:a0")
model RouteAssistSnapshot {
  track_count: int32;
  arc_count: int32;
  via_count: int32;
  unrouted_count: int32;
  total_routed_length: float64;
}

/** Input for route_assist. */
@jsonSchema
@id("urn:agent-monkey:schema:route_assist_input:a0")
model RouteAssistInput {
  /** Full path of a .PcbDoc of an open project or open editor. */
  @minLength(1)
  @maxLength(1024)
  document_path: string;

  /**
   * Action to run on the resolved target scope:
   * - "unroute": removes unlocked free tracks, arcs, and (when include_vias is true) vias in one Ctrl+Z Undo step.
   * - "gloss": runs Altium's native PCB:Gloss (Track=True) on unlocked free tracks/arcs to hug obstacles and smooth corners.
   * - "retrace": runs Altium's native PCB:Retrace (Track=True) on unlocked free tracks/arcs to re-apply width/diff-pair gap rules and shove neighbors.
   */
  action: RouteAssistAction;

  units?: LengthUnit = "mil";

  /** Net names to target (case-insensitive). At least one target scope is required. */
  @maxItems(200)
  nets?: string[];

  /** Differential pair names to target (expanded to both positive and negative nets). */
  @maxItems(100)
  diff_pairs?: string[];

  /** Component designators whose connected nets/tracks should be targeted. */
  @maxItems(200)
  components?: string[];

  /** Explicit free track, arc, or via IDs (from query_objects) to target. */
  @maxItems(500)
  object_ids?: string[];

  /** Optional layer filter (e.g. ["TOP", "MID1"]). Only matching layers are targeted. */
  @maxItems(64)
  layers?: string[];

  /** When true, targets the board's current selection (mutually exclusive with nets/diff_pairs/components/object_ids). */
  use_current_selection?: boolean = false;

  /** Applies to action="unroute": when true (default), removes unlocked free vias alongside tracks and arcs. */
  include_vias?: boolean = true;

  /** When true, resolves targets and returns before metrics without modifying the board. */
  dry_run?: boolean = false;
}

/** Result of route_assist. */
@jsonSchema
@id("urn:agent-monkey:schema:route_assist_result:a0")
model RouteAssistResult {
  type: "agent_monkey.route_assist_result";
  version: "a0";
  source: LiveSource;
  document_path: string;
  action: RouteAssistAction;
  dry_run: boolean;
  document_modified: boolean;
  units: LengthUnit;
  resolved_nets: string[];
  matched_primitive_count: int32;
  skipped_locked_count: int32;
  command_invoked: string;
  before: RouteAssistSnapshot;
  after: RouteAssistSnapshot;
  notes: string[];
  warnings: string[];
}

/**
 * Runs a target-scoped, non-modal PCB routing assist operation (unroute, gloss,
 * or retrace) on unlocked free copper signal-layer routing on an open .PcbDoc.
 * Never touches pads, keepouts, non-copper graphics, or locked primitives;
 * supports dry_run: true preview and reports before/after counts and routed
 * length. unroute runs in one Ctrl+Z Undo step; gloss and retrace invoke
 * Altium's native PCB commands with Altium's own per-command Undo step.
 * Errors: 400 no_routed_tracks (gloss/retrace with dry_run: false when 0 unlocked
 * copper tracks/arcs match), 404 net_not_found / diff_pair_not_found /
 * component_not_found / object_not_found, 409 board_read_only /
 * interactive_process_active / document_not_active.
 */
@route("/api/v1/ops/route_assist")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op route_assist(@body input: RouteAssistInput): RouteAssistResult | ErrorResult;

// ===========================================================================
// Altium 365 Deep Inspection, Download & Workspace Browser (Slice A)
// ===========================================================================

/** One revision of a managed Altium 365 / Vault item. */
model CloudItemRevisionInfo {
  revision_guid: string;
  item_guid: string;
  hrid: string;
  revision_id: string;
  name: string;
  description: string;
  comment: string;
  lifecycle_state_guid: string;
  lifecycle_state: string;
  content_type_guid: string;
  folder_guid: string;
  release_date: string;
  created_by: string;
  created_at: string;
  modified_by: string;
  modified_at: string;
  is_active: boolean;
}

/** One parent/child revision link (e.g. Component -> Symbol, Footprint, 3D, or Sim model). */
model CloudItemLinkInfo {
  guid: string;
  relation: string;
  link_type_guid: string;
  parent_revision_guid: string;
  child_revision_guid: string;
  child_vault_guid: string;
  hrid: string;
  data: string;
}

/** One released data file attached to an Altium 365 item revision. */
model CloudDataFileInfo {
  guid: string;
  hrid: string;
  location: string;
  folder_hrid: string;
  kind: string;
  hash: string;
}

/** One lifecycle state-change audit entry for an item revision. */
model CloudLifecycleChangeInfo {
  guid: string;
  state_after_guid: string;
  state_after: string;
  transition_guid: string;
  note: string;
  created_by: string;
  created_at: string;
}

/** One tag assigned to an Altium 365 item. */
model CloudTagInfo {
  guid: string;
  tag_guid: string;
  hrid: string;
}

/** One node in an item revision's BOM hierarchy. */
model CloudBomNodeInfo {
  depth: int32;
  vault_guid: string;
  item_guid: string;
  revision_guid: string;
  hrid: string;
  description: string;
  lifecycle_state: string;
}

/** One parent item/revision referencing a cloud item (Where-Used). */
model CloudWhereUsedInfo {
  item_guid: string;
  revision_guid: string;
  hrid: string;
  description: string;
  folder_guid: string;
  content_type_guid: string;
  lifecycle_state: string;
}

/** Input for get_cloud_item. */
@jsonSchema
@id("urn:agent-monkey:schema:get_cloud_item_input:a0")
model GetCloudItemInput {
  /** Optional vault GUID (defaults to active connected Enterprise / A365 workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Item GUID (supply at least one of item_guid, revision_guid, or hrid). */
  @maxLength(128)
  item_guid?: string;

  /** Specific item revision GUID. */
  @maxLength(128)
  revision_guid?: string;

  /** Item or item-revision HRID (e.g. "CMP-00123" or "CMP-00123-1"). */
  @maxLength(256)
  hrid?: string;

  include_all_revisions?: boolean = true;
  include_links?: boolean = true;
  include_files?: boolean = true;
  include_state_history?: boolean = true;
  include_tags?: boolean = true;
  include_bom_hierarchy?: boolean = false;

  @minValue(1)
  @maxValue(8)
  bom_max_levels?: int32 = 4;

  include_where_used?: boolean = false;

  @minValue(1)
  @maxValue(200)
  where_used_limit?: int32 = 50;
}

/** Result of get_cloud_item. */
@jsonSchema
@id("urn:agent-monkey:schema:cloud_item_result:a0")
model CloudItemResult {
  type: "agent_monkey.cloud_item";
  version: "a0";
  source: LiveSource;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  vault_guid: string;
  item_guid: string;
  hrid: string;
  description: string;
  content_type_guid: string;
  folder_guid: string;
  lifecycle_definition_guid: string;
  revision_naming_scheme_guid: string;
  created_by: string;
  created_at: string;
  modified_by: string;
  modified_at: string;
  active_revision?: CloudItemRevisionInfo;
  revisions: CloudItemRevisionInfo[];
  parameters: NameValue[];
  links: CloudItemLinkInfo[];
  data_files: CloudDataFileInfo[];
  state_history: CloudLifecycleChangeInfo[];
  tags: CloudTagInfo[];
  bom_nodes: CloudBomNodeInfo[];
  where_used_total: int32;
  where_used: CloudWhereUsedInfo[];
  warnings: string[];
}

/**
 * Fetches full detail for an Altium 365 / Managed Vault item or revision by
 * item_guid, revision_guid, or hrid: revisions, lifecycle state and history,
 * parameters, linked symbol/footprint/3D/sim models, data files, tags, BOM
 * hierarchy, and Where-Used. Strictly non-modal (edmsWait only).
 */
@route("/api/v1/ops/get_cloud_item")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_cloud_item(@body input: GetCloudItemInput): CloudItemResult | ErrorResult;

/** Allowed released file buckets for download_cloud_item. */
union CloudReleasedFileType {
  "design",
  "released",
  "bom",
  "images",
}

/** One locally downloaded/extracted file from an Altium 365 item revision. */
model CloudDownloadedFileInfo {
  path: string;
  file_name: string;
  kind: string;
  size_bytes: safeint;
  source_item_guid: string;
  source_revision_guid: string;
  source_hrid: string;
  relation: string;
  from_cache: boolean;
}

/** Input for download_cloud_item. */
@jsonSchema
@id("urn:agent-monkey:schema:download_cloud_item_input:a0")
model DownloadCloudItemInput {
  /** Optional vault GUID (defaults to active connected Enterprise / A365 workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Item GUID (supply at least one of item_guid, revision_guid, or hrid). */
  @maxLength(128)
  item_guid?: string;

  /** Specific item revision GUID. */
  @maxLength(128)
  revision_guid?: string;

  /** Item or item-revision HRID. */
  @maxLength(256)
  hrid?: string;

  /** Absolute local drive directory to write extracted files into (no UNC/device/traversal paths). */
  @minLength(1)
  @maxLength(1024)
  destination_dir: string;

  /** Released file buckets to download: "design", "released", "bom", "images" (default ["released", "design"]). */
  @maxItems(4)
  file_types?: CloudReleasedFileType[];

  /** When true (default), also downloads linked child models (symbol .SchLib, footprint .PcbLib, 3D STEP, simulation, datasheets). */
  include_linked_models?: boolean = true;

  /** When true (default), copies already-cached files from Altium's local vault cache before downloading from cloud. */
  prefer_cache?: boolean = true;
}

/** Result of download_cloud_item. */
@jsonSchema
@id("urn:agent-monkey:schema:download_cloud_item_result:a0")
model DownloadCloudItemResult {
  type: "agent_monkey.cloud_download_result";
  version: "a0";
  source: LiveSource;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  vault_guid: string;
  item_guid: string;
  revision_guid: string;
  hrid: string;
  destination_dir: string;
  files: CloudDownloadedFileInfo[];
  warnings: string[];
}

/**
 * Downloads an Altium 365 / Managed Vault item revision (and optionally all
 * linked symbol .SchLib, footprint .PcbLib, 3D STEP, simulation, and datasheet
 * child revisions) to a local drive directory for local library editing or
 * offline inspection. Strictly non-modal (edmsWait only).
 */
@route("/api/v1/ops/download_cloud_item")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "session")
op download_cloud_item(@body input: DownloadCloudItemInput): DownloadCloudItemResult | ErrorResult;

/** One folder in an Altium 365 / Managed Vault hierarchy. */
model CloudFolderInfo {
  guid: string;
  parent_folder_guid: string;
  hrid: string;
  description: string;
  folder_type_guid: string;
  folder_type_hrid: string;
  naming_scheme: string;
  can_read: boolean;
  can_create: boolean;
  can_update: boolean;
  can_delete: boolean;
  is_shared: boolean;
}

/** One lifecycle state definition. */
model CloudLifecycleStateInfo {
  guid: string;
  definition_guid: string;
  stage_guid: string;
  hrid: string;
  description: string;
  is_initial: boolean;
  index: int32;
}

/** One lifecycle state transition rule. */
model CloudLifecycleTransitionInfo {
  guid: string;
  hrid: string;
  state_before_guid: string;
  state_after_guid: string;
  menu_text: string;
}

/** One lifecycle definition in an Altium 365 workspace. */
model CloudLifecycleDefinitionInfo {
  guid: string;
  hrid: string;
  stage_count: int32;
  transitions: CloudLifecycleTransitionInfo[];
}

/** Simple GUID + HRID + description pair (content types, naming schemes, folder types). */
model CloudNamedGuidInfo {
  guid: string;
  hrid: string;
  description: string;
}

/** One Altium 365 workspace user entry. */
model CloudUserInfo {
  guid: string;
  user_name: string;
  full_name: string;
  email: string;
  organization: string;
}

/** One Altium 365 workspace accessible to the signed-in account. */
model CloudWorkspaceInfo {
  workspace_id: int32;
  name: string;
  description: string;
  hosting_url: string;
  type_name: string;
  status_name: string;
  is_default: boolean;
  is_administrator: boolean;
  current_user_count: int32;
  max_user: int32;
}

/** Input for browse_cloud_workspace. */
@jsonSchema
@id("urn:agent-monkey:schema:browse_cloud_workspace_input:a0")
model BrowseCloudWorkspaceInput {
  /** Browse action: "folders", "folder_items", "lifecycles", "templates", "users", or "workspaces". */
  @minLength(1)
  @maxLength(32)
  action: string;

  /** Optional vault GUID (defaults to active connected Enterprise / A365 workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Parent/target folder GUID (used by folders and folder_items). */
  @maxLength(128)
  folder_guid?: string;

  /** When true on action="folders", fetches subfolders recursively. */
  recursive?: boolean = false;

  /** Optional search/filter text (used by users and folder_items). */
  @maxLength(256)
  query?: string;

  /** Zero-based page index for paginated browse results (default 0). */
  @minValue(0)
  @maxValue(1000)
  page_index?: int32 = 0;

  /** Maximum records returned (default 50, max 200). */
  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;
}

/** Result of browse_cloud_workspace. */
@jsonSchema
@id("urn:agent-monkey:schema:browse_cloud_workspace_result:a0")
model BrowseCloudWorkspaceResult {
  type: "agent_monkey.cloud_workspace_browse";
  version: "a0";
  source: LiveSource;
  action: string;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  vault_guid: string;
  /** Number of projects matching the query before pagination. */
  @minValue(0)
  total_count: int32;

  @minValue(0)
  returned: int32;
  truncated: boolean;
  folders?: CloudFolderInfo[];
  items?: CloudComponentMatch[];
  lifecycle_definitions?: CloudLifecycleDefinitionInfo[];
  lifecycle_states?: CloudLifecycleStateInfo[];
  content_types?: CloudNamedGuidInfo[];
  revision_naming_schemes?: CloudNamedGuidInfo[];
  users?: CloudUserInfo[];
  workspaces?: CloudWorkspaceInfo[];
  warnings: string[];
}

/**
 * Browses Altium 365 / Managed Vault structure read-only and non-modally:
 * folders, paginated folder_items, lifecycle definitions/states/transitions,
 * content types & revision naming schemes (templates), users, and accessible
 * A365 workspaces.
 */
@route("/api/v1/ops/browse_cloud_workspace")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op browse_cloud_workspace(@body input: BrowseCloudWorkspaceInput): BrowseCloudWorkspaceResult | ErrorResult;

// ===========================================================================
// Altium 365 Managed Projects & Cloud VCS Read Visibility (Slice B)
// ===========================================================================

/** One tracked item/file inside an Altium 365 managed project. */
model ManagedProjectItemInfo {
  guid: string;
  hrid: string;
  relative_path: string;
  status: int32;
  revision: string;
  modified_at: string;
}

/** One sharing / collaborator access entry on a managed project. */
model ManagedProjectSharingInfo {
  trustee_guid: string;
  trustee_name: string;
  trustee_type: int32;
  access_rights: int32;
  modified_at: string;
}

/** One Altium 365 managed project record. */
model ManagedProjectInfo {
  guid: string;
  hrid: string;
  name: string;
  description: string;
  project_type: string;
  access_type: string;
  can_download: boolean;
  repository_guid: string;
  repository_path: string;
  source_project_guid: string;
  project_url: string;
  local_path: string;
  created_by: string;
  created_by_guid: string;
  created_at: string;
  modified_by: string;
  modified_by_guid: string;
  modified_at: string;
  permissions?: int32;
  parameters: NameValue[];
  items?: ManagedProjectItemInfo[];
  sharing?: ManagedProjectSharingInfo[];
}

/** Input for list_managed_projects. */
@jsonSchema
@id("urn:agent-monkey:schema:list_managed_projects_input:a0")
model ListManagedProjectsInput {
  /** Optional case-insensitive substring filter on project name, HRID, or description. */
  @maxLength(256)
  query?: string;

  /** Optional specific managed project GUID to fetch directly. */
  @maxLength(128)
  project_guid?: string;

  /** When true, forces Altium to refresh the managed projects cache from A365 (default false). */
  force_refresh?: boolean = false;

  /** Include tracked project items/files per project (default false). */
  include_items?: boolean = false;

  /** Include managed project parameters (default true). */
  include_parameters?: boolean = true;

  /** Include project sharing / collaborator entries (default false). */
  include_sharing?: boolean = false;

  /** Zero-based page index (default 0). */
  @minValue(0)
  @maxValue(1000)
  page_index?: int32 = 0;

  /** Maximum projects returned (default 50, max 200). */
  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;
}

/** Result of list_managed_projects. */
@jsonSchema
@id("urn:agent-monkey:schema:managed_projects_result:a0")
model ManagedProjectsResult {
  type: "agent_monkey.managed_projects";
  version: "a0";
  source: LiveSource;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  page_index: int32;
  /** Number of projects matching the query before pagination. */
  @minValue(0)
  total_count: int32;

  @minValue(0)
  returned: int32;
  truncated: boolean;
  projects: ManagedProjectInfo[];
  warnings: string[];
}

/**
 * Lists or inspects Altium 365 managed projects (metadata, URLs, local checkout
 * path, parameters, tracked items, and sharing permissions) non-modally via
 * IEDMS_ManagedProjectsService.
 */
@route("/api/v1/ops/list_managed_projects")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op list_managed_projects(@body input: ListManagedProjectsInput): ManagedProjectsResult | ErrorResult;

/** Allowed strictly read-only actions for get_vcs_status. */
union VcsReadAction {
  "status",
  "history",
  "diff",
}

/** Per-document VCS status on an open Altium project. */
model VcsDocumentStatusInfo {
  path: string;
  name: string;
  kind: string;
  statuses: string[];
  revision: string;
  repository_location: string;
}

/** One VCS commit / revision history entry. */
model VcsRevisionEntry {
  revision: string;
  author: string;
  date: string;
  comment: string;
  checked_out: boolean;
  lifecycle_phase: string;
}

/** Non-modal file diff summary (text line diff or binary size/SHA-256 comparison). */
model VcsFileDiffInfo {
  document_path: string;
  base_revision: string;
  target_revision: string;
  is_binary: boolean;
  changed: boolean;
  base_size_bytes: safeint;
  target_size_bytes: safeint;
  base_sha256: string;
  target_sha256: string;
  added_lines?: int32;
  removed_lines?: int32;
  truncated?: boolean;
  diff_text?: string;
}

/** Input for get_vcs_status. */
@jsonSchema
@id("urn:agent-monkey:schema:get_vcs_status_input:a0")
model GetVcsStatusInput {
  /** Absolute path of an open Altium project (.PrjPcb, .PrjMbd, etc.). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Action: "status" (default), "history", or "diff" (strictly read-only, non-modal). */
  action?: VcsReadAction = "status";

  /** Optional specific project document path (required for diff; optional filter for status/history). */
  @maxLength(1024)
  document_path?: string;

  /** Base revision ID for action="diff" (defaults to latest committed revision of document_path). */
  @maxLength(128)
  base_revision?: string;

  /** Target revision ID for action="diff" (omit to compare base_revision against current working copy on disk). */
  @maxLength(128)
  target_revision?: string;

  /** Maximum history entries returned for action="history" (default 50, max 200). */
  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;

  /** Maximum characters of text diff returned for action="diff" (default 16000, max 65536). */
  @minValue(512)
  @maxValue(65536)
  max_diff_chars?: int32 = 16000;
}

/** Result of get_vcs_status. */
@jsonSchema
@id("urn:agent-monkey:schema:vcs_status_result:a0")
model VcsStatusResult {
  type: "agent_monkey.vcs_status";
  version: "a0";
  source: LiveSource;
  project_path: string;
  action: VcsReadAction;
  vcs_active: boolean;
  connected: boolean;
  provider: string;
  project_name: string;
  repository_root: string;
  working_copy_root: string;
  user_name: string;
  current_revision: string;
  merge_base_revision: string;
  ahead_count?: int32;
  behind_count?: int32;
  working_copy_modified?: boolean;
  needs_update?: boolean;
  documents: VcsDocumentStatusInfo[];
  revisions: VcsRevisionEntry[];
  diff?: VcsFileDiffInfo;
  warnings: string[];
}

/**
 * Inspects Altium 365 Cloud VCS / Git / SVN status, commit history, or
 * non-modal file diffs (text unified diff or binary SHA-256 comparison) for an
 * open project without modifying repo state or launching interactive VCS dialogs.
 */
@route("/api/v1/ops/get_vcs_status")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op get_vcs_status(@body input: GetVcsStatusInput): VcsStatusResult | ErrorResult;

// ---------------------------------------------------------------------------
// Slice C: A365 Tasks & Cloud Lifecycle Governance
// ---------------------------------------------------------------------------

/** Allowed actions for manage_a365_tasks. */
union A365TaskAction {
  "list_lifecycle_tasks",
  "list_part_requests",
  "get_stream",
  "get_possible_actions",
  "create",
  "update",
  "add_comment",
  "approve",
  "reject",
  "cancel",
}

/** Canonical A365 task category. */
union A365TaskType {
  "lifecycle",
  "part_request",
}

/** Canonical A365 task state filter token. */
union A365TaskState {
  "awaiting",
  "in_progress",
  "approved",
  "rejected",
  "cancelled",
  "completed",
}

/** One field-change entry inside a task stream item. */
model A365TaskStreamChangeInfo {
  name: string;
  before: string;
  after: string;
}

/** One comment or audit event in a task's activity stream. */
model A365TaskStreamEntry {
  guid: string;
  task_guid: string;
  text: string;
  created_by: string;
  created_by_guid: string;
  created_at: string;
  changes: A365TaskStreamChangeInfo[];
}

/** Metadata for one task attachment (never exposes signed download credentials). */
model A365TaskAttachmentInfo {
  guid: string;
  name: string;
}

/** One permitted user action returned by GetPossibleActions. */
model A365TaskUserActionInfo {
  action_type: string;
  object_guid: string;
  parameters: NameValue[];
}

/** Summary and detail record for an A365 lifecycle or part-request task. */
model A365TaskInfo {
  guid: string;
  hrid: string;
  task_type: string;
  state: string;
  state_hrid: string;
  state_id: int32;
  description: string;
  object_guid: string;
  object_hrid: string;
  item_guid?: string;
  item_hrid?: string;
  folder_guid?: string;
  folder_hrid?: string;
  transition_guid?: string;
  transition_hrid?: string;
  assignee: string;
  assignee_guid: string;
  current_user_is_assignee?: boolean;
  completed_by: string;
  completed_by_guid: string;
  created_by: string;
  created_by_guid: string;
  created_at: string;
  modified_by: string;
  modified_by_guid: string;
  modified_at: string;
  allowed_actions: string[];
  parameters: NameValue[];
  stream?: A365TaskStreamEntry[];
}

/** Input for manage_a365_tasks. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_a365_tasks_input:a0")
model ManageA365TasksInput {
  /** Action to execute against A365 TaskService. */
  action: A365TaskAction;

  /** Task GUID (required for get_stream, update, add_comment, approve, reject, cancel). */
  @maxLength(128)
  task_guid?: string;

  /** Target object or item revision GUID (for get_possible_actions, create, or list filter). */
  @maxLength(128)
  object_guid?: string;

  /** Lifecycle transition GUID when creating a lifecycle approval task via AddTask (required when task_type="lifecycle"; incompatible with task_type="part_request", assignee_guid, or parameters). */
  @maxLength(128)
  transition_guid?: string;

  /** Task category for get_possible_actions or create ("lifecycle" uses transition_guid + object_guid; "part_request" uses description/parameters via AddTaskBaseExt). */
  task_type?: A365TaskType;

  /** Task state filter for list_lifecycle_tasks and list_part_requests. */
  @maxItems(8)
  task_states?: A365TaskState[];

  /** New task state for action="update". */
  task_state?: A365TaskState;

  /** Optional task description / reason (for create, update, approve, reject, cancel). */
  @maxLength(4000)
  description?: string;

  /** Comment message body for action="add_comment". */
  @maxLength(4000)
  message?: string;

  /** Assignee user GUID for create, update, or list filtering. */
  @maxLength(128)
  assignee_guid?: string;

  /** Creator user GUID filter for list actions. */
  @maxLength(128)
  creator_guid?: string;

  /** Restrict list actions to tasks assigned to the current user (default false). */
  for_current_user?: boolean = false;

  /** Substring search query for list actions. */
  @maxLength(256)
  query?: string;

  /** Include task stream comments on list_lifecycle_tasks (default false). */
  include_stream?: boolean = false;

  /** Optional task parameters for create or update. */
  @maxItems(100)
  parameters?: NameValue[];

  /** Zero-based page index for list actions (default 0). */
  @minValue(0)
  @maxValue(1000)
  page_index?: int32 = 0;

  /** Maximum tasks returned per page (default 50, max 200). */
  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;

  /** When true, validates and previews write actions without mutating A365 (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_a365_tasks. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_a365_tasks_result:a0")
model ManageA365TasksResult {
  type: "agent_monkey.a365_tasks";
  version: "a0";
  source: LiveSource;
  action: A365TaskAction;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  dry_run: boolean;
  mutated: boolean;
  @minValue(0)
  page_index: int32;
  @minValue(0)
  total_count: int32;
  @minValue(0)
  returned: int32;
  truncated: boolean;
  tasks: A365TaskInfo[];
  task?: A365TaskInfo;
  stream?: A365TaskStreamEntry[];
  attachments?: A365TaskAttachmentInfo[];
  possible_actions?: A365TaskUserActionInfo[];
  notes: string[];
  warnings: string[];
}

/**
 * Lists, inspects, creates, comments on, updates, approves, rejects, or cancels
 * Altium 365 lifecycle change requests and part-request tasks non-modally via
 * IEDMS_TaskService. All write actions support dry_run=true.
 */
@route("/api/v1/ops/manage_a365_tasks")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_a365_tasks(@body input: ManageA365TasksInput): ManageA365TasksResult | ErrorResult;

/** Allowed actions for manage_cloud_lifecycle. */
union CloudLifecycleAction {
  "list_transitions",
  "transition_state",
  "assign_tags",
  "update_item_metadata",
}

/** One valid outgoing lifecycle state transition for an item revision. */
model CloudLifecycleTransitionOption {
  transition_guid: string;
  hrid: string;
  from_state_guid: string;
  from_state: string;
  to_state_guid: string;
  to_state: string;
  /** Altium lifecycle transition permission bitmask (0=everyone, 1=restricted by role/user). */
  permission_type: int32;
}

/** One tag assigned to an item or available in the workspace. */
model CloudTagOption {
  tag_guid: string;
  hrid: string;
  tag_family_guid: string;
  parent_tag_guid: string;
}

/** Input for manage_cloud_lifecycle. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_cloud_lifecycle_input:a0")
model ManageCloudLifecycleInput {
  /** Action: list_transitions, transition_state, assign_tags, or update_item_metadata. */
  action: CloudLifecycleAction;

  /** Optional target vault GUID (defaults to active connected enterprise workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Cloud item GUID. Supply at least one of item_guid, revision_guid, or hrid. */
  @maxLength(128)
  item_guid?: string;

  /** Cloud item revision GUID. */
  @maxLength(128)
  revision_guid?: string;

  /** Cloud item or revision HRID (e.g. CMP-00123). */
  @maxLength(256)
  hrid?: string;

  /** Explicit transition GUID for action="transition_state". */
  @maxLength(128)
  transition_guid?: string;

  /** Target lifecycle state GUID or HRID name for action="transition_state" (matched against valid outgoing transitions). */
  @maxLength(256)
  target_state?: string;

  /** Audit note recorded with the lifecycle state change. */
  @maxLength(2000)
  note?: string;

  /** Tag GUIDs to assign for action="assign_tags". */
  @maxItems(100)
  tag_guids?: string[];

  /** Tag HRID names to resolve (and optionally create) for action="assign_tags". */
  @maxItems(100)
  tag_names?: string[];

  /** Tag family GUID used if create_missing_tags=true creates a new workspace tag. */
  @maxLength(128)
  tag_family_guid?: string;

  /** When true, creates missing tag_names inside tag_family_guid (default false). */
  create_missing_tags?: boolean = false;

  /** When false (default), appends tags via AddItemTags; when true, replaces the item's tag set via AssignItemTags (requires at least one tag). */
  replace_existing?: boolean = false;

  /** When true on action="list_transitions", also returns available workspace tags (default false). */
  include_available_tags?: boolean = false;

  /** Updated item description for action="update_item_metadata". */
  @maxLength(2000)
  description?: string;

  /** Updated revision comment for action="update_item_metadata". */
  @maxLength(2000)
  revision_comment?: string;

  /** Updated revision description for action="update_item_metadata". */
  @maxLength(2000)
  revision_description?: string;

  /** Parameters to add or update on the item/revision for action="update_item_metadata". */
  @maxItems(100)
  parameters?: NameValue[];

  /** Parameter names to delete on the item/revision for action="update_item_metadata". */
  @maxItems(100)
  remove_parameters?: string[];

  /** Target record for parameter edits on update_item_metadata ("revision" default, or "item"). */
  parameter_target?: "revision" | "item" = "revision";

  /** When true, validates and previews write actions without mutating A365 (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_cloud_lifecycle. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_cloud_lifecycle_result:a0")
model ManageCloudLifecycleResult {
  type: "agent_monkey.cloud_lifecycle";
  version: "a0";
  source: LiveSource;
  action: CloudLifecycleAction;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  dry_run: boolean;
  mutated: boolean;
  vault_guid: string;
  item_guid: string;
  revision_guid: string;
  hrid: string;
  lifecycle_definition_guid: string;
  /** Lifecycle state before any transition executed in this call. */
  current_state_guid: string;
  /** Lifecycle state name before any transition executed in this call. */
  current_state: string;
  /** Target lifecycle state GUID for transition_state. */
  new_state_guid?: string;
  /** Target lifecycle state name for transition_state. */
  new_state?: string;
  state_change_guid?: string;
  transitions: CloudLifecycleTransitionOption[];
  possible_task_actions: string[];
  tags: CloudTagOption[];
  available_tags?: CloudTagOption[];
  notes: string[];
  warnings: string[];
}

/**
 * Inspects valid lifecycle transitions, executes lifecycle state changes,
 * assigns workspace tags, or updates item/revision metadata and parameters in
 * Altium 365 non-modally (edmsWait only). All write actions support dry_run=true.
 */
@route("/api/v1/ops/manage_cloud_lifecycle")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_cloud_lifecycle(@body input: ManageCloudLifecycleInput): ManageCloudLifecycleResult | ErrorResult;

// ---------------------------------------------------------------------------
// Slice D: Cloud Component Sync & Non-Modal VCS Writes
// ---------------------------------------------------------------------------

/** Allowed actions for sync_cloud_components. */
union CloudComponentSyncAction {
  "check_status",
  "update_revisions",
}

/** Revision status for one cloud-linked schematic component. */
model CloudComponentSyncItem {
  document_path: string;
  object_id: string;
  designator: string;
  comment: string;
  vault_guid: string;
  item_guid: string;
  current_revision_guid: string;
  current_revision_hrid: string;
  current_state: string;
  latest_revision_guid: string;
  latest_revision_hrid: string;
  latest_state: string;
  revision_status: string;
  needs_update: boolean;
  updated?: boolean;
}

/** Input for sync_cloud_components. */
@jsonSchema
@id("urn:agent-monkey:schema:sync_cloud_components_input:a0")
model SyncCloudComponentsInput {
  /** Action: "check_status" (inspect) or "update_revisions" (update out-of-date cloud components in memory without saving). */
  action: CloudComponentSyncAction;

  /** Full path of an open .SchDoc to inspect/update. Supply either document_path or project_path. */
  @maxLength(1024)
  document_path?: string;

  /** Full path of an open project (.PrjPcb) to scan/update all open .SchDoc sheets. */
  @maxLength(1024)
  project_path?: string;

  /** Optional list of designators (e.g. ["U1", "R5"]) to scope inspection or update. */
  @maxItems(200)
  designators?: string[];

  /** Optional list of component object IDs (UniqueId) to scope inspection or update. */
  @maxItems(200)
  object_ids?: string[];

  /** When true, validates and reports which components would update without mutating sheets (default false). */
  dry_run?: boolean = false;
}

/** Result of sync_cloud_components. */
@jsonSchema
@id("urn:agent-monkey:schema:sync_cloud_components_result:a0")
model SyncCloudComponentsResult {
  type: "agent_monkey.cloud_component_sync";
  version: "a0";
  source: LiveSource;
  action: CloudComponentSyncAction;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  dry_run: boolean;
  document_modified: boolean;
  @minValue(0)
  scanned_documents: int32;
  @minValue(0)
  total_cloud_components: int32;
  @minValue(0)
  out_of_date_count: int32;
  @minValue(0)
  updated_count: int32;
  @minValue(0)
  up_to_date_count: int32;
  @minValue(0)
  error_count: int32;
  components: CloudComponentSyncItem[];
  notes: string[];
  warnings: string[];
}

/**
 * Checks placed Altium 365 cloud-linked schematic components against their
 * latest workspace revisions and optionally updates out-of-date components
 * non-modally in memory (never auto-saving .SchDoc files). Supports dry_run=true.
 */
@route("/api/v1/ops/sync_cloud_components")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op sync_cloud_components(@body input: SyncCloudComponentsInput): SyncCloudComponentsResult | ErrorResult;

/** Allowed actions for manage_vcs. */
union VcsWriteAction {
  "fetch",
  "checkout_project",
  "commit",
  "push",
  "lock",
  "unlock",
  "revert",
}

/** Input for manage_vcs. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_vcs_input:a0")
model ManageVcsInput {
  /** Non-modal VCS action to execute. */
  action: VcsWriteAction;

  /** Full path of an open Altium project (required for fetch, commit, push, lock, unlock, revert). */
  @maxLength(1024)
  project_path?: string;

  /** Managed project GUID in Altium 365 (required for action="checkout_project"). */
  @maxLength(128)
  project_guid?: string;

  /** Local empty/new destination directory for action="checkout_project". */
  @maxLength(1024)
  destination_dir?: string;

  /** Optional integer VCS revision ID for action="checkout_project" (-1 = latest, default -1). */
  @minValue(-1)
  revision_id?: int32 = -1;

  /** Explicit local file paths inside the project/working copy (required for commit, lock, unlock, revert). */
  @maxItems(200)
  file_paths?: string[];

  /** Commit or lock comment message (required for action="commit"; optional for lock). */
  @maxLength(4000)
  message?: string;

  /** Optional Git revision to revert to if push is rejected (action="push" Push2 parameter). */
  @maxLength(128)
  revert_on_reject_revision?: string;

  /** Allow commit even if a targeted open Altium document has unsaved in-memory changes (default false). */
  allow_unsaved_open_docs?: boolean = false;

  /** Allow revert even if a targeted open Altium document has unsaved in-memory changes (default false). */
  force_revert_modified?: boolean = false;

  /** When true, validates inputs, paths, dirty-doc safety, and connectivity without mutating VCS state (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_vcs. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_vcs_result:a0")
model ManageVcsResult {
  type: "agent_monkey.vcs_write";
  version: "a0";
  source: LiveSource;
  action: VcsWriteAction;
  dry_run: boolean;
  mutated: boolean;
  vcs_active: boolean;
  connected: boolean;
  provider: string;
  project_path: string;
  project_guid?: string;
  destination_dir?: string;
  current_revision: string;
  ahead_count?: int32;
  behind_count?: int32;
  needs_update?: boolean;
  affected_files: string[];
  notes: string[];
  warnings: string[];
}

/**
 * Executes non-modal Altium 365 Cloud VCS, Git, or SVN operations (fetch,
 * silent managed-project checkout, commit, push, lock, unlock, revert) wrapped
 * in PanelFocusGuard with strict local-path containment, dirty-document guards,
 * and dry_run=true preview support.
 */
@route("/api/v1/ops/manage_vcs")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_vcs(@body input: ManageVcsInput): ManageVcsResult | ErrorResult;

// ---------------------------------------------------------------------------
// Altium 365 Cloud Component Creation, Releases, ActiveBOM & Managed Project Admin
// ---------------------------------------------------------------------------

/** Allowed actions for create_cloud_component. */
union CloudComponentAuthorAction {
  "release_library_silent",
  "create_component",
  "upsert_part_choices",
}

/** One manufacturer/supplier part choice to add or remove on a cloud component. */
model CloudPartChoiceInput {
  /** Action for this part choice ("add" default, or "remove" which requires choice_guid). */
  action?: "add" | "remove" = "add";
  @minLength(1)
  @maxLength(256)
  manufacturer: string;
  @minLength(1)
  @maxLength(256)
  mpn: string;
  @maxLength(512)
  description?: string;
  @maxLength(128)
  part_source_name?: string;
  @maxLength(128)
  part_source_guid?: string;
  @maxLength(256)
  part_id?: string;
  @maxLength(128)
  choice_guid?: string;
}

/** One released item/revision record returned by create_cloud_component. */
model CloudReleasedItemInfo {
  item_guid: string;
  revision_guid: string;
  hrid: string;
  description: string;
}

/** Input for create_cloud_component. */
@jsonSchema
@id("urn:agent-monkey:schema:create_cloud_component_input:a0")
model CreateCloudComponentInput {
  /** Action: release_library_silent, create_component, or upsert_part_choices. */
  action: CloudComponentAuthorAction;

  /** Optional target vault GUID (defaults to active connected enterprise workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Local .SchLib, .PcbLib, or .CmpLib path (required for action="release_library_silent"). */
  @maxLength(1024)
  document_path?: string;

  /** Target A365 folder GUID (required for release_library_silent and create_component). */
  @maxLength(128)
  target_folder_guid?: string;

  /** Document kind hint for release_library_silent ("SCHLIB", "PCBLIB", or "CMPLIB"; inferred from extension if omitted). */
  @maxLength(32)
  document_kind?: string;

  /** Optional item naming scheme (e.g. "CMP-{00000}") for release_library_silent or auto-HRID generation. */
  @maxLength(128)
  item_naming_scheme?: string;

  /** Optional lifecycle definition GUID. */
  @maxLength(128)
  lifecycle_definition_guid?: string;

  /** Optional revision naming scheme GUID. */
  @maxLength(128)
  revision_naming_scheme_guid?: string;

  /** Optional content type GUID for create_component. */
  @maxLength(128)
  content_type_guid?: string;

  /** Existing cloud item GUID (for upsert_part_choices). */
  @maxLength(128)
  item_guid?: string;

  /** Explicit item HRID for create_component (or existing item HRID for upsert_part_choices). */
  @maxLength(256)
  hrid?: string;

  /** Component description for create_component. */
  @maxLength(2000)
  description?: string;

  /** Initial revision comment for create_component. */
  @maxLength(2000)
  comment?: string;

  /** Child revision GUIDs (e.g. released symbol .SchLib and footprint .PcbLib revisions) to link on create_component. */
  @maxItems(64)
  linked_revision_guids?: string[];

  /** Parameters to store on the created cloud component revision. */
  @maxItems(100)
  parameters?: NameValue[];

  /** Ranked MPN/manufacturer part choices to upsert (required for upsert_part_choices; optional on create_component). */
  @maxItems(50)
  part_choices?: CloudPartChoiceInput[];

  /** When true, validates inputs, paths, and workspace folder/permissions without mutating A365 (default false). */
  dry_run?: boolean = false;
}

/** Result of create_cloud_component. */
@jsonSchema
@id("urn:agent-monkey:schema:create_cloud_component_result:a0")
model CreateCloudComponentResult {
  type: "agent_monkey.cloud_component_author";
  version: "a0";
  source: LiveSource;
  action: CloudComponentAuthorAction;
  signed_in: boolean;
  connected: boolean;
  dry_run: boolean;
  mutated: boolean;
  vault_guid: string;
  target_folder_guid: string;
  item_guid: string;
  revision_guid: string;
  hrid: string;
  released_items: CloudReleasedItemInfo[];
  /** Total part choices added and/or removed in this call. */
  @minValue(0)
  part_choices_upserted: int32;
  notes: string[];
  warnings: string[];
}

/**
 * Promotes local .SchLib/.PcbLib/.CmpLib libraries silently to Altium 365
 * (ReleaseLibrarySilent), creates and releases new managed cloud components
 * with linked models and parameters, or upserts MPN/supplier part choices
 * non-modally (edmsWait only). All actions support dry_run=true.
 */
@route("/api/v1/ops/create_cloud_component")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op create_cloud_component(@body input: CreateCloudComponentInput): CreateCloudComponentResult | ErrorResult;

/** Allowed read-only actions for manage_a365_releases. */
union A365ReleaseAction {
  "list_releases",
  "get_release_readiness",
}

/** One released project output item revision in A365. */
model A365ReleaseRevisionInfo {
  item_guid: string;
  revision_guid: string;
  hrid: string;
  revision_id: string;
  description: string;
  comment: string;
  lifecycle_state: string;
  release_date: string;
  created_by: string;
  @minValue(0)
  data_file_count: int32;
}

/** One release configuration group reported by IProjectReleaserSource. */
model A365ReleaseConfigInfo {
  category: string;
  name: string;
}

/** Input for manage_a365_releases. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_a365_releases_input:a0")
model ManageA365ReleasesInput {
  /** Action: "list_releases" or "get_release_readiness". */
  action: A365ReleaseAction;

  /** Full path of an open Altium project (.PrjPcb). Required for get_release_readiness; optional for list_releases. */
  @maxLength(1024)
  project_path?: string;

  /** Managed project GUID in Altium 365 (optional if project_path is an open managed project). */
  @maxLength(128)
  project_guid?: string;

  /** Optional item revision GUID to compute next_revision via GetNextRevision. */
  @maxLength(128)
  revision_guid?: string;

  /** Revision increment level for next_revision calculation ("base", "level1", or "level2", default "level1"). */
  revision_level?: "base" | "level1" | "level2" = "level1";

  /** Maximum release revisions returned for list_releases (default 50, max 200). */
  @minValue(1)
  @maxValue(200)
  limit?: int32 = 50;
}

/** Result of manage_a365_releases. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_a365_releases_result:a0")
model ManageA365ReleasesResult {
  type: "agent_monkey.a365_releases";
  version: "a0";
  source: LiveSource;
  action: A365ReleaseAction;
  signed_in: boolean;
  connected: boolean;
  cached_only: boolean;
  is_managed_project: boolean;
  project_path: string;
  project_guid: string;
  vault_guid: string;
  release_running?: boolean;
  releases_base_path?: string;
  supports_source?: boolean;
  supports_fabrication?: boolean;
  supports_assembly?: boolean;
  next_revision?: string;
  dirty_documents: string[];
  configurations: A365ReleaseConfigInfo[];
  releases: A365ReleaseRevisionInfo[];
  warnings: string[];
}

/**
 * Inspects Altium 365 managed project release history and release readiness
 * (configurations, active release state, dirty open documents, and next
 * revision ID calculation) strictly read-only and non-modally.
 */
@route("/api/v1/ops/manage_a365_releases")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "read")
op manage_a365_releases(@body input: ManageA365ReleasesInput): ManageA365ReleasesResult | ErrorResult;

/** Allowed actions for manage_activebom. */
union ActiveBomAction {
  "get_health",
  "add_alternate",
  "add_custom_row",
  "update_item",
  "delete_item",
}

/** One ActiveBOM health diagnostic entry for a BOM line item. */
model ActiveBomDiagnosticItem {
  designators: string[];
  comment: string;
  description: string;
  mpn: string;
  manufacturer: string;
  @minValue(0)
  solution_count: int32;
  min_unit_price?: float64;
  currency?: string;
  @minValue(0)
  total_stock?: int32;
  lifecycle_status: string;
  issues: string[];
}

/** Input for manage_activebom. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_activebom_input:a0")
model ManageActiveBomInput {
  /** Action: get_health, add_alternate, add_custom_row, update_item, or delete_item. */
  action: ActiveBomAction;

  /** Full path of an open Altium project (.PrjPcb). */
  @minLength(1)
  @maxLength(1024)
  project_path: string;

  /** Optional explicit open .BomDoc path (defaults to the project's ActiveBOM document). */
  @maxLength(1024)
  bom_document_path?: string;

  /** Target catalog item ID (required for add_alternate, update_item, delete_item). */
  @maxLength(256)
  catalog_id?: string;

  /** Cloud component vault GUID (for add_alternate; defaults to active connected workspace). */
  @maxLength(128)
  vault_guid?: string;

  /** Cloud component item GUID (required for add_alternate). */
  @maxLength(128)
  item_guid?: string;

  /** Cloud component revision GUID (required for add_alternate). */
  @maxLength(128)
  revision_guid?: string;

  /** Item comment (for add_custom_row or update_item). */
  @maxLength(512)
  comment?: string;

  /** Item description (for add_custom_row or update_item). */
  @maxLength(2000)
  description?: string;

  /** Explicit BOM line number (for add_custom_row or update_item). */
  @maxLength(64)
  line_number?: string;

  /** Parameters to set on the catalog item (for add_custom_row or update_item). */
  @maxItems(100)
  parameters?: NameValue[];

  /** Parameter names to remove on update_item. */
  @maxItems(100)
  remove_parameters?: string[];

  /** Maximum diagnostic rows returned by get_health (default 100, max 500). */
  @minValue(1)
  @maxValue(500)
  limit?: int32 = 100;

  /** When true, validates and previews write actions without modifying ActiveBOM (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_activebom. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_activebom_result:a0")
model ManageActiveBomResult {
  type: "agent_monkey.activebom_manage";
  version: "a0";
  source: LiveSource;
  action: ActiveBomAction;
  project_path: string;
  bom_document_path: string;
  activebom_available: boolean;
  dry_run: boolean;
  mutated: boolean;
  document_modified: boolean;
  @minValue(0)
  total_items: int32;
  @minValue(0)
  missing_solution_count: int32;
  @minValue(0)
  lifecycle_risk_count: int32;
  @minValue(0)
  out_of_stock_count: int32;
  diagnostics: ActiveBomDiagnosticItem[];
  notes: string[];
  warnings: string[];
}

/**
 * Audits live ActiveBOM health (missing solutions, NRND/obsolete lifecycle
 * risks, out-of-stock parts) and non-modally adds alternate cloud parts,
 * custom BOM rows, or item/parameter edits without auto-saving .BomDoc.
 * All write actions support dry_run=true.
 */
@route("/api/v1/ops/manage_activebom")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_activebom(@body input: ManageActiveBomInput): ManageActiveBomResult | ErrorResult;

/** Allowed actions for manage_managed_project. */
union ManagedProjectAdminAction {
  "update_project",
  "set_parameters",
  "add_sharing",
  "delete_sharing",
}

/** Input for manage_managed_project. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_managed_project_input:a0")
model ManageManagedProjectInput {
  /** Action: update_project, set_parameters, add_sharing, or delete_sharing. */
  action: ManagedProjectAdminAction;

  /** Managed project GUID in Altium 365. */
  @minLength(1)
  @maxLength(128)
  project_guid: string;

  /** Updated project name (for update_project). */
  @maxLength(256)
  name?: string;

  /** Updated project description (for update_project). */
  @maxLength(2000)
  description?: string;

  /** Project parameters to upsert (required for set_parameters). */
  @maxItems(100)
  parameters?: NameValue[];

  /** Collaborator user or role GUID (required for add_sharing and delete_sharing). */
  @maxLength(128)
  trustee_guid?: string;

  /** Trustee type code (0=user, 1=role; default 0 for add_sharing/delete_sharing). */
  @minValue(0)
  @maxValue(1)
  trustee_type?: int32 = 0;

  /** Access rights bitmask (1=read, 2=write, 3=read+write; default 1 for add_sharing; must be >= 1). */
  @minValue(1)
  @maxValue(1024)
  access_rights?: int32 = 1;

  /** When true, validates permissions and inputs without mutating A365 (default false). */
  dry_run?: boolean = false;
}

/** Result of manage_managed_project. */
@jsonSchema
@id("urn:agent-monkey:schema:manage_managed_project_result:a0")
model ManageManagedProjectResult {
  type: "agent_monkey.managed_project_admin";
  version: "a0";
  source: LiveSource;
  action: ManagedProjectAdminAction;
  signed_in: boolean;
  connected: boolean;
  dry_run: boolean;
  mutated: boolean;
  project_guid: string;
  project_name: string;
  permissions?: int32;
  notes: string[];
  warnings: string[];
}

/**
 * Updates Altium 365 managed project metadata, project parameters, or
 * collaborator sharing entries non-modally via IEDMS_ManagedProjectsService
 * after pre-checking project permissions. All actions support dry_run=true.
 */
@route("/api/v1/ops/manage_managed_project")
@post
@TypeSpec.OpenAPI.extension("x-agent-monkey-effect", "edit")
op manage_managed_project(@body input: ManageManagedProjectInput): ManageManagedProjectResult | ErrorResult;
