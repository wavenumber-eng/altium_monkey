#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using Rt_EDMS;
using EdpUtils = EDP.Utils;

namespace AgentMonkey.Altium;

/// <summary>
/// Slice C Altium 365 Task Management and Cloud Lifecycle Governance tools:
/// <c>manage_a365_tasks</c> and <c>manage_cloud_lifecycle</c>.
/// Strictly non-modal (<c>TEDMS_VaultFlag.edmsWait</c> only; never <c>edmsShowDialog</c>),
/// validates all inputs and GUID formats unconditionally before checking connectivity,
/// pre-loads existing task DTOs before <c>UpdateTaskBaseExt</c>, clones cached vault items
/// via <c>Replicate()</c> before mutating, fails closed on write result/permission errors,
/// and supports <c>dry_run: true</c> on every mutation.
/// </summary>
internal static class A365TasksAndLifecycleOperations
{
    private const int MaxStreamEntriesReturned = 200;
    private const int MaxTotalStreamEntriesPerList = 500;
    private const int MaxAttachmentsReturned = 100;
    private const int MaxPossibleActionsReturned = 100;
    private const int MaxTaskParametersReturned = 100;
    private const int MaxTransitionsReturned = 200;
    private const int MaxTagsReturned = 200;
    private const int MaxAvailableTagsReturned = 500;
    private const int MaxTagTreeDepth = 16;
    private const int MaxTaskLookupPages = 10;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["manage_a365_tasks"] = (input, json) => ManageA365Tasks(client, input, json);
        operations["manage_cloud_lifecycle"] = (input, json) => ManageCloudLifecycle(client, input, json);
    }

    // -----------------------------------------------------------------------
    // manage_a365_tasks
    // -----------------------------------------------------------------------

    private static void ManageA365Tasks(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not (
            "list_lifecycle_tasks" or "list_part_requests" or "get_stream" or "get_possible_actions" or
            "create" or "update" or "add_comment" or "approve" or "reject" or "cancel"))
        {
            throw OperationException.BadInput("Unsupported manage_a365_tasks action " + SchEdit.Quote(action) + ".");
        }

        string? taskGuid = ObjectEdits.Text(input, "task_guid")?.Trim();
        string? objectGuid = ObjectEdits.Text(input, "object_guid")?.Trim();
        string? transitionGuid = ObjectEdits.Text(input, "transition_guid")?.Trim();
        string? taskTypeToken = ObjectEdits.Text(input, "task_type")?.Trim().ToLowerInvariant();
        string? taskStateToken = ObjectEdits.Text(input, "task_state")?.Trim().ToLowerInvariant();
        string? description = ObjectEdits.Text(input, "description");
        string? message = ObjectEdits.Text(input, "message");
        string? assigneeGuid = ObjectEdits.Text(input, "assignee_guid")?.Trim();
        string? creatorGuid = ObjectEdits.Text(input, "creator_guid")?.Trim();
        bool forCurrentUser = ObjectEdits.Flag(input, "for_current_user") ?? false;
        string query = (ObjectEdits.Text(input, "query") ?? string.Empty).Trim();
        bool includeStream = ObjectEdits.Flag(input, "include_stream") ?? false;
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;
        int pageIndex = ReadBoundedInt(input, "page_index", 0, 0, 1000);
        int limit = ReadBoundedInt(input, "limit", 50, 1, 200);

        List<string> filterStates = ReadStrictStringList(input, "task_states", 64);
        List<(string Name, string Value)> parameters = ReadStrictNameValueList(input, "parameters");

        // Unconditional validation BEFORE connectivity check
        ValidateTaskActionInput(
            action, taskGuid, objectGuid, transitionGuid, taskTypeToken, taskStateToken,
            filterStates, description, message, assigneeGuid, creatorGuid, parameters);

        bool isReadAction = A365Helpers.IsTaskReadAction(action);
        var notes = new List<string>();
        var warnings = new List<string>();
        SessionAccountInfo acct = AccountAndLicenseProbe.Read(client);
        IEDMS_DXPServerManager? srvMgr = null;
        IEDMS_TaskService? taskSvc = null;

        try { srvMgr = EdpUtils.GetDXPServerManager(); }
        catch (Exception ex) { warnings.Add("DXPServerManager unavailable: " + A365Helpers.SanitizeServerError(ex.Message)); }

        bool connected = acct.WorkspaceConnected;
        if (srvMgr != null)
        {
            try
            {
                connected = connected || srvMgr.IsConnected();
                if (acct.A365SignedIn && connected)
                {
                    taskSvc = srvMgr.GetTaskService();
                }
            }
            catch (Exception ex)
            {
                warnings.Add("TaskService unavailable: " + A365Helpers.SanitizeServerError(ex.Message));
            }
        }

        bool cachedOnly = !acct.A365SignedIn || !connected || taskSvc == null;
        if (cachedOnly && !isReadAction && !dryRun)
        {
            throw new OperationException(
                409,
                "a365_offline",
                "Cannot execute manage_a365_tasks(" + action + "): Altium 365 workspace is disconnected or signed out.");
        }

        var userCache = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var tasks = new List<TaskRecord>();
        TaskRecord? singleTask = null;
        List<TaskStreamRecord>? streamOut = null;
        List<(string Guid, string Name)>? attachmentsOut = null;
        List<TaskUserActionRecord>? possibleActionsOut = null;
        int totalCount = 0;
        int returnedCount = 0;
        bool truncated = false;
        bool mutated = false;

        if (cachedOnly)
        {
            warnings.Add("Altium 365 workspace is disconnected or signed out; returning cached_only=true without triggering sign-in dialogs.");
            if (!isReadAction && dryRun)
            {
                notes.Add("Dry-run validated manage_a365_tasks(" + action + ") input locally while offline; no server mutation executed.");
            }
        }
        else if (taskSvc != null)
        {
            switch (action)
            {
                case "list_lifecycle_tasks":
                case "list_part_requests":
                {
                    try
                    {
                        IEDMS_TaskSearchParams sp = taskSvc.CreateSearchParams();
                        sp.SetPageIndex(pageIndex);
                        sp.SetItemsPerPage(limit);
                        sp.SetForCurrentUser(forCurrentUser);
                        sp.SetTaskType(action == "list_lifecycle_tasks"
                            ? TTaskType.ttLyfeCycleChangeRequest
                            : TTaskType.ttPartRequest);
                        if (!string.IsNullOrWhiteSpace(objectGuid)) sp.SetObjectGUID(objectGuid!);
                        if (!string.IsNullOrWhiteSpace(assigneeGuid)) sp.SetAssigneeUserGuid(assigneeGuid!);
                        if (!string.IsNullOrWhiteSpace(creatorGuid)) sp.SetCreatorGuid(creatorGuid!);
                        if (query.Length > 0) sp.SetSearchValue(query);
                        if (filterStates.Count > 0)
                        {
                            var parsedStates = new List<TTaskStateType>();
                            foreach (string st in filterStates)
                            {
                                if (TryParseTaskState(st, out TTaskStateType parsedState))
                                {
                                    parsedStates.Add(parsedState);
                                }
                            }

                            if (parsedStates.Count > 0)
                            {
                                // .ctor(TTaskStateType[]) is ABI-identical across AD25.8, Altium 26.1-26.11, and Altium 26.12.2+.
                                sp.SetTaskStates(new TTaskStateTypes(parsedStates.ToArray()));
                            }
                        }

                        bool ok;
                        rt_basic.IInterfaceList? rawList;
                        string errMsg;
                        if (action == "list_lifecycle_tasks")
                        {
                            ok = taskSvc.GetLifecycleTasks(out rawList, out errMsg, ref sp, includeStream);
                        }
                        else
                        {
                            ok = taskSvc.GetPartRequestTasks(out rawList, out errMsg, ref sp);
                        }

                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add(action + ": " + A365Helpers.SanitizeServerError(errMsg));
                        else if (!ok) warnings.Add(action + " returned false without an error message.");

                        try { totalCount = Math.Max(0, sp.GetTotalRecords()); } catch { }

                        List<IEDMS_TaskBase> rawTasks = AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskBase>(rawList);
                        int streamBudget = MaxTotalStreamEntriesPerList;
                        bool streamBudgetExhausted = false;
                        foreach (IEDMS_TaskBase t in rawTasks.Take(limit))
                        {
                            try
                            {
                                tasks.Add(ReadTaskRecord(t, srvMgr, userCache, includeStream, ref streamBudget, ref streamBudgetExhausted));
                            }
                            catch (Exception ex)
                            {
                                warnings.Add("Skipped unreadable A365 task entry: " + A365Helpers.SanitizeServerError(ex.Message));
                            }
                        }

                        if (streamBudgetExhausted)
                        {
                            warnings.Add($"Capped total embedded stream entries across listed tasks at {MaxTotalStreamEntriesPerList}; use action=get_stream(task_guid=...) for full task streams.");
                        }

                        returnedCount = tasks.Count;
                        int observedTotal = Math.Max((pageIndex * limit) + rawTasks.Count, (pageIndex * limit) + returnedCount);
                        if (totalCount < observedTotal) totalCount = observedTotal;
                        truncated = rawTasks.Count > limit || totalCount > (pageIndex * limit) + returnedCount;
                    }
                    catch (Exception ex)
                    {
                        warnings.Add(action + " failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "get_stream":
                {
                    streamOut = new List<TaskStreamRecord>();
                    attachmentsOut = new List<(string, string)>();
                    try
                    {
                        bool ok = taskSvc.GetTaskStream(taskGuid!, out IEDMS_TaskStreamList? sList, out string sErr);
                        if (!string.IsNullOrWhiteSpace(sErr)) warnings.Add("GetTaskStream: " + A365Helpers.SanitizeServerError(sErr));
                        else if (!ok) warnings.Add("GetTaskStream returned false without an error message.");

                        List<IEDMS_TaskStreamItem> entries = AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskStreamItem>(sList);
                        totalCount = entries.Count;
                        if (entries.Count > MaxStreamEntriesReturned)
                        {
                            truncated = true;
                            warnings.Add($"Truncated task stream from {entries.Count} to {MaxStreamEntriesReturned} entries.");
                        }

                        foreach (IEDMS_TaskStreamItem item in entries.Take(MaxStreamEntriesReturned))
                        {
                            try { streamOut.Add(ReadStreamItem(item, srvMgr, userCache)); }
                            catch (Exception ex) { warnings.Add("Skipped unreadable stream item: " + A365Helpers.SanitizeServerError(ex.Message)); }
                        }

                        returnedCount = streamOut.Count;
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("GetTaskStream failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    try
                    {
                        bool attOk = taskSvc.GetAttachmentsList(taskGuid!, out IEDMS_DictionaryWideString? attDict, out string attErr);
                        if (!string.IsNullOrWhiteSpace(attErr)) warnings.Add("GetAttachmentsList: " + A365Helpers.SanitizeServerError(attErr));
                        else if (attOk && attDict != null)
                        {
                            List<IEDMS_PairWideString> pairs = AltiumSdkCompat.ReadInterfaceList<IEDMS_PairWideString>(attDict);
                            if (pairs.Count > MaxAttachmentsReturned)
                            {
                                warnings.Add($"Truncated task attachments from {pairs.Count} to {MaxAttachmentsReturned} entries.");
                            }

                            foreach (IEDMS_PairWideString p in pairs.Take(MaxAttachmentsReturned))
                            {
                                try
                                {
                                    attachmentsOut.Add((
                                        CleanGuidOrEmpty(() => p.GetKey()),
                                        (p.GetValue() ?? string.Empty).Trim()));
                                }
                                catch { }
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("Could not read task attachments: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "get_possible_actions":
                {
                    possibleActionsOut = new List<TaskUserActionRecord>();
                    try
                    {
                        TTaskType tt = ParseTaskType(taskTypeToken ?? "lifecycle");
                        bool ok = taskSvc.GetPossibleActions(objectGuid!, tt, out IEDMS_TaskUserActionList? actList, out string errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("GetPossibleActions: " + A365Helpers.SanitizeServerError(errMsg));
                        else if (!ok) warnings.Add("GetPossibleActions returned false without an error message.");

                        List<IEDMS_TaskUserAction> rawActs = AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskUserAction>(actList);
                        totalCount = rawActs.Count;
                        if (rawActs.Count > MaxPossibleActionsReturned)
                        {
                            truncated = true;
                            warnings.Add($"Truncated possible actions from {rawActs.Count} to {MaxPossibleActionsReturned} entries.");
                        }

                        foreach (IEDMS_TaskUserAction a in rawActs.Take(MaxPossibleActionsReturned))
                        {
                            try
                            {
                                var pList = ReadTaskAttributes(a.GetParameters());
                                possibleActionsOut.Add(new TaskUserActionRecord(
                                    A365Helpers.CanonicalTaskUserAction(a.GetActionType().ToString()),
                                    CleanGuidOrEmpty(() => a.GetObjectGUID()),
                                    pList));
                            }
                            catch (Exception ex)
                            {
                                warnings.Add("Skipped unreadable task action: " + A365Helpers.SanitizeServerError(ex.Message));
                            }
                        }

                        returnedCount = possibleActionsOut.Count;
                    }
                    catch (Exception ex)
                    {
                        warnings.Add("GetPossibleActions failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "create":
                {
                    if (dryRun)
                    {
                        notes.Add(!string.IsNullOrWhiteSpace(transitionGuid)
                            ? $"Dry-run: would create lifecycle change request for object_guid={objectGuid} using transition_guid={transitionGuid}."
                            : $"Dry-run: would create {taskTypeToken ?? "part_request"} task via AddTaskBaseExt.");
                        break;
                    }

                    try
                    {
                        if (!string.IsNullOrWhiteSpace(transitionGuid))
                        {
                            bool ok = taskSvc.AddTask(objectGuid!, transitionGuid!, description ?? string.Empty, out string errMsg);
                            if (!ok)
                            {
                                throw new OperationException(
                                    409,
                                    "a365_task_failed",
                                    "AddTask failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "task service returned false"));
                            }

                            if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("AddTask warning: " + A365Helpers.SanitizeServerError(errMsg));
                            mutated = true;
                            notes.Add($"Created lifecycle change request for revision {objectGuid} with transition {transitionGuid}.");
                        }
                        else
                        {
                            IEDMS_TaskBase tb = taskSvc.CreateTaskBase();
                            tb.SetTaskType(ParseTaskType(taskTypeToken ?? "part_request"));
                            if (!string.IsNullOrWhiteSpace(objectGuid)) tb.SetObjectGUID(objectGuid!);
                            if (description != null) tb.SetDescription(description);
                            if (!string.IsNullOrWhiteSpace(assigneeGuid)) tb.SetAssigneeGUID(assigneeGuid!);
                            ApplyTaskParameters(tb.GetParameters(), parameters, warnings);

                            bool ok = taskSvc.AddTaskBaseExt(tb, out IEDMS_TaskExt? created, out string errMsg);
                            if (!ok)
                            {
                                throw new OperationException(
                                    409,
                                    "a365_task_failed",
                                    "AddTaskBaseExt failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "task service returned false"));
                            }

                            if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("AddTaskBaseExt warning: " + A365Helpers.SanitizeServerError(errMsg));
                            mutated = true;
                            if (created != null)
                            {
                                int dummyBudget = 0;
                                bool dummyExhausted = false;
                                singleTask = ReadTaskRecord(created, srvMgr, userCache, includeStream: false, ref dummyBudget, ref dummyExhausted);
                                totalCount = 1;
                                returnedCount = 1;
                            }

                            notes.Add("Created A365 task" + (singleTask != null && singleTask.Guid.Length > 0 ? " " + singleTask.Guid : string.Empty) + ".");
                        }
                    }
                    catch (OperationException) { throw; }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "a365_task_failed", "Task creation failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "update":
                {
                    // Pre-load the existing task so UpdateTaskBaseExt never clobbers omitted DTO fields!
                    IEDMS_TaskBase? existing = FindExistingTaskByGuid(taskSvc, taskGuid!, taskTypeToken, warnings);
                    if (existing == null)
                    {
                        throw OperationException.NotFound(
                            "a365_task_not_found",
                            "Could not find existing A365 task " + taskGuid + " to update (pass task_type if known).");
                    }

                    if (dryRun)
                    {
                        notes.Add($"Dry-run: located existing task {taskGuid} ({A365Helpers.CanonicalTaskType(SafeStr(() => existing.GetTaskType().ToString()))}) and would update requested fields.");
                        int dummyBudget = 0;
                        bool dummyExhausted = false;
                        singleTask = ReadTaskRecord(existing, srvMgr, userCache, includeStream: false, ref dummyBudget, ref dummyExhausted);
                        totalCount = 1;
                        returnedCount = 1;
                        break;
                    }

                    try
                    {
                        if (!string.IsNullOrWhiteSpace(taskTypeToken)) existing.SetTaskType(ParseTaskType(taskTypeToken!));
                        if (!string.IsNullOrWhiteSpace(objectGuid)) existing.SetObjectGUID(objectGuid!);
                        if (description != null) existing.SetDescription(description);
                        if (!string.IsNullOrWhiteSpace(assigneeGuid)) existing.SetAssigneeGUID(assigneeGuid!);
                        if (!string.IsNullOrWhiteSpace(taskStateToken) && TryParseTaskState(taskStateToken!, out TTaskStateType st))
                        {
                            existing.SetTaskState(st);
                        }

                        ApplyTaskParameters(existing.GetParameters(), parameters, warnings);

                        bool ok = taskSvc.UpdateTaskBaseExt(existing, out IEDMS_TaskExt? updated, out string errMsg);
                        if (!ok)
                        {
                            throw new OperationException(
                                409,
                                "a365_task_failed",
                                "UpdateTaskBaseExt failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "task service returned false"));
                        }

                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("UpdateTaskBaseExt warning: " + A365Helpers.SanitizeServerError(errMsg));
                        mutated = true;
                        if (updated != null)
                        {
                            int dummyBudget = 0;
                            bool dummyExhausted = false;
                            singleTask = ReadTaskRecord(updated, srvMgr, userCache, includeStream: false, ref dummyBudget, ref dummyExhausted);
                            totalCount = 1;
                            returnedCount = 1;
                        }

                        notes.Add($"Updated A365 task {taskGuid}.");
                    }
                    catch (OperationException) { throw; }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "a365_task_failed", "Task update failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "add_comment":
                {
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would post comment to A365 task {taskGuid}.");
                        break;
                    }

                    try
                    {
                        bool ok = taskSvc.AddComment(taskGuid!, message!.Trim(), out string errMsg);
                        if (!ok)
                        {
                            throw new OperationException(
                                409,
                                "a365_task_failed",
                                "AddComment failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "task service returned false"));
                        }

                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("AddComment warning: " + A365Helpers.SanitizeServerError(errMsg));
                        mutated = true;
                        notes.Add($"Added comment to A365 task {taskGuid}.");
                    }
                    catch (OperationException) { throw; }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "a365_task_failed", "AddComment failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }

                case "approve":
                case "reject":
                case "cancel":
                {
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would {action} A365 task {taskGuid}.");
                        break;
                    }

                    try
                    {
                        string reason = description ?? string.Empty;
                        string errMsg;
                        bool ok = action switch
                        {
                            "approve" => taskSvc.ApproveTask(taskGuid!, reason, out errMsg),
                            "reject" => taskSvc.RejectTask(taskGuid!, reason, out errMsg),
                            _ => taskSvc.CancelTask(taskGuid!, reason, out errMsg),
                        };

                        if (!ok)
                        {
                            throw new OperationException(
                                409,
                                "a365_task_failed",
                                action + " task failed: " + A365Helpers.FirstNonEmpty(A365Helpers.SanitizeServerError(errMsg), "task service returned false"));
                        }

                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add(action + " task warning: " + A365Helpers.SanitizeServerError(errMsg));
                        mutated = true;
                        notes.Add($"Executed {action} on A365 task {taskGuid}.");
                    }
                    catch (OperationException) { throw; }
                    catch (Exception ex)
                    {
                        throw new OperationException(409, "a365_task_failed", action + " task failed: " + A365Helpers.SanitizeServerError(ex.Message));
                    }

                    break;
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.a365_tasks");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteNumber("page_index", pageIndex);
        json.WriteNumber("total_count", totalCount);
        json.WriteNumber("returned", returnedCount);
        json.WriteBoolean("truncated", truncated);

        json.WriteStartArray("tasks");
        foreach (TaskRecord t in tasks) WriteTaskRecord(json, t);
        json.WriteEndArray();

        if (singleTask != null)
        {
            json.WritePropertyName("task");
            WriteTaskRecord(json, singleTask);
        }

        if (streamOut != null)
        {
            json.WriteStartArray("stream");
            foreach (TaskStreamRecord s in streamOut) WriteStreamRecord(json, s);
            json.WriteEndArray();
        }

        if (attachmentsOut != null)
        {
            json.WriteStartArray("attachments");
            foreach ((string ag, string an) in attachmentsOut)
            {
                json.WriteStartObject();
                json.WriteString("guid", ag);
                json.WriteString("name", an);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        if (possibleActionsOut != null)
        {
            json.WriteStartArray("possible_actions");
            foreach (TaskUserActionRecord a in possibleActionsOut)
            {
                json.WriteStartObject();
                json.WriteString("action_type", a.ActionType);
                json.WriteString("object_guid", a.ObjectGuid);
                WriteNameValues(json, "parameters", a.Parameters);
                json.WriteEndObject();
            }

            json.WriteEndArray();
        }

        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static IEDMS_TaskBase? FindExistingTaskByGuid(
        IEDMS_TaskService taskSvc,
        string taskGuid,
        string? taskTypeHint,
        List<string> warnings)
    {
        bool searchLifecycle = string.IsNullOrWhiteSpace(taskTypeHint) || taskTypeHint == "lifecycle";
        bool searchPartReq = string.IsNullOrWhiteSpace(taskTypeHint) || taskTypeHint == "part_request";

        if (searchLifecycle)
        {
            IEDMS_TaskBase? found = ScanTaskListForGuid(taskSvc, isLifecycle: true, taskGuid, warnings);
            if (found != null) return found;
        }

        if (searchPartReq)
        {
            IEDMS_TaskBase? found = ScanTaskListForGuid(taskSvc, isLifecycle: false, taskGuid, warnings);
            if (found != null) return found;
        }

        return null;
    }

    private static IEDMS_TaskBase? ScanTaskListForGuid(
        IEDMS_TaskService taskSvc,
        bool isLifecycle,
        string taskGuid,
        List<string> warnings)
    {
        const int pageSize = 100;
        for (int page = 0; page < MaxTaskLookupPages; page++)
        {
            try
            {
                IEDMS_TaskSearchParams sp = taskSvc.CreateSearchParams();
                sp.SetPageIndex(page);
                sp.SetItemsPerPage(pageSize);
                sp.SetForCurrentUser(false);
                sp.SetTaskType(isLifecycle ? TTaskType.ttLyfeCycleChangeRequest : TTaskType.ttPartRequest);

                rt_basic.IInterfaceList? rawList;
                string errMsg;
                bool ok = isLifecycle
                    ? taskSvc.GetLifecycleTasks(out rawList, out errMsg, ref sp, false)
                    : taskSvc.GetPartRequestTasks(out rawList, out errMsg, ref sp);
                if (!ok) break;

                List<IEDMS_TaskBase> items = AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskBase>(rawList);
                foreach (IEDMS_TaskBase item in items)
                {
                    if (A365Helpers.SameGuid(CleanGuidOrEmpty(() => item.GetGUID()), taskGuid))
                    {
                        return item;
                    }
                }

                if (items.Count < pageSize) break;
            }
            catch (Exception ex)
            {
                warnings.Add("Task lookup scan warning: " + A365Helpers.SanitizeServerError(ex.Message));
                break;
            }
        }

        return null;
    }

    private static void ValidateTaskActionInput(
        string action,
        string? taskGuid,
        string? objectGuid,
        string? transitionGuid,
        string? taskTypeToken,
        string? taskStateToken,
        List<string> filterStates,
        string? description,
        string? message,
        string? assigneeGuid,
        string? creatorGuid,
        List<(string Name, string Value)> parameters)
    {
        // Validate any supplied GUID fields unconditionally
        ValidateOptionalGuid("task_guid", taskGuid);
        ValidateOptionalGuid("object_guid", objectGuid);
        ValidateOptionalGuid("transition_guid", transitionGuid);
        ValidateOptionalGuid("assignee_guid", assigneeGuid);
        ValidateOptionalGuid("creator_guid", creatorGuid);

        foreach (string st in filterStates)
        {
            if (!TryParseTaskState(st, out _))
            {
                throw OperationException.BadInput("Unsupported task_states entry " + SchEdit.Quote(st) + ".");
            }
        }

        if (action is "get_stream" or "update" or "add_comment" or "approve" or "reject" or "cancel")
        {
            if (string.IsNullOrWhiteSpace(taskGuid))
            {
                throw OperationException.BadInput("task_guid is required for action=" + action + ".");
            }
        }

        if (action == "get_possible_actions" && string.IsNullOrWhiteSpace(objectGuid))
        {
            throw OperationException.BadInput("object_guid is required for action=get_possible_actions.");
        }

        if (action == "add_comment" && string.IsNullOrWhiteSpace(message))
        {
            throw OperationException.BadInput("message is required for action=add_comment.");
        }

        if (!string.IsNullOrWhiteSpace(taskTypeToken) && taskTypeToken is not ("lifecycle" or "part_request"))
        {
            throw OperationException.BadInput("Unsupported task_type " + SchEdit.Quote(taskTypeToken) + "; use lifecycle or part_request.");
        }

        if (!string.IsNullOrWhiteSpace(taskStateToken) && !TryParseTaskState(taskStateToken!, out _))
        {
            throw OperationException.BadInput("Unsupported task_state " + SchEdit.Quote(taskStateToken) + ".");
        }

        if (action == "create")
        {
            bool hasTransition = !string.IsNullOrWhiteSpace(transitionGuid);
            if (taskTypeToken == "part_request" && hasTransition)
            {
                throw OperationException.BadInput("transition_guid is only valid for lifecycle tasks, not task_type=\"part_request\".");
            }

            if (taskTypeToken == "lifecycle" && !hasTransition)
            {
                throw OperationException.BadInput("transition_guid and object_guid (item revision GUID) are required when creating a lifecycle task.");
            }

            if (hasTransition)
            {
                if (string.IsNullOrWhiteSpace(objectGuid))
                {
                    throw OperationException.BadInput("object_guid (item revision GUID) is required when transition_guid is supplied on create.");
                }

                if (!string.IsNullOrWhiteSpace(assigneeGuid) || parameters.Count > 0)
                {
                    throw OperationException.BadInput("assignee_guid and parameters cannot be set on lifecycle transition creation (AddTask accepts object_guid, transition_guid, and description only).");
                }
            }
            else if (string.IsNullOrWhiteSpace(description) && parameters.Count == 0)
            {
                throw OperationException.BadInput("Supply description or parameters (or object_guid + transition_guid for a lifecycle request) when action=create.");
            }
        }

        if (action == "update")
        {
            if (description == null &&
                string.IsNullOrWhiteSpace(assigneeGuid) &&
                string.IsNullOrWhiteSpace(taskStateToken) &&
                parameters.Count == 0)
            {
                throw OperationException.BadInput("Supply at least one of description, assignee_guid, task_state, or parameters for action=update.");
            }
        }
    }

    // -----------------------------------------------------------------------
    // manage_cloud_lifecycle
    // -----------------------------------------------------------------------

    private static void ManageCloudLifecycle(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        if (action is not ("list_transitions" or "transition_state" or "assign_tags" or "update_item_metadata"))
        {
            throw OperationException.BadInput("Unsupported manage_cloud_lifecycle action " + SchEdit.Quote(action) + ".");
        }

        string? requestedVaultGuid = ObjectEdits.Text(input, "vault_guid")?.Trim();
        string? itemGuidIn = ObjectEdits.Text(input, "item_guid")?.Trim();
        string? revGuidIn = ObjectEdits.Text(input, "revision_guid")?.Trim();
        string? hridIn = ObjectEdits.Text(input, "hrid")?.Trim();
        string? transitionGuidIn = ObjectEdits.Text(input, "transition_guid")?.Trim();
        string? targetStateIn = ObjectEdits.Text(input, "target_state")?.Trim();
        string? noteIn = ObjectEdits.Text(input, "note");
        List<string> tagGuidsIn = ReadStrictStringList(input, "tag_guids", 128);
        List<string> tagNamesIn = ReadStrictStringList(input, "tag_names", 256);
        string? tagFamilyGuidIn = ObjectEdits.Text(input, "tag_family_guid")?.Trim();
        bool createMissingTags = ObjectEdits.Flag(input, "create_missing_tags") ?? false;
        bool replaceExisting = ObjectEdits.Flag(input, "replace_existing") ?? false;
        bool includeAvailableTags = ObjectEdits.Flag(input, "include_available_tags") ?? false;
        string? descriptionIn = ObjectEdits.Text(input, "description");
        string? revCommentIn = ObjectEdits.Text(input, "revision_comment");
        string? revDescIn = ObjectEdits.Text(input, "revision_description");
        List<(string Name, string Value)> parametersIn = ReadStrictNameValueList(input, "parameters");
        List<string> removeParamsIn = ReadStrictStringList(input, "remove_parameters", 256);
        string paramTarget = (ObjectEdits.Text(input, "parameter_target") ?? "revision").Trim().ToLowerInvariant();
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        // Unconditional validation BEFORE connectivity check (applies equally to online/offline & dry_run)
        ValidateOptionalGuid("vault_guid", requestedVaultGuid);
        ValidateOptionalGuid("item_guid", itemGuidIn);
        ValidateOptionalGuid("revision_guid", revGuidIn);
        ValidateOptionalGuid("transition_guid", transitionGuidIn);
        ValidateOptionalGuid("tag_family_guid", tagFamilyGuidIn);
        foreach (string tg in tagGuidsIn)
        {
            if (!A365Helpers.IsValidNonZeroGuid(tg))
            {
                throw OperationException.BadInput("Invalid tag_guids entry " + SchEdit.Quote(tg) + "; expected a non-zero GUID.");
            }
        }

        if (string.IsNullOrWhiteSpace(itemGuidIn) &&
            string.IsNullOrWhiteSpace(revGuidIn) &&
            string.IsNullOrWhiteSpace(hridIn))
        {
            throw OperationException.BadInput("Supply at least one of item_guid, revision_guid, or hrid for manage_cloud_lifecycle.");
        }

        if (paramTarget is not ("revision" or "item"))
        {
            throw OperationException.BadInput("parameter_target must be \"revision\" or \"item\".");
        }

        if (action == "transition_state" &&
            string.IsNullOrWhiteSpace(transitionGuidIn) &&
            string.IsNullOrWhiteSpace(targetStateIn))
        {
            throw OperationException.BadInput("Supply transition_guid or target_state for action=transition_state.");
        }

        if (action == "assign_tags")
        {
            // Never allow empty tag list (AssignItemTags takes no ItemGUID and cannot clear tags safely).
            if (tagGuidsIn.Count == 0 && tagNamesIn.Count == 0)
            {
                throw OperationException.BadInput("Supply at least one tag_guids or tag_names entry for action=assign_tags.");
            }

            if (createMissingTags && tagNamesIn.Count > 0 && string.IsNullOrWhiteSpace(tagFamilyGuidIn))
            {
                throw OperationException.BadInput("tag_family_guid is required when create_missing_tags=true with tag_names.");
            }
        }

        if (action == "update_item_metadata")
        {
            bool anyChange = descriptionIn != null || revCommentIn != null || revDescIn != null ||
                parametersIn.Count > 0 || removeParamsIn.Count > 0;
            if (!anyChange)
            {
                throw OperationException.BadInput("Supply at least one of description, revision_comment, revision_description, parameters, or remove_parameters for action=update_item_metadata.");
            }
        }

        bool isReadAction = A365Helpers.IsLifecycleReadAction(action);
        var notes = new List<string>();
        var warnings = new List<string>();
        (SessionAccountInfo acct, IEDMS_Vault? vault, bool connected, bool cachedOnly) =
            A365ReadOperations.ResolveVaultContext(client, requestedVaultGuid, warnings);

        if (!isReadAction && !dryRun && !string.IsNullOrWhiteSpace(requestedVaultGuid) && vault == null && acct.A365SignedIn)
        {
            throw OperationException.NotFound(
                "cloud_vault_not_found",
                "Requested vault_guid " + requestedVaultGuid + " was not found in installed vaults.");
        }

        if (cachedOnly && !isReadAction && !dryRun)
        {
            throw new OperationException(
                409,
                "a365_offline",
                "Cannot execute manage_cloud_lifecycle(" + action + "): Altium 365 workspace is disconnected or signed out.");
        }

        string vaultGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => vault?.GetVaultGUID()), requestedVaultGuid);
        string resolvedItemGuid = itemGuidIn ?? string.Empty;
        string resolvedRevGuid = revGuidIn ?? string.Empty;
        string resolvedHrid = hridIn ?? string.Empty;
        string lcDefGuid = string.Empty;
        string curStateGuid = string.Empty;
        string curStateName = string.Empty;
        string? newStateGuid = null;
        string? newStateName = null;
        string? stateChangeGuid = null;
        bool mutated = false;
        var transitions = new List<TransitionRecord>();
        var possibleTaskActions = new List<string>();
        var tags = new List<TagRecord>();
        List<TagRecord>? availableTags = null;

        if (cachedOnly || vault == null)
        {
            warnings.Add("Altium 365 / Enterprise Workspace is disconnected or signed out; returning cached_only=true without triggering sign-in dialogs.");
            if (!isReadAction && dryRun)
            {
                notes.Add("Dry-run validated manage_cloud_lifecycle(" + action + ") input locally while offline; no vault mutation executed.");
            }
        }
        else
        {
            (IULB_Item? item, IULB_ItemRevision? rev) =
                A365ReadOperations.ResolveItemAndRevision(vault, itemGuidIn, revGuidIn, hridIn, warnings);
            if (item == null && rev == null)
            {
                throw OperationException.NotFound(
                    "cloud_item_not_found",
                    "No Altium 365 item or revision matched the supplied identifier in vault " + vaultGuid + ".");
            }

            resolvedItemGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => item?.GetGUID()), CleanGuidOrEmpty(() => rev?.GetItemGUID()), resolvedItemGuid);
            resolvedRevGuid = A365Helpers.FirstNonEmpty(CleanGuidOrEmpty(() => rev?.GetGUID()), resolvedRevGuid);
            resolvedHrid = A365Helpers.FirstNonEmpty(SafeStr(() => rev?.GetHRID()), SafeStr(() => item?.GetHRID()), resolvedHrid);
            if (item != null) lcDefGuid = CleanGuidOrEmpty(() => item.GetLifeCycleDefinitionGUID());

            Dictionary<string, string> stateMap = A365ReadOperations.BuildLifecycleStateNameMap(vault, warnings);
            if (rev != null)
            {
                curStateGuid = CleanGuidOrEmpty(() => rev.GetLifeCycleStateGUID());
                curStateName = A365ReadOperations.ResolveLifecycleName(curStateGuid, stateMap);
                if (lcDefGuid.Length == 0 && curStateGuid.Length > 0)
                {
                    lcDefGuid = CleanGuidOrEmpty(() => vault.LifeCycleStateByGUID(curStateGuid)?.GetDefinitionGUID());
                }
            }

            if (rev != null)
            {
                CollectOutgoingTransitions(vault, lcDefGuid, curStateGuid, stateMap, transitions, warnings);
                CollectPossibleLifecycleTaskActions(vaultGuid, resolvedRevGuid, possibleTaskActions, warnings);
            }

            if (!string.IsNullOrWhiteSpace(resolvedItemGuid))
            {
                ReadItemAssignedTags(vault, resolvedItemGuid, tags, warnings);
            }

            if (includeAvailableTags || action == "assign_tags")
            {
                List<TagRecord> allWsTags = ReadWorkspaceTags(vault, warnings);
                if (includeAvailableTags) availableTags = allWsTags;

                if (action == "assign_tags")
                {
                    if (string.IsNullOrWhiteSpace(resolvedItemGuid))
                    {
                        throw OperationException.BadInput("Could not resolve parent item_guid for assign_tags.");
                    }

                    var targetTagGuids = new List<string>();
                    var seenGuids = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

                    foreach (string g in tagGuidsIn)
                    {
                        string norm = A365Helpers.NormalizeGuid(g);
                        if (seenGuids.Add(norm)) targetTagGuids.Add(g.Trim());
                    }

                    var missingNames = new List<string>();
                    var seenMissingNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    foreach (string name in tagNamesIn)
                    {
                        string trimmed = name.Trim();
                        TagRecord? match = allWsTags.FirstOrDefault(t => string.Equals(t.Hrid, trimmed, StringComparison.OrdinalIgnoreCase));
                        if (match != null)
                        {
                            if (seenGuids.Add(A365Helpers.NormalizeGuid(match.TagGuid))) targetTagGuids.Add(match.TagGuid);
                        }
                        else if (createMissingTags)
                        {
                            if (seenMissingNames.Add(trimmed)) missingNames.Add(trimmed);
                        }
                        else
                        {
                            throw OperationException.NotFound(
                                "cloud_tag_not_found",
                                "Workspace tag " + SchEdit.Quote(trimmed) + " was not found (pass create_missing_tags=true with tag_family_guid to create it).");
                        }
                    }

                    int plannedTotalTags = targetTagGuids.Count + missingNames.Count;
                    if (dryRun)
                    {
                        notes.Add($"Dry-run: would {(replaceExisting ? "replace" : "append")} {plannedTotalTags} tag(s) on item {resolvedItemGuid}" +
                            (missingNames.Count > 0 ? $" (creating {missingNames.Count} new tag(s) in family {tagFamilyGuidIn})" : string.Empty) + ".");
                    }
                    else
                    {
                        if (missingNames.Count > 0)
                        {
                            var newTags = new List<object>();
                            foreach (string mn in missingNames)
                            {
                                IULB_Tag nt = vault.CreateTag();
                                nt.SetHRID(mn);
                                nt.SetTagFamilyGUID(tagFamilyGuidIn!);
                                newTags.Add(nt);
                            }

                            IULB_TagsResult? addTagRes = vault.AddTags(RequireInterfaceList(newTags), A365ReadOperations.WaitOnlyFlags(), null, null);
                            CheckWriteResultOrThrow(addTagRes, addTagRes?.GetOutput(), "AddTags");
                            foreach (IULB_Tag created in AltiumSdkCompat.ReadInterfaceList<IULB_Tag>(addTagRes?.GetTags()))
                            {
                                string cg = CleanGuidOrEmpty(() => created.GetGUID());
                                if (cg.Length > 0 && seenGuids.Add(A365Helpers.NormalizeGuid(cg)))
                                {
                                    targetTagGuids.Add(cg);
                                }
                            }
                        }

                        if (targetTagGuids.Count == 0)
                        {
                            throw new OperationException(
                                409,
                                "a365_vault_write_failed",
                                "No valid tag GUIDs were resolved or created for assign_tags; aborting before calling vault tag assignment.");
                        }

                        var itemTags = new List<object>();
                        foreach (string tg in targetTagGuids)
                        {
                            IULB_ItemTag itTag = vault.CreateItemTag();
                            itTag.SetItemGUID(resolvedItemGuid);
                            itTag.SetTagGUID(tg);
                            itemTags.Add(itTag);
                        }

                        rt_basic.IInterfaceList itemTagsList = RequireInterfaceList(itemTags);
                        IULB_ItemTagsResult? assignRes = replaceExisting
                            ? vault.AssignItemTags(itemTagsList, A365ReadOperations.WaitOnlyFlags(), null, null)
                            : vault.AddItemTags(itemTagsList, A365ReadOperations.WaitOnlyFlags(), null, null);
                        CheckWriteResultOrThrow(assignRes, assignRes?.GetOutput(), replaceExisting ? "AssignItemTags" : "AddItemTags");
                        mutated = true;
                        notes.Add($"{(replaceExisting ? "Assigned" : "Added")} {targetTagGuids.Count} tag(s) on item {resolvedItemGuid}.");

                        tags.Clear();
                        ReadItemAssignedTags(vault, resolvedItemGuid, tags, warnings);
                    }
                }
            }

            if (action == "transition_state")
            {
                if (rev == null || string.IsNullOrWhiteSpace(resolvedRevGuid))
                {
                    throw OperationException.BadInput("Could not resolve a target item revision for transition_state.");
                }

                if (lcDefGuid.Length == 0 || curStateGuid.Length == 0)
                {
                    throw new OperationException(
                        409,
                        "a365_lifecycle_unknown",
                        "Could not resolve lifecycle definition or current state for revision " + resolvedRevGuid + "; refusing unsafe transition.");
                }

                TransitionRecord? selected = ResolveRequestedTransition(transitions, transitionGuidIn, targetStateIn);
                if (selected == null)
                {
                    string availableSummary = transitions.Count == 0
                        ? "none"
                        : string.Join(", ", transitions.Take(10).Select(t => $"{t.ToState} ({t.TransitionGuid})"));
                    throw OperationException.BadInput(
                        "No valid outgoing lifecycle transition from current state " + SchEdit.Quote(A365Helpers.FirstNonEmpty(curStateName, curStateGuid)) +
                        " matched the requested transition_guid / target_state. Available transitions: " + availableSummary + ".");
                }

                newStateGuid = selected.ToStateGuid;
                newStateName = selected.ToState;

                bool directBlockedByWorkflow =
                    possibleTaskActions.Count > 0 &&
                    !possibleTaskActions.Contains("direct_change_transition", StringComparer.OrdinalIgnoreCase);

                if (dryRun)
                {
                    if (directBlockedByWorkflow)
                    {
                        warnings.Add($"Workspace lifecycle workflow does not permit direct transition on {resolvedRevGuid} (allowed task actions: {string.Join(", ", possibleTaskActions)}); use manage_a365_tasks(action=\"create\", object_guid=\"{resolvedRevGuid}\", transition_guid=\"{selected.TransitionGuid}\") instead.");
                    }

                    notes.Add($"Dry-run: would transition revision {resolvedRevGuid} ({resolvedHrid}) from {curStateName} -> {selected.ToState} via transition {selected.TransitionGuid}.");
                }
                else
                {
                    if (directBlockedByWorkflow)
                    {
                        throw new OperationException(
                            409,
                            "a365_lifecycle_approval_required",
                            $"Direct lifecycle transition is not permitted by workspace policy on revision {resolvedRevGuid} (allowed task actions: {string.Join(", ", possibleTaskActions)}). Create an approval task with manage_a365_tasks(action=\"create\", object_guid=\"{resolvedRevGuid}\", transition_guid=\"{selected.TransitionGuid}\").");
                    }

                    IULB_LifeCycleStateChange change = vault.CreateLifeCycleStateChange();
                    change.SetItemRevisionGUID(resolvedRevGuid);
                    change.SetStateTransitionGUID(selected.TransitionGuid);
                    change.SetStateAfterGUID(selected.ToStateGuid);
                    if (!string.IsNullOrWhiteSpace(noteIn)) change.SetNote(noteIn!.Trim());

                    IULB_LifeCycleStateChangesResult? res = vault.AddLifeCycleStateChanges(
                        RequireInterfaceList(new object[] { change }),
                        A365ReadOperations.WaitOnlyFlags(),
                        null,
                        null);
                    CheckWriteResultOrThrow(res, res?.GetOutput(), "AddLifeCycleStateChanges");

                    List<IULB_LifeCycleStateChange> createdChanges = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleStateChange>(res?.GetLifeCycleStateChanges());
                    if (createdChanges.Count > 0)
                    {
                        stateChangeGuid = CleanGuidOrEmpty(() => createdChanges[0].GetGUID());
                    }

                    mutated = true;
                    notes.Add($"Transitioned revision {resolvedRevGuid} from {curStateName} to {selected.ToState}.");
                }
            }
            else if (action == "update_item_metadata")
            {
                bool touchItem = descriptionIn != null || (paramTarget == "item" && (parametersIn.Count > 0 || removeParamsIn.Count > 0));
                bool touchRev = revCommentIn != null || revDescIn != null || (paramTarget == "revision" && (parametersIn.Count > 0 || removeParamsIn.Count > 0));

                if (touchItem && item == null)
                {
                    throw OperationException.BadInput("Could not resolve cloud item record for item-level metadata update.");
                }

                if (touchRev && rev == null)
                {
                    throw OperationException.BadInput("Could not resolve cloud item revision record for revision-level metadata update.");
                }

                if (touchItem && item != null && !SafeCanUpdateFailClosed(() => item.GetCanUpdate(), "item", warnings))
                {
                    throw new OperationException(409, "a365_permission_denied", "Current user does not have update permission on cloud item " + resolvedItemGuid + ".");
                }

                if (touchRev && rev != null && !SafeCanUpdateFailClosed(() => rev.GetCanUpdate(), "revision", warnings))
                {
                    throw new OperationException(409, "a365_permission_denied", "Current user does not have update permission on cloud item revision " + resolvedRevGuid + ".");
                }

                if (dryRun)
                {
                    if (touchItem)
                    {
                        notes.Add($"Dry-run: would update item {resolvedItemGuid} (description={(descriptionIn != null ? "set" : "unchanged")}, upsert_params={(paramTarget == "item" ? parametersIn.Count : 0)}, remove_params={(paramTarget == "item" ? removeParamsIn.Count : 0)}).");
                    }

                    if (touchRev)
                    {
                        notes.Add($"Dry-run: would update revision {resolvedRevGuid} (revision_comment={(revCommentIn != null ? "set" : "unchanged")}, revision_description={(revDescIn != null ? "set" : "unchanged")}, upsert_params={(paramTarget == "revision" ? parametersIn.Count : 0)}, remove_params={(paramTarget == "revision" ? removeParamsIn.Count : 0)}).");
                    }
                }
                else
                {
                    bool itemUpdated = false;
                    if (touchItem && item != null)
                    {
                        // Clone via Replicate() so a rejected write never dirties Altium's in-memory vault cache.
                        IULB_Item itemClone = item.Replicate() as IULB_Item
                            ?? throw new OperationException(500, "a365_replicate_failed", "Could not clone cloud item before update.");
                        int changeCount = 0;
                        if (descriptionIn != null) { itemClone.SetDescription(descriptionIn); changeCount++; }
                        if (paramTarget == "item")
                        {
                            changeCount += ApplyRecordParameters(
                                name => itemClone.IndexOfParameter(name),
                                idx => itemClone.DeleteParameter(idx),
                                (k, v) => itemClone.SetParameter(k, v),
                                parametersIn,
                                removeParamsIn,
                                warnings);
                        }

                        if (changeCount > 0)
                        {
                            IULB_ItemsResult? updRes = vault.UpdateItems(
                                RequireInterfaceList(new object[] { itemClone }),
                                A365ReadOperations.WaitOnlyFlags(),
                                null,
                                null);
                            CheckWriteResultOrThrow(updRes, updRes?.GetOutput(), "UpdateItems");
                            mutated = true;
                            itemUpdated = true;
                            notes.Add($"Updated cloud item {resolvedItemGuid} ({changeCount} change(s)).");
                        }
                        else
                        {
                            notes.Add($"No item-level fields or parameters changed on {resolvedItemGuid}; skipped UpdateItems.");
                        }
                    }

                    if (touchRev && rev != null)
                    {
                        try
                        {
                            IULB_ItemRevision revClone = rev.Replicate() as IULB_ItemRevision
                                ?? throw new OperationException(500, "a365_replicate_failed", "Could not clone cloud item revision before update.");
                            int changeCount = 0;
                            if (revCommentIn != null) { revClone.SetComment(revCommentIn); changeCount++; }
                            if (revDescIn != null) { revClone.SetDescription(revDescIn); changeCount++; }
                            if (paramTarget == "revision")
                            {
                                changeCount += ApplyRecordParameters(
                                    name => revClone.IndexOfParameter(name),
                                    idx => revClone.DeleteParameter(idx),
                                    (k, v) => revClone.SetParameter(k, v),
                                    parametersIn,
                                    removeParamsIn,
                                    warnings);
                            }

                            if (changeCount > 0)
                            {
                                IULB_ItemRevisionsResult? updRes = vault.UpdateItemRevisions(
                                    RequireInterfaceList(new object[] { revClone }),
                                    A365ReadOperations.WaitOnlyFlags(),
                                    null,
                                    null);
                                CheckWriteResultOrThrow(updRes, updRes?.GetOutput(), "UpdateItemRevisions");
                                mutated = true;
                                notes.Add($"Updated cloud item revision {resolvedRevGuid} ({changeCount} change(s)).");
                            }
                            else
                            {
                                notes.Add($"No revision-level fields or parameters changed on {resolvedRevGuid}; skipped UpdateItemRevisions.");
                            }
                        }
                        catch (OperationException ex) when (itemUpdated)
                        {
                            throw new OperationException(
                                ex.Status,
                                ex.Code,
                                ex.Message + $" (Note: item-level update on {resolvedItemGuid} was already committed.)");
                        }
                    }
                }
            }
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.cloud_lifecycle");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("action", action);
        json.WriteBoolean("signed_in", acct.A365SignedIn);
        json.WriteBoolean("connected", connected);
        json.WriteBoolean("cached_only", cachedOnly);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteBoolean("mutated", mutated);
        json.WriteString("vault_guid", vaultGuid);
        json.WriteString("item_guid", resolvedItemGuid);
        json.WriteString("revision_guid", resolvedRevGuid);
        json.WriteString("hrid", resolvedHrid);
        json.WriteString("lifecycle_definition_guid", lcDefGuid);
        json.WriteString("current_state_guid", curStateGuid);
        json.WriteString("current_state", curStateName);
        if (newStateGuid != null) json.WriteString("new_state_guid", newStateGuid);
        if (newStateName != null) json.WriteString("new_state", newStateName);
        if (stateChangeGuid != null) json.WriteString("state_change_guid", stateChangeGuid);

        json.WriteStartArray("transitions");
        foreach (TransitionRecord tr in transitions)
        {
            json.WriteStartObject();
            json.WriteString("transition_guid", tr.TransitionGuid);
            json.WriteString("hrid", tr.Hrid);
            json.WriteString("from_state_guid", tr.FromStateGuid);
            json.WriteString("from_state", tr.FromState);
            json.WriteString("to_state_guid", tr.ToStateGuid);
            json.WriteString("to_state", tr.ToState);
            json.WriteNumber("permission_type", tr.PermissionType);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        WriteStringArray(json, "possible_task_actions", possibleTaskActions);

        json.WriteStartArray("tags");
        foreach (TagRecord t in tags) WriteTagRecord(json, t);
        json.WriteEndArray();

        if (availableTags != null)
        {
            json.WriteStartArray("available_tags");
            foreach (TagRecord t in availableTags) WriteTagRecord(json, t);
            json.WriteEndArray();
        }

        WriteStringArray(json, "notes", notes);
        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    // -----------------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------------

    private static void CollectOutgoingTransitions(
        IEDMS_Vault vault,
        string lcDefGuid,
        string curStateGuid,
        Dictionary<string, string> stateMap,
        List<TransitionRecord> transitions,
        List<string> warnings)
    {
        if (string.IsNullOrWhiteSpace(lcDefGuid))
        {
            warnings.Add("Could not determine lifecycle definition GUID for item; outgoing transitions unavailable.");
            return;
        }

        try
        {
            IULB_LifeCycleDefinitionsResult? defRes = vault.GetAllLifeCycleDefinitions(A365ReadOperations.WaitOnlyFlags(), null, null);
            A365ReadOperations.CheckResultOutput(defRes?.GetOutput(), "GetAllLifeCycleDefinitions", warnings);
            List<IULB_LifeCycleDefinition> allDefs = AltiumSdkCompat.ReadInterfaceList<IULB_LifeCycleDefinition>(defRes?.GetLifeCycleDefinitions());

            foreach (IULB_LifeCycleDefinition def in allDefs)
            {
                if (!A365Helpers.SameGuid(CleanGuidOrEmpty(() => def.GetGUID()), lcDefGuid))
                {
                    continue;
                }

                // Filter by curStateGuid BEFORE applying the MaxTransitionsReturned cap.
                int totalTransitions = def.GetStateTransitionCount();
                for (int i = 0; i < totalTransitions; i++)
                {
                    try
                    {
                        IULB_LifeCycleStateTransition? tr = def.GetStateTransition(i);
                        if (tr == null) continue;
                        string fromGuid = CleanGuidOrEmpty(() => tr.GetStateBeforeGUID());
                        if (!string.IsNullOrWhiteSpace(curStateGuid) &&
                            !A365Helpers.SameGuid(fromGuid, curStateGuid))
                        {
                            continue;
                        }

                        if (transitions.Count >= MaxTransitionsReturned)
                        {
                            warnings.Add($"Truncated outgoing lifecycle transitions to {MaxTransitionsReturned} entries.");
                            return;
                        }

                        string toGuid = CleanGuidOrEmpty(() => tr.GetStateAfterGUID());
                        transitions.Add(new TransitionRecord(
                            CleanGuidOrEmpty(() => tr.GetGUID()),
                            (tr.GetHRID() ?? string.Empty).Trim(),
                            fromGuid,
                            A365ReadOperations.ResolveLifecycleName(fromGuid, stateMap),
                            toGuid,
                            A365ReadOperations.ResolveLifecycleName(toGuid, stateMap),
                            tr.GetPermissionType()));
                    }
                    catch { }
                }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read lifecycle transitions: " + A365Helpers.SanitizeServerError(ex.Message));
        }
    }

    private static void CollectPossibleLifecycleTaskActions(
        string vaultGuid,
        string revisionGuid,
        List<string> actionsOut,
        List<string> warnings)
    {
        if (string.IsNullOrWhiteSpace(revisionGuid)) return;
        try
        {
            IEDMS_DXPServerManager? dsm = EdpUtils.GetDXPServerManager();
            if (dsm == null || !dsm.IsConnected()) return;

            string primaryVaultGuid = CleanGuidOrEmpty(() => dsm.GetEnterpriseVault()?.GetVaultGUID());
            if (vaultGuid.Length > 0 && primaryVaultGuid.Length > 0 && !A365Helpers.SameGuid(vaultGuid, primaryVaultGuid))
            {
                warnings.Add("Skipping TaskService.GetPossibleActions for non-primary vault_guid " + vaultGuid + ".");
                return;
            }

            IEDMS_TaskService? taskSvc = dsm.GetTaskService();
            if (taskSvc == null) return;
            bool ok = taskSvc.GetPossibleActions(revisionGuid, TTaskType.ttLyfeCycleChangeRequest, out IEDMS_TaskUserActionList? list, out string err);
            if (!ok && !string.IsNullOrWhiteSpace(err))
            {
                warnings.Add("TaskService.GetPossibleActions: " + A365Helpers.SanitizeServerError(err));
                return;
            }

            var seen = new HashSet<string>(StringComparer.Ordinal);
            foreach (IEDMS_TaskUserAction a in AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskUserAction>(list))
            {
                try
                {
                    string tok = A365Helpers.CanonicalTaskUserAction(a.GetActionType().ToString());
                    if (seen.Add(tok)) actionsOut.Add(tok);
                }
                catch { }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("TaskService.GetPossibleActions failed: " + A365Helpers.SanitizeServerError(ex.Message));
        }
    }

    private static TransitionRecord? ResolveRequestedTransition(
        List<TransitionRecord> transitions,
        string? transitionGuid,
        string? targetState)
    {
        bool hasGuid = !string.IsNullOrWhiteSpace(transitionGuid);
        bool hasState = !string.IsNullOrWhiteSpace(targetState);

        if (hasGuid)
        {
            TransitionRecord? byGuid = transitions.FirstOrDefault(t => A365Helpers.SameGuid(t.TransitionGuid, transitionGuid));
            if (byGuid == null) return null;
            if (hasState)
            {
                string wanted = targetState!.Trim();
                bool stateMatches = A365Helpers.SameGuid(byGuid.ToStateGuid, wanted) ||
                    string.Equals(byGuid.ToState, wanted, StringComparison.OrdinalIgnoreCase);
                if (!stateMatches)
                {
                    throw OperationException.BadInput(
                        $"Requested transition_guid {transitionGuid} transitions to {SchEdit.Quote(byGuid.ToState)} ({byGuid.ToStateGuid}), which disagrees with target_state {SchEdit.Quote(wanted)}.");
                }
            }

            return byGuid;
        }

        if (hasState)
        {
            string wanted = targetState!.Trim();
            List<TransitionRecord> matches = transitions.Where(t =>
                A365Helpers.SameGuid(t.ToStateGuid, wanted) ||
                string.Equals(t.ToState, wanted, StringComparison.OrdinalIgnoreCase)).ToList();
            if (matches.Count > 1)
            {
                throw OperationException.BadInput(
                    "Multiple outgoing transitions lead to target_state " + SchEdit.Quote(wanted) +
                    "; specify transition_guid explicitly.");
            }

            return matches.FirstOrDefault();
        }

        return null;
    }

    private static void ReadItemAssignedTags(IEDMS_Vault vault, string itemGuid, List<TagRecord> tagsOut, List<string> warnings)
    {
        try
        {
            IULB_ItemTagsResult? res = vault.GetItemTags(itemGuid, string.Empty, A365ReadOperations.WaitOnlyFlags(), null, null);
            A365ReadOperations.CheckResultOutput(res?.GetOutput(), "GetItemTags", warnings);
            List<IULB_ItemTag> itemTags = AltiumSdkCompat.ReadInterfaceList<IULB_ItemTag>(res?.GetItemTags());
            foreach (IULB_ItemTag it in itemTags.Take(MaxTagsReturned))
            {
                try
                {
                    string tg = CleanGuidOrEmpty(() => it.GetTagGUID());
                    string hrid = (it.GetHRID() ?? string.Empty).Trim();
                    string fam = string.Empty;
                    string parent = string.Empty;
                    if (tg.Length > 0)
                    {
                        try
                        {
                            IULB_Tag? full = vault.TagByGUID(tg);
                            if (full != null)
                            {
                                hrid = A365Helpers.FirstNonEmpty(full.GetHRID(), hrid);
                                fam = CleanGuidOrEmpty(() => full.GetTagFamilyGUID());
                                parent = CleanGuidOrEmpty(() => full.GetParentTagGUID());
                            }
                        }
                        catch { }
                    }

                    tagsOut.Add(new TagRecord(tg, hrid, fam, parent));
                }
                catch { }
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not read item tags: " + A365Helpers.SanitizeServerError(ex.Message));
        }
    }

    private static List<TagRecord> ReadWorkspaceTags(IEDMS_Vault vault, List<string> warnings)
    {
        var result = new List<TagRecord>();
        var visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        bool truncated = false;
        try
        {
            IULB_TagsResult? res = vault.GetTagsByGUID(string.Empty, true, A365ReadOperations.WaitOnlyFlags(), null, null);
            A365ReadOperations.CheckResultOutput(res?.GetOutput(), "GetTagsByGUID", warnings);
            foreach (IULB_Tag t in AltiumSdkCompat.ReadInterfaceList<IULB_Tag>(res?.GetTags()))
            {
                FlattenTagTree(t, 0, result, visited, ref truncated);
                if (truncated) break;
            }

            if (truncated)
            {
                warnings.Add($"Truncated workspace tag catalog at {MaxAvailableTagsReturned} tags.");
            }
        }
        catch (Exception ex)
        {
            warnings.Add("Could not list workspace tags: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        return result;
    }

    private static void FlattenTagTree(
        IULB_Tag? tag,
        int depth,
        List<TagRecord> acc,
        HashSet<string> visited,
        ref bool truncated)
    {
        if (tag == null || depth > MaxTagTreeDepth || truncated) return;
        try
        {
            string guid = CleanGuidOrEmpty(() => tag.GetGUID());
            string norm = A365Helpers.NormalizeGuid(guid);
            if (norm.Length > 0 && !visited.Add(norm)) return;

            if (acc.Count >= MaxAvailableTagsReturned)
            {
                truncated = true;
                return;
            }

            acc.Add(new TagRecord(
                guid,
                (tag.GetHRID() ?? string.Empty).Trim(),
                CleanGuidOrEmpty(() => tag.GetTagFamilyGUID()),
                CleanGuidOrEmpty(() => tag.GetParentTagGUID())));

            int subCount = 0;
            try { subCount = tag.GetSubTagCount(); } catch { }
            for (int i = 0; i < subCount && !truncated; i++)
            {
                IULB_Tag? child = null;
                try { child = tag.GetSubTag(i); } catch { }
                if (child != null) FlattenTagTree(child, depth + 1, acc, visited, ref truncated);
            }
        }
        catch { }
    }

    private static void CheckWriteResultOrThrow(object? resultObj, IEDM_Result? output, string label)
    {
        if (resultObj == null || output == null)
        {
            throw new OperationException(409, "a365_vault_write_failed", label + " returned null result/output.");
        }

        bool ok = false;
        try
        {
            ok = output.GetSuccess();
        }
        catch (Exception ex)
        {
            throw new OperationException(
                409,
                "a365_vault_write_failed",
                label + " result check failed: " + A365Helpers.SanitizeServerError(ex.Message));
        }

        if (!ok)
        {
            string detail;
            try
            {
                detail = A365Helpers.FirstNonEmpty(
                    A365Helpers.SanitizeServerError(output.GetMessage()),
                    A365Helpers.SanitizeServerError(output.GetFaultCode()),
                    "unknown vault error");
            }
            catch
            {
                detail = "unknown vault error";
            }

            throw new OperationException(409, "a365_vault_write_failed", label + " failed: " + detail);
        }
    }

    private static rt_basic.IInterfaceList RequireInterfaceList(IEnumerable<object> items) =>
        AltiumSdkCompat.CreateInterfaceList(items)
            ?? throw new OperationException(500, "a365_list_adapter_unavailable", "Could not allocate Altium IInterfaceList adapter.");

    private static bool SafeCanUpdateFailClosed(Func<bool> getter, string targetKind, List<string> warnings)
    {
        try
        {
            return getter();
        }
        catch (Exception ex)
        {
            warnings.Add($"Could not verify update permission on cloud {targetKind}: " + A365Helpers.SanitizeServerError(ex.Message));
            return false;
        }
    }

    private static int ApplyRecordParameters(
        Func<string, int> indexOf,
        Action<int> deleteAt,
        Action<string, string> setParam,
        List<(string Name, string Value)> upsert,
        List<string> removeNames,
        List<string> warnings)
    {
        int changes = 0;
        foreach (string rn in removeNames)
        {
            string name = rn.Trim();
            int idx = indexOf(name);
            if (idx >= 0)
            {
                deleteAt(idx);
                changes++;
            }
            else
            {
                warnings.Add($"Parameter {SchEdit.Quote(name)} was not present on target record; skipped removal.");
            }
        }

        foreach ((string k, string v) in upsert)
        {
            setParam(k, v);
            changes++;
        }

        return changes;
    }

    private static void ApplyTaskParameters(
        IEDMS_TaskAttributeList? attrList,
        List<(string Name, string Value)> parameters,
        List<string> warnings)
    {
        if (parameters.Count == 0) return;
        if (attrList == null)
        {
            warnings.Add("Task object did not expose a writable attribute list; task parameters were not applied.");
            return;
        }

        foreach ((string k, string v) in parameters)
        {
            try
            {
                IEDMS_TaskAttribute? existing = attrList.FindAttribute(k, out _);
                if (existing != null)
                {
                    existing.SetHRID(v);
                }
                else
                {
                    attrList.NewAttribute(k, v, out _);
                }
            }
            catch (Exception ex)
            {
                warnings.Add($"Could not set task parameter {SchEdit.Quote(k)}: " + A365Helpers.SanitizeServerError(ex.Message));
            }
        }
    }

    private static TaskRecord ReadTaskRecord(
        IEDMS_TaskBase t,
        IEDMS_DXPServerManager? srvMgr,
        Dictionary<string, string> userCache,
        bool includeStream,
        ref int remainingStreamBudget,
        ref bool streamBudgetExhausted)
    {
        string guid = CleanGuidOrEmpty(() => t.GetGUID());
        string hrid = SafeStr(() => t.GetHRID());
        string taskType = A365Helpers.CanonicalTaskType(SafeStr(() => t.GetTaskType().ToString()));
        string state = A365Helpers.CanonicalTaskState(SafeStr(() => t.GetTaskState().ToString()));
        int stateId = SafeInt(() => t.GetTaskStateID());
        string desc = SafeStr(() => t.GetDescription());
        string objGuid = CleanGuidOrEmpty(() => t.GetObjectGUID());
        string assigneeGuid = CleanGuidOrEmpty(() => t.GetAssigneeGUID());
        string assignee = assigneeGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, assigneeGuid, userCache) : string.Empty;
        string completedByGuid = CleanGuidOrEmpty(() => t.GetCompletedByGUID());
        string completedBy = completedByGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, completedByGuid, userCache) : string.Empty;
        List<(string, string)> parms = ReadTaskAttributes(SafeObj(() => t.GetParameters()));

        string stateHrid = string.Empty;
        string objHrid = string.Empty;
        bool? curIsAssignee = null;
        string createdByGuid = string.Empty;
        string createdBy = string.Empty;
        string createdAt = string.Empty;
        string modifiedByGuid = string.Empty;
        string modifiedBy = string.Empty;
        string modifiedAt = string.Empty;
        var allowed = new List<string>();

        if (t is IEDMS_TaskBaseExt be)
        {
            stateHrid = SafeStr(() => be.GetTaskStateHRID());
            objHrid = SafeStr(() => be.GetObjectHRID());
            try { curIsAssignee = be.GetCurrentUserIsAssignee(); } catch { }
            createdByGuid = CleanGuidOrEmpty(() => be.GetCreatedByGUID());
            createdBy = A365Helpers.FirstNonEmpty(SafeStr(() => be.GetCreatedByName()),
                createdByGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, createdByGuid, userCache) : string.Empty);
            createdAt = A365Helpers.FormatOleDateUtc(SafeDouble(() => be.GetCreatedAt()));
            modifiedByGuid = CleanGuidOrEmpty(() => be.GetLastModifiedByGUID());
            modifiedBy = A365Helpers.FirstNonEmpty(SafeStr(() => be.GetLastModifiedByName()),
                modifiedByGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, modifiedByGuid, userCache) : string.Empty);
            modifiedAt = A365Helpers.FormatOleDateUtc(SafeDouble(() => be.GetLastModifiedAt()));

            try
            {
                TTaskUserActionTypes uats = be.GetUserActionTypes();
                var seen = new HashSet<string>(StringComparer.Ordinal);
                foreach (TTaskUserActionType uat in uats.GetValues() ?? Array.Empty<TTaskUserActionType>())
                {
                    string tok = A365Helpers.CanonicalTaskUserAction(uat.ToString());
                    if (seen.Add(tok)) allowed.Add(tok);
                }
            }
            catch { }
        }

        string? itemGuid = null, itemHrid = null, folderGuid = null, folderHrid = null, transGuid = null, transHrid = null;
        if (t is IEDMS_TaskLifeCycleRequestExt lcr)
        {
            itemGuid = CleanGuidOrEmpty(() => lcr.GetItemGUID());
            itemHrid = SafeStr(() => lcr.GetItemHRID());
            folderGuid = CleanGuidOrEmpty(() => lcr.GetFolderGUID());
            folderHrid = SafeStr(() => lcr.GetFolderHRID());
            transGuid = CleanGuidOrEmpty(() => lcr.GetTransitionGUID());
            transHrid = SafeStr(() => lcr.GetTransitionHRID());
        }
        else if (t is IEDMS_TaskLifeCycleRequest lr)
        {
            transGuid = CleanGuidOrEmpty(() => lr.GetTransitionGUID());
        }

        List<TaskStreamRecord>? stream = null;
        if (includeStream)
        {
            stream = new List<TaskStreamRecord>();
            int perTaskCap = Math.Min(MaxStreamEntriesReturned, Math.Max(0, remainingStreamBudget));
            List<IEDMS_TaskStreamItem> rawStream = AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskStreamItem>(SafeObj(() => t.GetStreamList()));
            if (rawStream.Count > perTaskCap) streamBudgetExhausted = true;
            foreach (IEDMS_TaskStreamItem si in rawStream.Take(perTaskCap))
            {
                try
                {
                    stream.Add(ReadStreamItem(si, srvMgr, userCache));
                    remainingStreamBudget--;
                }
                catch { }
            }
        }

        return new TaskRecord(
            guid, hrid, taskType, state, stateHrid, stateId, desc, objGuid, objHrid,
            itemGuid, itemHrid, folderGuid, folderHrid, transGuid, transHrid,
            assignee, assigneeGuid, curIsAssignee, completedBy, completedByGuid,
            createdBy, createdByGuid, createdAt, modifiedBy, modifiedByGuid, modifiedAt,
            allowed, parms, stream);
    }

    private static TaskStreamRecord ReadStreamItem(
        IEDMS_TaskStreamItem si,
        IEDMS_DXPServerManager? srvMgr,
        Dictionary<string, string> userCache)
    {
        string cGuid = CleanGuidOrEmpty(() => si.GetCreatedByGUID());
        string cName = A365Helpers.FirstNonEmpty(SafeStr(() => si.GetCreatedByName()),
            cGuid.Length > 0 ? AltiumSdkCompat.TryGetUserDisplayName(srvMgr, cGuid, userCache) : string.Empty);

        var changes = new List<(string, string, string)>();
        foreach (IEDMS_TaskStreamItemChange ch in AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskStreamItemChange>(SafeObj(() => si.GetChanges())).Take(50))
        {
            try
            {
                changes.Add((SafeStr(() => ch.GetName()), SafeStr(() => ch.GetDataBefore()), SafeStr(() => ch.GetDataAfter())));
            }
            catch { }
        }

        return new TaskStreamRecord(
            CleanGuidOrEmpty(() => si.GetGUID()),
            CleanGuidOrEmpty(() => si.GetTaskGUID()),
            SafeStr(() => si.GetText()),
            cName,
            cGuid,
            A365Helpers.FormatOleDateUtc(SafeDouble(() => si.GetCreatedAt())),
            changes);
    }

    private static List<(string Name, string Value)> ReadTaskAttributes(IEDMS_TaskAttributeList? attrs)
    {
        var list = new List<(string, string)>();
        if (attrs == null) return list;
        foreach (IEDMS_TaskAttribute a in AltiumSdkCompat.ReadInterfaceList<IEDMS_TaskAttribute>(attrs).Take(MaxTaskParametersReturned))
        {
            try
            {
                string k = SafeStr(() => a.GetGUID());
                string v = SafeStr(() => a.GetHRID());
                if (k.Length > 0 || v.Length > 0) list.Add((k, v));
            }
            catch { }
        }

        return list;
    }

    private static void ValidateOptionalGuid(string fieldName, string? value)
    {
        if (string.IsNullOrWhiteSpace(value)) return;
        if (!A365Helpers.IsValidNonZeroGuid(value))
        {
            throw OperationException.BadInput(fieldName + " must be a valid non-zero GUID (got " + SchEdit.Quote(value) + ").");
        }
    }

    private static TTaskType ParseTaskType(string token) =>
        token.Trim().ToLowerInvariant() switch
        {
            "lifecycle" => TTaskType.ttLyfeCycleChangeRequest,
            "part_request" => TTaskType.ttPartRequest,
            _ => throw OperationException.BadInput("Unsupported task_type " + SchEdit.Quote(token) + "."),
        };

    private static bool TryParseTaskState(string token, out TTaskStateType state)
    {
        switch (token.Trim().ToLowerInvariant())
        {
            case "awaiting": state = TTaskStateType.stAwaiting; return true;
            case "in_progress": state = TTaskStateType.stInProgress; return true;
            case "approved": state = TTaskStateType.stApproved; return true;
            case "rejected": state = TTaskStateType.stRejected; return true;
            case "cancelled": state = TTaskStateType.stCancelled; return true;
            case "completed": state = TTaskStateType.stCompleted; return true;
            default: state = TTaskStateType.stUnknow; return false;
        }
    }

    private static void WriteTaskRecord(Utf8JsonWriter json, TaskRecord t)
    {
        json.WriteStartObject();
        json.WriteString("guid", t.Guid);
        json.WriteString("hrid", t.Hrid);
        json.WriteString("task_type", t.TaskType);
        json.WriteString("state", t.State);
        json.WriteString("state_hrid", t.StateHrid);
        json.WriteNumber("state_id", t.StateId);
        json.WriteString("description", t.Description);
        json.WriteString("object_guid", t.ObjectGuid);
        json.WriteString("object_hrid", t.ObjectHrid);
        if (t.ItemGuid != null) json.WriteString("item_guid", t.ItemGuid);
        if (t.ItemHrid != null) json.WriteString("item_hrid", t.ItemHrid);
        if (t.FolderGuid != null) json.WriteString("folder_guid", t.FolderGuid);
        if (t.FolderHrid != null) json.WriteString("folder_hrid", t.FolderHrid);
        if (t.TransitionGuid != null) json.WriteString("transition_guid", t.TransitionGuid);
        if (t.TransitionHrid != null) json.WriteString("transition_hrid", t.TransitionHrid);
        json.WriteString("assignee", t.Assignee);
        json.WriteString("assignee_guid", t.AssigneeGuid);
        if (t.CurrentUserIsAssignee.HasValue) json.WriteBoolean("current_user_is_assignee", t.CurrentUserIsAssignee.Value);
        json.WriteString("completed_by", t.CompletedBy);
        json.WriteString("completed_by_guid", t.CompletedByGuid);
        json.WriteString("created_by", t.CreatedBy);
        json.WriteString("created_by_guid", t.CreatedByGuid);
        json.WriteString("created_at", t.CreatedAt);
        json.WriteString("modified_by", t.ModifiedBy);
        json.WriteString("modified_by_guid", t.ModifiedByGuid);
        json.WriteString("modified_at", t.ModifiedAt);
        WriteStringArray(json, "allowed_actions", t.AllowedActions);
        WriteNameValues(json, "parameters", t.Parameters);
        if (t.Stream != null)
        {
            json.WriteStartArray("stream");
            foreach (TaskStreamRecord s in t.Stream) WriteStreamRecord(json, s);
            json.WriteEndArray();
        }

        json.WriteEndObject();
    }

    private static void WriteStreamRecord(Utf8JsonWriter json, TaskStreamRecord s)
    {
        json.WriteStartObject();
        json.WriteString("guid", s.Guid);
        json.WriteString("task_guid", s.TaskGuid);
        json.WriteString("text", s.Text);
        json.WriteString("created_by", s.CreatedBy);
        json.WriteString("created_by_guid", s.CreatedByGuid);
        json.WriteString("created_at", s.CreatedAt);
        json.WriteStartArray("changes");
        foreach ((string cn, string cb, string ca) in s.Changes)
        {
            json.WriteStartObject();
            json.WriteString("name", cn);
            json.WriteString("before", cb);
            json.WriteString("after", ca);
            json.WriteEndObject();
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void WriteTagRecord(Utf8JsonWriter json, TagRecord t)
    {
        json.WriteStartObject();
        json.WriteString("tag_guid", t.TagGuid);
        json.WriteString("hrid", t.Hrid);
        json.WriteString("tag_family_guid", t.TagFamilyGuid);
        json.WriteString("parent_tag_guid", t.ParentTagGuid);
        json.WriteEndObject();
    }

    private static void WriteNameValues(Utf8JsonWriter json, string prop, List<(string Name, string Value)> items)
    {
        json.WriteStartArray(prop);
        foreach ((string n, string v) in items)
        {
            json.WriteStartObject();
            json.WriteString("name", n);
            json.WriteString("value", v);
            json.WriteEndObject();
        }

        json.WriteEndArray();
    }

    private static void WriteStringArray(Utf8JsonWriter json, string prop, IEnumerable<string> values)
    {
        json.WriteStartArray(prop);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }

    private static int ReadBoundedInt(JsonElement input, string name, int fallback, int min, int max) =>
        input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Number
            ? Math.Clamp(el.GetInt32(), min, max)
            : fallback;

    private static List<string> ReadStrictStringList(JsonElement input, string name, int maxItemLength)
    {
        var list = new List<string>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.String)
                {
                    throw OperationException.BadInput(name + " entries must be non-empty strings.");
                }

                string s = (item.GetString() ?? string.Empty).Trim();
                if (s.Length == 0 || s.Length > maxItemLength)
                {
                    throw OperationException.BadInput($"{name} entries must be 1..{maxItemLength} non-whitespace characters.");
                }

                list.Add(s);
            }
        }

        return list;
    }

    private static List<(string Name, string Value)> ReadStrictNameValueList(JsonElement input, string name)
    {
        var list = new List<(string, string)>();
        if (input.TryGetProperty(name, out JsonElement el) && el.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement item in el.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object)
                {
                    throw OperationException.BadInput(name + " entries must be {name, value} objects.");
                }

                string k = (ObjectEdits.Text(item, "name") ?? string.Empty).Trim();
                if (k.Length == 0 || k.Length > 256)
                {
                    throw OperationException.BadInput(name + " entries require a non-empty name (<= 256 chars).");
                }

                string v = ObjectEdits.Text(item, "value") ?? string.Empty;
                list.Add((k, v));
            }
        }

        return list;
    }

    private static string CleanGuidOrEmpty(Func<string?> getter)
    {
        try
        {
            string raw = (getter() ?? string.Empty).Trim();
            return A365Helpers.IsNullOrZeroGuid(raw) ? string.Empty : raw;
        }
        catch { return string.Empty; }
    }

    private static string SafeStr(Func<string?> getter)
    {
        try { return (getter() ?? string.Empty).Trim(); } catch { return string.Empty; }
    }

    private static int SafeInt(Func<int> getter)
    {
        try { return getter(); } catch { return 0; }
    }

    private static double SafeDouble(Func<double> getter)
    {
        try { return getter(); } catch { return 0; }
    }

    private static T? SafeObj<T>(Func<T?> getter) where T : class
    {
        try { return getter(); } catch { return null; }
    }

    private sealed record TaskRecord(
        string Guid,
        string Hrid,
        string TaskType,
        string State,
        string StateHrid,
        int StateId,
        string Description,
        string ObjectGuid,
        string ObjectHrid,
        string? ItemGuid,
        string? ItemHrid,
        string? FolderGuid,
        string? FolderHrid,
        string? TransitionGuid,
        string? TransitionHrid,
        string Assignee,
        string AssigneeGuid,
        bool? CurrentUserIsAssignee,
        string CompletedBy,
        string CompletedByGuid,
        string CreatedBy,
        string CreatedByGuid,
        string CreatedAt,
        string ModifiedBy,
        string ModifiedByGuid,
        string ModifiedAt,
        List<string> AllowedActions,
        List<(string Name, string Value)> Parameters,
        List<TaskStreamRecord>? Stream);

    private sealed record TaskStreamRecord(
        string Guid,
        string TaskGuid,
        string Text,
        string CreatedBy,
        string CreatedByGuid,
        string CreatedAt,
        List<(string Name, string Before, string After)> Changes);

    private sealed record TaskUserActionRecord(
        string ActionType,
        string ObjectGuid,
        List<(string Name, string Value)> Parameters);

    private sealed record TransitionRecord(
        string TransitionGuid,
        string Hrid,
        string FromStateGuid,
        string FromState,
        string ToStateGuid,
        string ToState,
        int PermissionType);

    private sealed record TagRecord(
        string TagGuid,
        string Hrid,
        string TagFamilyGuid,
        string ParentTagGuid);
}
