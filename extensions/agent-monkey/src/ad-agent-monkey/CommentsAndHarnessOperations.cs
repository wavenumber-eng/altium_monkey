#nullable enable

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.A365;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_Workspace;
using Rt_EDMS;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>
/// Implements <c>manage_comments</c> (Altium 365 collaboration comment threads via
/// <c>Rt_EDMS.IEDMS_CommentsService</c>) and <c>get_harness</c> (Altium Harness
/// Wiring Diagram <c>.HarDoc</c> and Layout Drawing <c>.LdrDoc</c> inspection).
/// </summary>
internal static class CommentsAndHarnessOperations
{
    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["manage_comments"] = (input, json) => ManageComments(client, input, json);
        operations["get_harness"] = (input, json) => GetHarness(client, input, json);
    }

    // -----------------------------------------------------------------------
    // manage_comments (A365 Collaboration Comments via IEDMS_CommentsService)
    // -----------------------------------------------------------------------

    private static void ManageComments(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string projectPath = ReadOperations.RequireAbsolutePath(input, "project_path");
        string action = (ObjectEdits.Text(input, "action") ?? string.Empty).Trim().ToLowerInvariant();
        string? threadId = ObjectEdits.Text(input, "thread_id")?.Trim();
        string? commentId = ObjectEdits.Text(input, "comment_id")?.Trim();
        string? text = ObjectEdits.Text(input, "text");
        string? threadData = ObjectEdits.Text(input, "thread_data");
        string statusFilter = (ObjectEdits.Text(input, "status_filter") ?? "all").Trim().ToLowerInvariant();
        CommentAnchorInfo? anchorIn = ParseAnchorInput(input);
        bool dryRun = ObjectEdits.Flag(input, "dry_run") ?? false;

        if (action is not ("list" or "create_thread" or "add_reply" or "edit_comment" or "delete_comment" or "resolve" or "reopen" or "delete_thread"))
        {
            throw OperationException.BadInput("Unsupported action " + SchEdit.Quote(action) + "; use list, create_thread, add_reply, edit_comment, delete_comment, resolve, reopen, or delete_thread.");
        }

        if (statusFilter is not ("all" or "open" or "resolved"))
        {
            throw OperationException.BadInput("Unsupported status_filter " + SchEdit.Quote(statusFilter) + "; use all, open, or resolved.");
        }

        // Validate required action arguments unconditionally (even when offline or dry_run: true).
        if (action == "create_thread" && string.IsNullOrWhiteSpace(text))
        {
            throw OperationException.BadInput("text is required when action=create_thread.");
        }

        if (action == "add_reply" && (string.IsNullOrWhiteSpace(threadId) || string.IsNullOrWhiteSpace(text)))
        {
            throw OperationException.BadInput("thread_id and text are required when action=add_reply.");
        }

        if (action == "edit_comment" && (string.IsNullOrWhiteSpace(commentId) || string.IsNullOrWhiteSpace(text)))
        {
            throw OperationException.BadInput("comment_id and text are required when action=edit_comment.");
        }

        if (action == "delete_comment" && string.IsNullOrWhiteSpace(commentId))
        {
            throw OperationException.BadInput("comment_id is required when action=delete_comment.");
        }

        if (action is ("resolve" or "reopen" or "delete_thread") && string.IsNullOrWhiteSpace(threadId))
        {
            throw OperationException.BadInput("thread_id is required when action=" + action + ".");
        }

        IProject project = LiveDesign.RequireOpenProject(projectPath);
        projectPath = project.DM_ProjectFullPath();

        var warnings = new List<string>();
        string managedGuid = ResolveManagedProjectGuid(project);

        IEDMS_DXPServerManager? srvMgr = null;
        try { srvMgr = EDP.Utils.GetDXPServerManager(); } catch (Exception ex) { warnings.Add("DXPServerManager unavailable: " + ex.Message); }

        IEDMS_CommentsService? commentsSvc = null;
        if (srvMgr != null)
        {
            try
            {
                if (srvMgr.IsConnected())
                {
                    commentsSvc = srvMgr.GetCommentsService();
                }
                else
                {
                    warnings.Add("Not connected to an Altium 365 / Enterprise Workspace server.");
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Comments service unavailable: " + ex.Message);
            }
        }

        if (string.IsNullOrWhiteSpace(managedGuid))
        {
            warnings.Add("Project " + Path.GetFileName(projectPath) + " has no Altium 365 managed project GUID (local unmanaged project).");
        }

        string? affectedThreadId = null;
        string? affectedCommentId = null;
        var threads = new List<ThreadRecord>();
        var userCache = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        if (commentsSvc != null && !string.IsNullOrWhiteSpace(managedGuid))
        {
            try
            {
                string errMsg = string.Empty;
                if (action == "list")
                {
                    int count = commentsSvc.GetThreadsCount(managedGuid, out errMsg);
                    if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("CommentsService.GetThreadsCount: " + errMsg);
                    for (int i = 0; i < count; i++)
                    {
                        try
                        {
                            string itemErr = string.Empty;
                            IEDMS_CommentThread? th = commentsSvc.GetThread(i, managedGuid, out itemErr);
                            if (!string.IsNullOrWhiteSpace(itemErr)) warnings.Add("CommentsService.GetThread(" + i + "): " + itemErr);
                            if (th == null) continue;
                            ThreadRecord rec = ReadThread(th, srvMgr, userCache);
                            if (A365Helpers.MatchesCommentStatusFilter(rec.Status, statusFilter))
                            {
                                threads.Add(rec);
                            }
                        }
                        catch (Exception ex)
                        {
                            warnings.Add("Could not read comment thread " + i + ": " + ex.Message);
                        }
                    }
                }
                else if (action == "create_thread")
                {
                    string dataPayload = A365Helpers.BuildCommentThreadData(anchorIn, threadData);
                    if (dryRun)
                    {
                        warnings.Add("Dry run: would create a new A365 comment thread on managed project " + managedGuid + ".");
                    }
                    else
                    {
                        string createdTid = commentsSvc.CreateThread(managedGuid, dataPayload, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg))
                        {
                            warnings.Add("CreateThread: " + errMsg);
                        }
                        else if (!string.IsNullOrWhiteSpace(createdTid))
                        {
                            affectedThreadId = createdTid;
                            string createdCid = commentsSvc.CreateComment(createdTid, text!, out string cErr);
                            if (!string.IsNullOrWhiteSpace(cErr)) warnings.Add("CreateComment: " + cErr);
                            else if (!string.IsNullOrWhiteSpace(createdCid)) affectedCommentId = createdCid;
                        }
                    }
                }
                else if (action == "add_reply")
                {
                    if (dryRun)
                    {
                        WarnIfThreadMissing(commentsSvc, managedGuid, threadId!, warnings);
                        warnings.Add("Dry run: would add reply to thread " + threadId + ".");
                    }
                    else
                    {
                        string createdCid = commentsSvc.CreateComment(threadId!, text!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("CreateComment: " + errMsg);
                        else
                        {
                            affectedThreadId = threadId;
                            affectedCommentId = createdCid;
                        }
                    }
                }
                else if (action == "edit_comment")
                {
                    if (dryRun)
                    {
                        warnings.Add("Dry run: would update comment " + commentId + ".");
                    }
                    else
                    {
                        commentsSvc.UpdateComment(commentId!, text!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("UpdateComment: " + errMsg);
                        else
                        {
                            affectedCommentId = commentId;
                            if (!string.IsNullOrWhiteSpace(threadId)) affectedThreadId = threadId;
                        }
                    }
                }
                else if (action == "delete_comment")
                {
                    if (dryRun)
                    {
                        warnings.Add("Dry run: would delete comment " + commentId + ".");
                    }
                    else
                    {
                        commentsSvc.DeleteComment(commentId!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("DeleteComment: " + errMsg);
                        else
                        {
                            affectedCommentId = commentId;
                            if (!string.IsNullOrWhiteSpace(threadId)) affectedThreadId = threadId;
                        }
                    }
                }
                else if (action == "resolve")
                {
                    if (dryRun)
                    {
                        WarnIfThreadMissing(commentsSvc, managedGuid, threadId!, warnings);
                        warnings.Add("Dry run: would close/resolve thread " + threadId + ".");
                    }
                    else
                    {
                        commentsSvc.CloseThread(threadId!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("CloseThread: " + errMsg);
                        else affectedThreadId = threadId;
                    }
                }
                else if (action == "reopen")
                {
                    if (dryRun)
                    {
                        WarnIfThreadMissing(commentsSvc, managedGuid, threadId!, warnings);
                        warnings.Add("Dry run: would reopen thread " + threadId + ".");
                    }
                    else
                    {
                        commentsSvc.OpenThread(threadId!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("OpenThread: " + errMsg);
                        else affectedThreadId = threadId;
                    }
                }
                else if (action == "delete_thread")
                {
                    if (dryRun)
                    {
                        WarnIfThreadMissing(commentsSvc, managedGuid, threadId!, warnings);
                        warnings.Add("Dry run: would delete thread " + threadId + ".");
                    }
                    else
                    {
                        commentsSvc.DeleteThread(threadId!, out errMsg);
                        if (!string.IsNullOrWhiteSpace(errMsg)) warnings.Add("DeleteThread: " + errMsg);
                        else affectedThreadId = threadId;
                    }
                }
            }
            catch (Exception ex)
            {
                warnings.Add("Comments service error during " + action + ": " + ex.Message);
            }
        }
        else if (action != "list" && !dryRun)
        {
            throw OperationException.BadInput("Cannot run manage_comments action " + SchEdit.Quote(action) + ": project must be managed in a connected Altium 365 workspace.");
        }
        else if (action != "list" && dryRun)
        {
            warnings.Add("Dry run validated inputs for " + action + ", but the project is unmanaged or Altium 365 is disconnected so live execution would fail.");
        }

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.comments_result");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("project_path", projectPath);
        json.WriteString("action", action);
        json.WriteString("managed_project_guid", managedGuid);
        json.WriteBoolean("dry_run", dryRun);
        json.WriteNumber("thread_count", threads.Count);
        json.WriteStartArray("threads");
        foreach (ThreadRecord th in threads)
        {
            json.WriteStartObject();
            json.WriteString("thread_id", th.ThreadId);
            json.WriteString("entity_id", th.EntityId);
            json.WriteString("status", th.Status);
            json.WriteString("created_by", th.CreatedBy);
            if (!string.IsNullOrWhiteSpace(th.CreatedByGuid)) json.WriteString("created_by_guid", th.CreatedByGuid);
            json.WriteString("created_at", th.CreatedAt);
            json.WriteString("modified_at", th.ModifiedAt);
            json.WriteString("data", th.Data);
            if (th.Anchor != null)
            {
                WriteAnchorObject(json, th.Anchor);
            }

            json.WriteStartArray("comments");
            foreach (CommentRecord c in th.Comments)
            {
                json.WriteStartObject();
                json.WriteString("id", c.Id);
                json.WriteString("author", c.Author);
                if (!string.IsNullOrWhiteSpace(c.AuthorGuid)) json.WriteString("author_guid", c.AuthorGuid);
                json.WriteString("text", c.Text);
                json.WriteString("created_at", c.CreatedAt);
                json.WriteEndObject();
            }

            json.WriteEndArray();
            json.WriteEndObject();
        }

        json.WriteEndArray();
        if (!string.IsNullOrWhiteSpace(affectedThreadId)) json.WriteString("affected_thread_id", affectedThreadId);
        if (!string.IsNullOrWhiteSpace(affectedCommentId)) json.WriteString("affected_comment_id", affectedCommentId);
        json.WriteStartArray("warnings");
        foreach (string w in warnings) json.WriteStringValue(w);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static string ResolveManagedProjectGuid(IProject project)
        => AltiumSdkCompat.ResolveManagedProjectGuid(project);

    private static void WarnIfThreadMissing(
        IEDMS_CommentsService commentsSvc,
        string managedGuid,
        string threadId,
        List<string> warnings)
    {
        try
        {
            int count = commentsSvc.GetThreadsCount(managedGuid, out _);
            for (int i = 0; i < count; i++)
            {
                IEDMS_CommentThread? th = commentsSvc.GetThread(i, managedGuid, out _);
                if (th != null && string.Equals((th.GetThreadID() ?? string.Empty).Trim(), threadId, StringComparison.OrdinalIgnoreCase))
                {
                    return;
                }
            }

            warnings.Add("Dry run warning: thread_id " + threadId + " was not found in managed project " + managedGuid + ".");
        }
        catch
        {
            // Non-fatal dry-run check.
        }
    }

    private static CommentAnchorInfo? ParseAnchorInput(JsonElement input)
    {
        if (!input.TryGetProperty("anchor", out JsonElement el) || el.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        string? docPath = ObjectEdits.Text(el, "document_path");
        string? docName = ObjectEdits.Text(el, "document_name");
        string? objectId = ObjectEdits.Text(el, "object_id");
        string? designator = ObjectEdits.Text(el, "designator");
        double? x = TryReadDouble(el, "x");
        double? y = TryReadDouble(el, "y");
        double? ax1 = TryReadDouble(el, "area_x1");
        double? ay1 = TryReadDouble(el, "area_y1");
        double? ax2 = TryReadDouble(el, "area_x2");
        double? ay2 = TryReadDouble(el, "area_y2");
        string? units = ObjectEdits.Text(el, "units");
        return new CommentAnchorInfo(docPath, docName, objectId, designator, x, y, ax1, ay1, ax2, ay2, units);
    }

    private static double? TryReadDouble(JsonElement el, string name) =>
        el.TryGetProperty(name, out JsonElement p) && p.ValueKind == JsonValueKind.Number && p.TryGetDouble(out double v) ? v : null;

    private static void WriteAnchorObject(Utf8JsonWriter json, CommentAnchorInfo anchor)
    {
        json.WritePropertyName("anchor");
        json.WriteStartObject();
        if (!string.IsNullOrWhiteSpace(anchor.DocumentPath)) json.WriteString("document_path", anchor.DocumentPath);
        if (!string.IsNullOrWhiteSpace(anchor.DocumentName)) json.WriteString("document_name", anchor.DocumentName);
        if (!string.IsNullOrWhiteSpace(anchor.ObjectId)) json.WriteString("object_id", anchor.ObjectId);
        if (!string.IsNullOrWhiteSpace(anchor.Designator)) json.WriteString("designator", anchor.Designator);
        if (anchor.X.HasValue) json.WriteNumber("x", anchor.X.Value);
        if (anchor.Y.HasValue) json.WriteNumber("y", anchor.Y.Value);
        if (anchor.AreaX1.HasValue) json.WriteNumber("area_x1", anchor.AreaX1.Value);
        if (anchor.AreaY1.HasValue) json.WriteNumber("area_y1", anchor.AreaY1.Value);
        if (anchor.AreaX2.HasValue) json.WriteNumber("area_x2", anchor.AreaX2.Value);
        if (anchor.AreaY2.HasValue) json.WriteNumber("area_y2", anchor.AreaY2.Value);
        if (!string.IsNullOrWhiteSpace(anchor.Units)) json.WriteString("units", anchor.Units);
        json.WriteEndObject();
    }

    private static ThreadRecord ReadThread(
        IEDMS_CommentThread th,
        IEDMS_DXPServerManager? srvMgr,
        Dictionary<string, string> userCache)
    {
        var list = new List<CommentRecord>();
        int cc = th.GetCommentsCount();
        for (int i = 0; i < cc; i++)
        {
            IEDMS_Comment? c = th.GetComment(i);
            if (c == null) continue;
            string authorGuid = (c.GetCreatedByGUID() ?? string.Empty).Trim();
            string authorName = AltiumSdkCompat.TryGetUserDisplayName(srvMgr, authorGuid, userCache);
            list.Add(new CommentRecord(
                c.GetGUID() ?? string.Empty,
                authorName,
                authorGuid,
                c.GetText() ?? string.Empty,
                A365Helpers.FormatOleDateUtc(c.GetCreatedAt())));
        }

        string status = A365Helpers.CanonicalCommentStatus(th.GetStatus());
        string createdByRaw = (th.GetCreatedBy() ?? string.Empty).Trim();
        string createdByDisplay = AltiumSdkCompat.TryGetUserDisplayName(srvMgr, createdByRaw, userCache);
        string data = th.GetData() ?? string.Empty;

        return new ThreadRecord(
            th.GetThreadID() ?? string.Empty,
            th.GetEntityID() ?? string.Empty,
            status,
            createdByDisplay,
            createdByRaw,
            A365Helpers.FormatOleDateUtc(th.GetCreatedAt()),
            A365Helpers.FormatOleDateUtc(th.GetModifiedAt()),
            data,
            A365Helpers.TryParseCommentAnchor(data),
            list);
    }

    // -----------------------------------------------------------------------
    // get_harness (.HarDoc Wiring Diagram & .LdrDoc Layout Drawing inspection)
    // -----------------------------------------------------------------------

    private static void GetHarness(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string docPath = ReadOperations.RequireAbsolutePath(input, "document_path");
        LengthUnit unit = Lengths.Parse(ObjectEdits.Text(input, "units") ?? "mm");

        ISch_Document doc = LiveDesign.RequireSchematic(docPath, load: true);
        string docKind = doc is ISch_HarnessDocument ? "HARNESS" : Path.GetExtension(docPath).TrimStart('.').ToUpperInvariant();
        var warnings = new List<string>();

        var components = new List<HarnessCompRec>();
        var wires = new List<HarnessWireRec>();
        var cables = new List<HarnessCableRec>();
        var splices = new List<HarnessSpliceRec>();
        var bundles = new List<HarnessBundleRec>();

        LiveDesign.Iterate(doc, TIterationDepth.eIterateAllLevels, item =>
        {
            string id = item.GetState_UniqueId() ?? string.Empty;
            switch (item)
            {
                case ISch_HarnessWire w:
                {
                    var connCables = new List<string>();
                    for (int i = 0; i < w.GetState_ConnectedCablesUniqueIdsCount(); i++)
                    {
                        string cid = w.GetState_ConnectedCableUniqueId(i);
                        if (!string.IsNullOrEmpty(cid)) connCables.Add(cid);
                    }

                    var connSplices = new List<string>();
                    for (int i = 0; i < w.GetState_ConnectedInlineSplicesUniqueIdsCount(); i++)
                    {
                        string sid = w.GetState_ConnectedInlineSpliceUniqueId(i);
                        if (!string.IsNullOrEmpty(sid)) connSplices.Add(sid);
                    }

                    var connShields = new List<string>();
                    for (int i = 0; i < w.GetState_ConnectedShieldsUniqueIdsCount(); i++)
                    {
                        string shid = w.GetState_ConnectedShieldUniqueId(i);
                        if (!string.IsNullOrEmpty(shid)) connShields.Add(shid);
                    }

                    wires.Add(new HarnessWireRec(
                        id,
                        w.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                        w.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                        AltiumSdkCompat.GetHarnessWireColorName(w, 0),
                        AltiumSdkCompat.GetHarnessWireColorName(w, 1),
                        AltiumSdkCompat.GetHarnessWireColorName(w, 2),
                        w.GetState_EndVertex1ConnectedObjectUniqueId() ?? string.Empty,
                        w.GetState_EndVertex2ConnectedObjectUniqueId() ?? string.Empty,
                        connCables,
                        connSplices,
                        connShields));
                    break;
                }

                case ISch_HarnessCable c:
                {
                    var connWires = new List<string>();
                    for (int i = 0; i < c.GetState_ConnectedWiresUniqueIdsCount(); i++)
                    {
                        string wid = c.GetState_ConnectedWireUniqueId(i);
                        if (!string.IsNullOrEmpty(wid)) connWires.Add(wid);
                    }

                    cables.Add(new HarnessCableRec(
                        id,
                        c.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                        c.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                        connWires));
                    break;
                }

                case ISch_HarnessSplice s:
                {
                    var connWires = new List<string>();
                    for (int i = 0; i < s.GetState_ConnectedWiresUniqueIdsCount(); i++)
                    {
                        string wid = s.GetState_ConnectedWireUniqueId(i);
                        if (!string.IsNullOrEmpty(wid)) connWires.Add(wid);
                    }

                    string inlineWire = s.GetState_ConnectedInlineWireUniqueId() ?? string.Empty;
                    if (inlineWire.Length > 0 && !connWires.Contains(inlineWire)) connWires.Add(inlineWire);

                    splices.Add(new HarnessSpliceRec(
                        id,
                        s.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                        connWires));
                    break;
                }

                case ISch_HarnessBundle b:
                {
                    long rawLen = b.GetState_Length();
                    long rawDrawn = AltiumSdkCompat.TryGetHarnessBundleDrawnLength(b, rawLen);
                    double len = Lengths.FromCoord((int)Math.Clamp(rawLen, int.MinValue, int.MaxValue), unit);
                    double drawn = Lengths.FromCoord((int)Math.Clamp(rawDrawn, int.MinValue, int.MaxValue), unit);
                    bundles.Add(new HarnessBundleRec(
                        id,
                        b.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                        b.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                        len,
                        drawn,
                        b.GetState_IsLengthSetManually(),
                        b.GetState_EndVertex1ConnectedConnectionPointUniqueId() ?? string.Empty,
                        b.GetState_EndVertex2ConnectedConnectionPointUniqueId() ?? string.Empty));
                    break;
                }

                case ISch_Component comp:
                {
                    components.Add(new HarnessCompRec(
                        id,
                        comp.GetState_SchDesignator()?.GetState_Text() ?? string.Empty,
                        comp.GetState_SchComment()?.GetState_Text() ?? string.Empty,
                        comp.GetState_LibReference() ?? string.Empty,
                        comp is ISch_HarnessComponent ? "harness_component" : "component"));
                    break;
                }
            }

            return true;
        });

        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.harness");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        json.WriteString("document_path", docPath);
        json.WriteString("document_kind", docKind);
        json.WriteString("units", unit == LengthUnit.Mm ? "mm" : "mil");

        json.WriteStartArray("components");
        foreach (HarnessCompRec c in components)
        {
            json.WriteStartObject();
            json.WriteString("id", c.Id);
            json.WriteString("designator", c.Designator);
            json.WriteString("comment", c.Comment);
            json.WriteString("lib_reference", c.LibReference);
            json.WriteString("kind", c.Kind);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("wires");
        foreach (HarnessWireRec w in wires)
        {
            json.WriteStartObject();
            json.WriteString("id", w.Id);
            json.WriteString("designator", w.Designator);
            json.WriteString("comment", w.Comment);
            json.WriteString("primary_color", w.PrimaryColor);
            json.WriteString("secondary_color", w.SecondaryColor);
            json.WriteString("tertiary_color", w.TertiaryColor);
            json.WriteString("end1_object_id", w.End1ObjectId);
            json.WriteString("end2_object_id", w.End2ObjectId);
            WriteStringArray(json, "connected_cables", w.ConnectedCables);
            WriteStringArray(json, "connected_splices", w.ConnectedSplices);
            WriteStringArray(json, "connected_shields", w.ConnectedShields);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("cables");
        foreach (HarnessCableRec c in cables)
        {
            json.WriteStartObject();
            json.WriteString("id", c.Id);
            json.WriteString("designator", c.Designator);
            json.WriteString("comment", c.Comment);
            WriteStringArray(json, "connected_wires", c.ConnectedWires);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("splices");
        foreach (HarnessSpliceRec s in splices)
        {
            json.WriteStartObject();
            json.WriteString("id", s.Id);
            json.WriteString("designator", s.Designator);
            WriteStringArray(json, "connected_wires", s.ConnectedWires);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        json.WriteStartArray("bundles");
        foreach (HarnessBundleRec b in bundles)
        {
            json.WriteStartObject();
            json.WriteString("id", b.Id);
            json.WriteString("designator", b.Designator);
            json.WriteString("comment", b.Comment);
            json.WriteNumber("length", Math.Round(b.Length, 4));
            json.WriteNumber("drawn_length", Math.Round(b.DrawnLength, 4));
            json.WriteBoolean("manual_length", b.ManualLength);
            json.WriteString("end1_connection_point_id", b.End1ConnectionPointId);
            json.WriteString("end2_connection_point_id", b.End2ConnectionPointId);
            json.WriteEndObject();
        }

        json.WriteEndArray();

        WriteStringArray(json, "warnings", warnings);
        json.WriteEndObject();
    }

    private static void WriteStringArray(Utf8JsonWriter json, string name, IReadOnlyList<string> values)
    {
        json.WriteStartArray(name);
        foreach (string v in values) json.WriteStringValue(v);
        json.WriteEndArray();
    }

    private sealed record CommentRecord(string Id, string Author, string AuthorGuid, string Text, string CreatedAt);
    private sealed record ThreadRecord(string ThreadId, string EntityId, string Status, string CreatedBy, string CreatedByGuid, string CreatedAt, string ModifiedAt, string Data, CommentAnchorInfo? Anchor, List<CommentRecord> Comments);
    private sealed record HarnessCompRec(string Id, string Designator, string Comment, string LibReference, string Kind);
    private sealed record HarnessWireRec(string Id, string Designator, string Comment, string PrimaryColor, string SecondaryColor, string TertiaryColor, string End1ObjectId, string End2ObjectId, List<string> ConnectedCables, List<string> ConnectedSplices, List<string> ConnectedShields);
    private sealed record HarnessCableRec(string Id, string Designator, string Comment, List<string> ConnectedWires);
    private sealed record HarnessSpliceRec(string Id, string Designator, List<string> ConnectedWires);
    private sealed record HarnessBundleRec(string Id, string Designator, string Comment, double Length, double DrawnLength, bool ManualLength, string End1ConnectionPointId, string End2ConnectionPointId);
}
