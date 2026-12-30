#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_PCB;
using RT_SafeInterfaceList;
using RT_Workspace;
using Rt_Schematic;
using EdpUtils = Altium.Edp.Classes.Utils;

namespace AgentMonkey.Altium;

/// <summary>get_selection and show_objects, on sheets and boards. Every handler runs on Altium's UI thread.</summary>
internal static class Selection
{
    private const int Maximum = 500;

    internal static void Register(IDictionary<string, HostOperation> operations, IClient client)
    {
        operations["get_selection"] = (input, json) => Get(client, input, json);
        operations["show_objects"] = (input, json) => Show(client, input, json);
    }

    private static void Get(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        LengthUnit unit = Lengths.Parse(input.TryGetProperty("units", out JsonElement units) ? units.GetString() : null);
        (string path, string kind) = Document(client, input);
        var warnings = new ReadWarnings();
        ObjectWriter writer;
        CoordBox extent;
        long? snapGrid;
        List<string> selected;
        Action<Action<FoundObject>> visit;
        if (kind == "sheet")
        {
            ISch_Document sheet = LiveDesign.RequireSchematic(path, load: false);
            var items = (sheet as SCHInterfaces.ISchDocument)?.GetState_SelectedObjects() ??
                throw new OperationException(500, "selection_unavailable", "Altium did not expose the selection of " + path + ".");
            selected = Enumerable.Range(0, items.Count()).Select(index => (items.At(index) as ISch_BasicContainer)?.GetState_UniqueId() ?? string.Empty).ToList();
            writer = new ObjectWriter(json, unit, 0, 0);
            (int width, int height) = LiveDesign.SheetSize(sheet);
            extent = new CoordBox(0, 0, width, height);
            snapGrid = warnings.Try<long?>(() => sheet.GetState_SnapGridSize(), null, "sheet snap grid");
            visit = found => SheetObjects.Visit(sheet, writer, warnings, found);
        }
        else if (kind == "schlib")
        {
            (ISch_Lib lib, string libPath) = LiveDesign.RequireSchLib(client, path, load: false);
            path = libPath;
            var items = (lib as SCHInterfaces.ISchDocument)?.GetState_SelectedObjects();
            selected = items != null
                ? Enumerable.Range(0, items.Count()).Select(index => (items.At(index) as ISch_BasicContainer)?.GetState_UniqueId() ?? string.Empty).ToList()
                : new List<string>();
            if (selected.Count == 0 && lib.GetState_Current_SchComponent() is ISch_Component active)
            {
                selected.Add(SchLibObjects.SymbolId(active));
            }

            writer = new ObjectWriter(json, unit, 0, 0);
            extent = SchLibObjects.Extent(lib, writer, warnings);
            snapGrid = warnings.Try<long?>(() => lib.GetState_SnapGridSize(), null, "schlib snap grid");
            visit = found => SchLibObjects.Visit(lib, writer, warnings, found);
        }
        else if (kind == "pcblib")
        {
            (IPCB_Library pcbLib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, path);
            path = backing.Path;
            IPCB_Board board = backing.Board;
            selected = Enumerable.Range(0, board.GetState_SelectecObjectCount())
                .Select(index => board.GetState_SelectecObject(index) is IPCB_Primitive primitive ? BoardObjects.IdOf(primitive) : string.Empty).ToList();
            if (selected.Count == 0 && pcbLib.GetState_CurrentComponent() is IPCB_LibComponent activeFp)
            {
                selected.Add(PcbLibObjects.FootprintId(activeFp));
            }

            writer = new ObjectWriter(json, unit, 0, 0);
            extent = PcbLibObjects.Extent(pcbLib, writer, warnings);
            snapGrid = warnings.Try<long?>(() => (long)Math.Round(board.GetState_SnapGridSize()), null, "pcblib snap grid");
            visit = found => PcbLibObjects.Visit(pcbLib, backing, writer, warnings, found);
        }
        else
        {
            LiveBoard live = LiveBoard.Require(client, path);
            IPCB_Board board = live.Board;
            selected = Enumerable.Range(0, board.GetState_SelectecObjectCount())
                .Select(index => board.GetState_SelectecObject(index) is IPCB_Primitive primitive ? BoardObjects.IdOf(primitive) : string.Empty).ToList();
            writer = new ObjectWriter(json, unit, board.GetState_XOrigin(), board.GetState_YOrigin());
            extent = BoardObjects.Extent(live, writer, warnings);
            snapGrid = warnings.Try<long?>(() => (long)Math.Round(board.GetState_SnapGridSize()), null, "board snap grid");
            visit = found => BoardObjects.Visit(live, writer, warnings, found);
        }

        var wanted = new HashSet<string>(selected.Where(id => id.Length > 0), StringComparer.Ordinal);
        var found = new Dictionary<string, FoundObject>(StringComparer.Ordinal);
        visit(item =>
        {
            if (wanted.Contains(item.Row.Id))
            {
                found[item.Row.Id] = item;
            }
        });
        int unlisted = selected.Count(id => !found.ContainsKey(id));
        if (unlisted > 0)
        {
            warnings.Add(unlisted + " selected objects are of kinds query_objects does not list, such as designators or polygons.");
        }

        List<FoundObject> objects = selected.Where(found.ContainsKey).Distinct().Select(id => found[id]).ToList();
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.selection");
        json.WriteString("version", "a0");
        json.WriteString("source", "live");
        ObjectsQuery.WriteDocument(writer, path, kind, extent, snapGrid);
        json.WriteStartArray("objects");
        objects.Take(Maximum).ToList().ForEach(item => ObjectsQuery.Write(writer, item, warnings));
        json.WriteEndArray();
        json.WriteBoolean("truncated", objects.Count > Maximum);
        json.WriteStartArray("warnings");
        foreach (string warning in warnings.Items)
        {
            json.WriteStringValue(warning);
        }

        json.WriteEndArray();
        json.WriteEndObject();
    }

    private static void Show(IClient client, JsonElement input, Utf8JsonWriter json)
    {
        string requested = ReadOperations.RequireAbsolutePath(input, "document_path");
        List<string> ids = input.GetProperty("ids").EnumerateArray().Select(id => id.GetString() ?? string.Empty).Distinct(StringComparer.Ordinal).ToList();
        (string path, List<string> shown) = ShowDirect(client, requested, ids);
        json.WriteStartObject();
        json.WriteString("type", "agent_monkey.show_result");
        json.WriteString("version", "a0");
        json.WriteString("document_path", path);
        json.WriteStartArray("shown");
        shown.ForEach(json.WriteStringValue);
        json.WriteEndArray();
        json.WriteStartArray("not_found");
        ids.Where(id => !shown.Contains(id)).ToList().ForEach(json.WriteStringValue);
        json.WriteEndArray();
        json.WriteEndObject();
    }

    internal static (string Path, List<string> Shown) ShowDirect(IClient client, string requested, IReadOnlyList<string> rawIds)
    {
        List<string> ids = rawIds.Where(id => !string.IsNullOrWhiteSpace(id)).Distinct(StringComparer.Ordinal).ToList();
        (string path, string docKind) = LiveDesign.FindDocument(client, requested) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + requested + ". Call list_project_documents for exact paths.");
        string kind = Kind(docKind);
        string serverKind = kind == "sheet" ? "SCH" : kind == "schlib" ? "SCHLIB" : kind == "pcblib" ? "PCBLIB" : "PCB";
        IServerDocument server = client.GetDocumentByPath(path) ?? client.OpenDocument(serverKind, path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        client.ShowDocument(server);
        List<string> shown = kind == "sheet" ? ShowOnSheet(path, ids)
            : kind == "schlib" ? ShowInSchLib(client, path, ids)
            : kind == "pcblib" ? ShowInPcbLib(client, path, ids)
            : ShowOnBoard(client, path, ids);
        return (path, shown);
    }

    internal static (string Path, int Highlighted) ShowNetDirect(IClient client, string requested, string netName)
    {
        if (string.IsNullOrWhiteSpace(netName))
        {
            throw OperationException.BadInput("net_name is required for show_net.");
        }

        (string path, string docKind) = LiveDesign.FindDocument(client, requested) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + requested + ".");
        string kind = Kind(docKind);
        string serverKind = kind == "sheet" ? "SCH" : "PCB";
        IServerDocument server = client.GetDocumentByPath(path) ?? client.OpenDocument(serverKind, path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        client.ShowDocument(server);

        if (kind == "sheet")
        {
            ISch_Document sheet = LiveDesign.RequireSchematic(path, load: true);
            var matchedIds = new List<string>();
            LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
            {
                string? candidate = item switch
                {
                    ISch_CrossSheetConnector osc => osc.GetState_Text(),
                    ISch_NetLabel nl => nl.GetState_Text(),
                    ISch_Port port => port.GetState_Name(),
                    ISch_PowerObject pwr => pwr.GetState_Text(),
                    _ => null,
                };
                if (!string.IsNullOrEmpty(candidate) && string.Equals(candidate.Trim(), netName.Trim(), StringComparison.OrdinalIgnoreCase))
                {
                    string id = item.GetState_UniqueId() ?? string.Empty;
                    if (id.Length > 0)
                    {
                        matchedIds.Add(id);
                    }
                }

                return matchedIds.Count < 100;
            });

            List<string> shown = matchedIds.Count > 0 ? ShowOnSheet(path, matchedIds) : new List<string>();
            return (path, shown.Count);
        }

        if (kind == "board")
        {
            LiveBoard live = LiveBoard.Require(client, path);
            var matchedIds = new List<string>();
            live.Walk(componentObjects: true, (primitive, _) =>
            {
                if (matchedIds.Count >= 100)
                {
                    return;
                }

                string? pNet = primitive.GetState_Net()?.GetState_Name();
                if (!string.IsNullOrEmpty(pNet) && string.Equals(pNet.Trim(), netName.Trim(), StringComparison.OrdinalIgnoreCase))
                {
                    string id = BoardObjects.IdOf(primitive);
                    if (id.Length > 0)
                    {
                        matchedIds.Add(id);
                    }
                }
            });

            List<string> shown = matchedIds.Count > 0 ? ShowOnBoard(client, path, matchedIds) : new List<string>();
            return (path, shown.Count);
        }

        throw OperationException.BadInput("show_net supports schematic sheets (.SchDoc) and boards (.PcbDoc).");
    }

    internal static string OpenDocumentDirect(IClient client, string requested)
    {
        (string path, string docKind) = LiveDesign.FindDocumentByNameOrPath(client, requested) ?? throw OperationException.NotFound(
            "document_not_found", "No open project or open editor has the document " + requested + ".");
        string serverKind = docKind.ToUpperInvariant();
        if (string.Equals(serverKind, "INTLIB", StringComparison.OrdinalIgnoreCase) ||
            path.EndsWith(".IntLib", StringComparison.OrdinalIgnoreCase))
        {
            throw OperationException.BadInput("Opening .IntLib directly is refused because Altium shows a modal prompt.");
        }

        if (MultiBoardObjects.IsMbaKind(docKind, path))
        {
            IServerDocument? openMba = client.GetDocumentByPath(path);
            if (openMba == null)
            {
                throw new OperationException(
                    409,
                    "mba_not_open",
                    System.IO.Path.GetFileName(path) + " is a closed 3D multi-board assembly (.MbaDoc); auto-opening triggers heavy 3D STEP tessellation on Altium's UI thread. " +
                    "Use get_multiboard_system for live .MbsDoc electrical review, or run headless `x3 inspect mba \"" + path +
                    "\" --json`, `x3 compile <project.PrjMbd>`, or `x3 inspect system-nets <project.PrjMbd> --json` without stalling Altium. " +
                    "Open it manually in Altium first only when live 3D assembly actions are needed.");
            }

            client.ShowDocument(openMba);
            return path;
        }

        IServerDocument server = client.GetDocumentByPath(path) ?? client.OpenDocument(serverKind, path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + ".");
        client.ShowDocument(server);
        return path;
    }

    internal static (bool Found, string Summary, string? ProjectPath) FocusProjectDirect(IClient client, string projectPathOrName)
    {
        string target = (projectPathOrName ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return (false, "No project name or path provided.", null);
        }

        IProject? project = LiveDesign.FindOpenProjectByNameOrPath(target);
        if (project == null)
        {
            return (false, "Project '" + target + "' is not open in Altium.", null);
        }

        string path = project.DM_ProjectFullPath() ?? target;
        string name = System.IO.Path.GetFileName(path);
        if (LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
        {
            return (true, "Project " + name + " is already focused", path);
        }

        IDocument? document = project.DM_TopLevelLogicalDocument();
        if (document == null || IsHeavyOrModalDocument(document))
        {
            document = LiveDesign.LogicalDocuments(project).FirstOrDefault(d => !IsHeavyOrModalDocument(d));
        }

        if (document == null)
        {
            project.DM_SetAsCurrentProject();
            if (LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                return (true, "Focused project " + name, path);
            }

            return (false, "Altium could not focus " + name + ".", path);
        }

        if (!document.DM_OpenAndFocusDocument())
        {
            project.DM_SetAsCurrentProject();
            if (LiveDesign.SamePath(LiveDesign.FocusedProjectPath(), path))
            {
                return (true, "Focused project " + name, path);
            }

            return (false, "Altium could not focus " + name + ".", path);
        }

        return (true, "Focused project " + name, path);
    }

    internal static bool IsHeavyOrModalDocument(IDocument doc)
    {
        string kind = doc.DM_DocumentKind() ?? string.Empty;
        string full = doc.DM_FullPath() ?? string.Empty;
        return string.Equals(kind, "INTLIB", StringComparison.OrdinalIgnoreCase) ||
            MultiBoardObjects.IsMbaKind(kind, full) ||
            full.EndsWith(".IntLib", StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>
    /// Locates a component designator (e.g. <c>R2</c>, <c>U14</c>, <c>U1A</c>) across the active
    /// document, focused project, or other open projects, opens its schematic/PCB, selects it,
    /// and zooms in close.
    /// </summary>
    internal static (bool Found, string Summary, string? DocumentPath) ShowDesignatorDirect(
        IClient client,
        string designator,
        string? preferredDocumentPath = null,
        string? targetKind = null)
    {
        string target = (designator ?? string.Empty).Trim();
        if (target.Length == 0)
        {
            return (false, "No designator provided.", null);
        }

        string baseTarget = StripMultiPartSuffix(target);
        string? kindFilter = NormalizeTargetKind(targetKind);
        List<(string Path, string Kind)> candidateDocs = BuildCandidateDocuments(client, preferredDocumentPath, kindFilter);

        foreach ((string docPath, string docKind) in candidateDocs)
        {
            if (docKind == "SCH")
            {
                try
                {
                    ISch_Document sheet = LiveDesign.RequireSchematic(docPath, load: true);
                    string? matchedId = null;
                    string? matchedDes = null;
                    LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
                    {
                        if (item is ISch_Component comp)
                        {
                            string des = comp.GetState_SchDesignator()?.GetState_Text()?.Trim() ?? string.Empty;
                            if (MatchesDesignator(des, target, baseTarget))
                            {
                                string uid = comp.GetState_UniqueId() ?? string.Empty;
                                if (uid.Length > 0)
                                {
                                    matchedId = uid;
                                    matchedDes = des;
                                    return false;
                                }
                            }
                        }

                        return true;
                    });

                    if (matchedId != null)
                    {
                        IServerDocument? server = client.GetDocumentByPath(docPath) ?? client.OpenDocument("SCH", docPath);
                        if (server != null)
                        {
                            client.ShowDocument(server);
                        }

                        ShowOnSheet(docPath, new List<string> { matchedId });
                        return (true, "Zoomed to " + matchedDes + " on " + System.IO.Path.GetFileName(docPath), docPath);
                    }
                }
                catch
                {
                }
            }
            else if (docKind == "PCB")
            {
                try
                {
                    IServerDocument? existing = client.GetDocumentByPath(docPath);
                    if (existing == null && kindFilter != "PCB")
                    {
                        continue;
                    }

                    IServerDocument? server = existing ?? client.OpenDocument("PCB", docPath);
                    if (server == null)
                    {
                        continue;
                    }

                    LiveBoard live = LiveBoard.Require(client, docPath);
                    string? matchedId = null;
                    string? matchedDes = null;
                    live.Walk(componentObjects: false, (primitive, _) =>
                    {
                        if (matchedId != null)
                        {
                            return;
                        }

                        if (primitive is IPCB_Component comp)
                        {
                            string des = comp.GetState_Name()?.GetState_Text()?.Trim() ?? string.Empty;
                            if (MatchesDesignator(des, target, baseTarget))
                            {
                                matchedId = BoardObjects.IdOf(comp);
                                matchedDes = des;
                            }
                        }
                    });

                    if (matchedId != null)
                    {
                        client.ShowDocument(server);
                        ShowOnBoard(client, docPath, new List<string> { matchedId });
                        return (true, "Zoomed to " + matchedDes + " on " + System.IO.Path.GetFileName(docPath), docPath);
                    }
                }
                catch
                {
                }
            }
        }

        string scopeLabel = kindFilter == "SCH" ? "schematic" : kindFilter == "PCB" ? "PCB" : "schematic or PCB";
        return (false, target + " was not found in open " + scopeLabel + " documents.", null);
    }

    /// <summary>
    /// Locates a group of designators (e.g. a subcircuit <c>U1,C1,C2,R4</c>) and highlights/zooms
    /// them together on the sheet or board that contains the most matches.
    /// </summary>
    internal static (bool Found, string Summary, string? DocumentPath) ShowDesignatorsDirect(
        IClient client,
        IReadOnlyList<string> designators,
        string? preferredDocumentPath = null,
        string? targetKind = null)
    {
        List<string> targets = (designators ?? Array.Empty<string>())
            .Select(d => (d ?? string.Empty).Trim())
            .Where(d => d.Length > 0)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToList();
        if (targets.Count == 0)
        {
            return (false, "No designators provided.", null);
        }

        if (targets.Count == 1)
        {
            return ShowDesignatorDirect(client, targets[0], preferredDocumentPath, targetKind);
        }

        var wantedExact = new HashSet<string>(targets, StringComparer.OrdinalIgnoreCase);
        var wantedBase = new HashSet<string>(targets.Select(StripMultiPartSuffix), StringComparer.OrdinalIgnoreCase);
        string? kindFilter = NormalizeTargetKind(targetKind);
        List<(string Path, string Kind)> candidateDocs = BuildCandidateDocuments(client, preferredDocumentPath, kindFilter);

        (string Path, string Kind, List<string> Ids, List<string> Names)? best = null;

        foreach ((string docPath, string docKind) in candidateDocs)
        {
            if (docKind == "SCH")
            {
                try
                {
                    ISch_Document sheet = LiveDesign.RequireSchematic(docPath, load: true);
                    var ids = new List<string>();
                    var names = new List<string>();
                    LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
                    {
                        if (item is ISch_Component comp)
                        {
                            string des = comp.GetState_SchDesignator()?.GetState_Text()?.Trim() ?? string.Empty;
                            if (wantedExact.Contains(des) || wantedBase.Contains(des))
                            {
                                string uid = comp.GetState_UniqueId() ?? string.Empty;
                                if (uid.Length > 0)
                                {
                                    ids.Add(uid);
                                    names.Add(des);
                                }
                            }
                        }

                        return true;
                    });

                    if (ids.Count > 0 && (best == null || ids.Count > best.Value.Ids.Count))
                    {
                        best = (docPath, "SCH", ids, names);
                        if (ids.Count >= targets.Count)
                        {
                            break;
                        }
                    }
                }
                catch
                {
                }
            }
            else if (docKind == "PCB")
            {
                try
                {
                    IServerDocument? existing = client.GetDocumentByPath(docPath);
                    if (existing == null && kindFilter != "PCB")
                    {
                        continue;
                    }

                    IServerDocument? server = existing ?? client.OpenDocument("PCB", docPath);
                    if (server == null)
                    {
                        continue;
                    }

                    LiveBoard live = LiveBoard.Require(client, docPath);
                    var ids = new List<string>();
                    var names = new List<string>();
                    live.Walk(componentObjects: false, (primitive, _) =>
                    {
                        if (primitive is IPCB_Component comp)
                        {
                            string des = comp.GetState_Name()?.GetState_Text()?.Trim() ?? string.Empty;
                            if (wantedExact.Contains(des) || wantedBase.Contains(des))
                            {
                                string id = BoardObjects.IdOf(comp);
                                if (id.Length > 0)
                                {
                                    ids.Add(id);
                                    names.Add(des);
                                }
                            }
                        }
                    });

                    if (ids.Count > 0 && (best == null || ids.Count > best.Value.Ids.Count))
                    {
                        best = (docPath, "PCB", ids, names);
                        if (ids.Count >= targets.Count)
                        {
                            break;
                        }
                    }
                }
                catch
                {
                }
            }
        }

        if (best == null)
        {
            return (false, "None of " + string.Join(", ", targets) + " were found in open schematic or PCB documents.", null);
        }

        var chosen = best.Value;
        IServerDocument? docServer = client.GetDocumentByPath(chosen.Path) ?? client.OpenDocument(chosen.Kind, chosen.Path);
        if (docServer != null)
        {
            client.ShowDocument(docServer);
        }

        if (chosen.Kind == "SCH")
        {
            ShowOnSheet(chosen.Path, chosen.Ids);
        }
        else
        {
            ShowOnBoard(client, chosen.Path, chosen.Ids);
        }

        string matchedList = string.Join(", ", chosen.Names.Distinct(StringComparer.OrdinalIgnoreCase));
        return (true, "Zoomed to " + matchedList + " on " + System.IO.Path.GetFileName(chosen.Path), chosen.Path);
    }

    /// <summary>
    /// Locates a specific pin on a schematic component (or pad on a PCB component) such as
    /// <c>U14.12</c> or <c>J3-4</c> and zooms straight onto that pin/pad.
    /// </summary>
    internal static (bool Found, string Summary, string? DocumentPath) ShowPinDirect(
        IClient client,
        string designator,
        string pinName,
        string? preferredDocumentPath = null,
        string? targetKind = null)
    {
        string targetDes = (designator ?? string.Empty).Trim();
        string targetPin = (pinName ?? string.Empty).Trim();
        if (targetDes.Length == 0 || targetPin.Length == 0)
        {
            return (false, "Provide both a component designator and a pin/pad name.", null);
        }

        string baseDes = StripMultiPartSuffix(targetDes);
        string? kindFilter = NormalizeTargetKind(targetKind);
        List<(string Path, string Kind)> candidateDocs = BuildCandidateDocuments(client, preferredDocumentPath, kindFilter);

        foreach ((string docPath, string docKind) in candidateDocs)
        {
            if (docKind == "SCH")
            {
                try
                {
                    ISch_Document sheet = LiveDesign.RequireSchematic(docPath, load: true);
                    string? matchedPinId = null;
                    string? matchedLabel = null;
                    LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
                    {
                        if (item is ISch_Component comp)
                        {
                            string des = comp.GetState_SchDesignator()?.GetState_Text()?.Trim() ?? string.Empty;
                            if (MatchesDesignator(des, targetDes, baseDes))
                            {
                                int curPart = comp.GetState_CurrentPartID();
                                int curMode = comp.GetState_DisplayMode();
                                LiveDesign.Iterate(comp, TIterationDepth.eIterateAllLevels, child =>
                                {
                                    if (child is ISch_Pin pin)
                                    {
                                        int ownerPart = pin.GetState_OwnerPartId();
                                        bool activePart = ownerPart == 0 || curPart == -1 || ownerPart == curPart;
                                        bool activeMode = pin.GetState_OwnerPartDisplayMode() == curMode;
                                        if (!activePart || !activeMode)
                                        {
                                            return true;
                                        }

                                        string pDes = pin.GetState_Designator()?.Trim() ?? string.Empty;
                                        string pName = pin.GetState_Name()?.Trim() ?? string.Empty;
                                        if (string.Equals(pDes, targetPin, StringComparison.OrdinalIgnoreCase) ||
                                            string.Equals(pName, targetPin, StringComparison.OrdinalIgnoreCase))
                                        {
                                            string uid = pin.GetState_UniqueId() ?? string.Empty;
                                            if (uid.Length > 0)
                                            {
                                                matchedPinId = uid;
                                                matchedLabel = des + "." + (pDes.Length > 0 ? pDes : pName);
                                                return false;
                                            }
                                        }
                                    }

                                    return true;
                                });

                                if (matchedPinId != null)
                                {
                                    return false;
                                }
                            }
                        }

                        return true;
                    });

                    if (matchedPinId != null)
                    {
                        IServerDocument? server = client.GetDocumentByPath(docPath) ?? client.OpenDocument("SCH", docPath);
                        if (server != null)
                        {
                            client.ShowDocument(server);
                        }

                        ShowOnSheet(docPath, new List<string> { matchedPinId });
                        return (true, "Zoomed to pin " + matchedLabel + " on " + System.IO.Path.GetFileName(docPath), docPath);
                    }
                }
                catch
                {
                }
            }
            else if (docKind == "PCB")
            {
                try
                {
                    IServerDocument? existing = client.GetDocumentByPath(docPath);
                    if (existing == null && kindFilter != "PCB")
                    {
                        continue;
                    }

                    IServerDocument? server = existing ?? client.OpenDocument("PCB", docPath);
                    if (server == null)
                    {
                        continue;
                    }

                    LiveBoard live = LiveBoard.Require(client, docPath);
                    string? matchedPadId = null;
                    string? matchedLabel = null;
                    live.Walk(componentObjects: true, (primitive, owner) =>
                    {
                        if (matchedPadId != null)
                        {
                            return;
                        }

                        if (primitive is IPCB_Pad pad && owner != null)
                        {
                            string des = owner.GetState_Name()?.GetState_Text()?.Trim() ?? string.Empty;
                            string padName = pad.GetState_Name()?.Trim() ?? string.Empty;
                            if (MatchesDesignator(des, targetDes, baseDes) &&
                                string.Equals(padName, targetPin, StringComparison.OrdinalIgnoreCase))
                            {
                                matchedPadId = BoardObjects.IdOf(pad);
                                matchedLabel = des + "." + padName;
                            }
                        }
                    });

                    if (matchedPadId != null)
                    {
                        client.ShowDocument(server);
                        ShowOnBoard(client, docPath, new List<string> { matchedPadId });
                        return (true, "Zoomed to pad " + matchedLabel + " on " + System.IO.Path.GetFileName(docPath), docPath);
                    }
                }
                catch
                {
                }
            }
        }

        return (false, "Pin/pad " + targetDes + "." + targetPin + " was not found in open schematic or PCB documents.", null);
    }

    /// <summary>
    /// Opens a <c>.SchLib</c> or <c>.PcbLib</c> (by full path or filename) and selects the named
    /// symbol or footprint. Refuses <c>.IntLib</c>.
    /// </summary>
    internal static (bool Found, string Summary, string? DocumentPath) ShowLibraryItemDirect(
        IClient client,
        string? libraryPathOrName,
        string itemName,
        bool? isSymbol = null)
    {
        string targetItem = (itemName ?? string.Empty).Trim();
        if (targetItem.Length == 0)
        {
            return (false, "No symbol or footprint name provided.", null);
        }

        if (!string.IsNullOrWhiteSpace(libraryPathOrName) &&
            libraryPathOrName!.Trim().EndsWith(".IntLib", StringComparison.OrdinalIgnoreCase))
        {
            return (false, "Opening .IntLib directly is refused because Altium shows a modal prompt.", null);
        }

        (string Path, string Kind)? resolved = !string.IsNullOrWhiteSpace(libraryPathOrName)
            ? LiveDesign.FindDocumentByNameOrPath(client, libraryPathOrName!)
            : null;
        if (resolved == null)
        {
            return (false, "Library '" + (libraryPathOrName ?? string.Empty) + "' was not found in open projects or editors.", null);
        }

        string libPath = resolved.Value.Path;
        string libKind = resolved.Value.Kind.ToUpperInvariant();
        if (libKind == "SCHLIB" || (isSymbol == true && libPath.EndsWith(".SchLib", StringComparison.OrdinalIgnoreCase)))
        {
            IServerDocument? server = client.GetDocumentByPath(libPath) ?? client.OpenDocument("SCHLIB", libPath);
            if (server != null)
            {
                client.ShowDocument(server);
            }

            (ISch_Lib lib, _) = LiveDesign.RequireSchLib(client, libPath, load: true);
            ISch_Component? matchedSym = null;
            LiveDesign.IterateLibComponents(lib, sym =>
            {
                string libRef = sym.GetState_LibReference()?.Trim() ?? string.Empty;
                if (string.Equals(libRef, targetItem, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(SchLibObjects.SymbolId(sym), targetItem, StringComparison.OrdinalIgnoreCase))
                {
                    matchedSym = sym;
                    return false;
                }

                return true;
            });

            if (matchedSym == null)
            {
                return (false, "Symbol '" + targetItem + "' was not found in " + System.IO.Path.GetFileName(libPath) + ".", libPath);
            }

            lib.SetState_Current_SchComponent(matchedSym);
            lib.GraphicallyInvalidate();
            return (true, "Opened symbol " + matchedSym.GetState_LibReference() + " in " + System.IO.Path.GetFileName(libPath), libPath);
        }

        if (libKind == "PCBLIB" || (isSymbol == false && libPath.EndsWith(".PcbLib", StringComparison.OrdinalIgnoreCase)))
        {
            IServerDocument? server = client.GetDocumentByPath(libPath) ?? client.OpenDocument("PCBLIB", libPath);
            if (server != null)
            {
                client.ShowDocument(server);
            }

            (IPCB_Library lib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, libPath);
            IPCB_LibComponent? matchedFp = null;
            int count = lib.ComponentCount();
            for (int i = 0; i < count; i++)
            {
                IPCB_LibComponent fp = lib.GetComponent(i);
                if (fp == null)
                {
                    continue;
                }

                string pattern = fp.GetState_Pattern()?.Trim() ?? string.Empty;
                if (string.Equals(pattern, targetItem, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(PcbLibObjects.FootprintId(fp), targetItem, StringComparison.OrdinalIgnoreCase))
                {
                    matchedFp = fp;
                    break;
                }
            }

            if (matchedFp == null)
            {
                return (false, "Footprint '" + targetItem + "' was not found in " + System.IO.Path.GetFileName(libPath) + ".", libPath);
            }

            lib.SetState_CurrentComponent(matchedFp);
            lib.SetBoardToComponentByName(matchedFp.GetState_Pattern());
            backing.Board.ViewManager_FullUpdate();
            return (true, "Opened footprint " + matchedFp.GetState_Pattern() + " in " + System.IO.Path.GetFileName(libPath), libPath);
        }

        return (false, System.IO.Path.GetFileName(libPath) + " is not a .SchLib or .PcbLib document.", libPath);
    }

    private static string StripMultiPartSuffix(string designator)
    {
        if (designator.Length >= 3 && char.IsLetter(designator[designator.Length - 1]) && char.IsDigit(designator[designator.Length - 2]))
        {
            return designator.Substring(0, designator.Length - 1);
        }

        return designator;
    }

    private static bool MatchesDesignator(string candidate, string target, string baseTarget) =>
        string.Equals(candidate, target, StringComparison.OrdinalIgnoreCase) ||
        string.Equals(candidate, baseTarget, StringComparison.OrdinalIgnoreCase);

    private static string? NormalizeTargetKind(string? targetKind)
    {
        if (string.IsNullOrWhiteSpace(targetKind))
        {
            return null;
        }

        string k = targetKind!.Trim().ToUpperInvariant();
        return k is "SCH" or "PCB" ? k : null;
    }

    private static List<(string Path, string Kind)> BuildCandidateDocuments(
        IClient client,
        string? preferredDocumentPath,
        string? kindFilter)
    {
        var candidateDocs = new List<(string Path, string Kind)>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void AddCandidate(string? docPath, string? docKind)
        {
            if (string.IsNullOrWhiteSpace(docPath) || !seen.Add(docPath!))
            {
                return;
            }

            string k = (docKind ?? string.Empty).ToUpperInvariant();
            if (kindFilter != null && k != kindFilter)
            {
                return;
            }

            if (k is "SCH" or "PCB")
            {
                candidateDocs.Add((docPath!, k));
            }
        }

        if (!string.IsNullOrWhiteSpace(preferredDocumentPath))
        {
            (string Path, string Kind)? pref = LiveDesign.FindDocumentByNameOrPath(client, preferredDocumentPath!);
            if (pref.HasValue)
            {
                AddCandidate(pref.Value.Path, pref.Value.Kind);
            }
        }

        try
        {
            (string curPath, string curKind) = new LiveDesign(client).CurrentDocument();
            AddCandidate(curPath, curKind);
        }
        catch
        {
        }

        var orderedProjects = new List<IProject>();
        try
        {
            string focused = LiveDesign.FocusedProjectPath();
            List<IProject> open = LiveDesign.OpenProjects();
            foreach (IProject p in open)
            {
                if (LiveDesign.SamePath(p.DM_ProjectFullPath(), focused))
                {
                    orderedProjects.Add(p);
                }
            }

            foreach (IProject p in open)
            {
                if (!orderedProjects.Contains(p))
                {
                    orderedProjects.Add(p);
                }
            }
        }
        catch
        {
        }

        if (kindFilter != "PCB")
        {
            foreach (IProject proj in orderedProjects)
            {
                foreach (IDocument doc in LiveDesign.LogicalDocuments(proj))
                {
                    if (string.Equals(doc.DM_DocumentKind(), "SCH", StringComparison.OrdinalIgnoreCase))
                    {
                        AddCandidate(doc.DM_FullPath(), "SCH");
                    }
                }
            }
        }

        if (kindFilter != "SCH")
        {
            foreach (IProject proj in orderedProjects)
            {
                foreach (IDocument doc in LiveDesign.LogicalDocuments(proj))
                {
                    if (string.Equals(doc.DM_DocumentKind(), "PCB", StringComparison.OrdinalIgnoreCase))
                    {
                        AddCandidate(doc.DM_FullPath(), "PCB");
                    }
                }
            }
        }

        return candidateDocs;
    }

    private static List<string> ShowOnSheet(string path, List<string> ids)
    {
        ISch_Document sheet = LiveDesign.RequireSchematic(path, load: true);
        var found = new Dictionary<string, ISch_BasicContainer>(StringComparer.Ordinal);
        var remaining = new HashSet<string>(ids, StringComparer.Ordinal);
        LiveDesign.Iterate(sheet, TIterationDepth.eIterateAllLevels, item =>
        {
            string id = item.GetState_UniqueId() ?? string.Empty;
            if (remaining.Remove(id))
            {
                found[id] = item;
            }

            return remaining.Count > 0;
        });
        List<string> shown = ids.Where(found.ContainsKey).ToList();
        if (shown.Count > 0)
        {
            var model = sheet as SCHInterfaces.ISchDocument ??
                throw new OperationException(500, "highlight_unavailable", "Altium did not expose highlighting for " + path + ".");
            ISafeInterfaceList list = new EdpUtils.SafeInterfaceList(null);
            shown.ForEach(id => list.Add_ISafeInterfaceList(found[id]));
            model.Navigate_HighlightObjectList(list, new THighlightMethodSet(THighlightMethod.eHighlight_Zoom, THighlightMethod.eHighlight_Select), true);
            sheet.GraphicallyInvalidate();
        }

        return shown;
    }

    private static List<string> ShowInSchLib(IClient client, string path, List<string> ids)
    {
        (ISch_Lib lib, _) = LiveDesign.RequireSchLib(client, path, load: true);
        var wanted = new HashSet<string>(ids, StringComparer.Ordinal);
        var found = new Dictionary<string, (ISch_Component Symbol, ISch_BasicContainer Item)>(StringComparer.Ordinal);
        LiveDesign.IterateLibComponents(lib, sym =>
        {
            string symId = SchLibObjects.SymbolId(sym);
            if (wanted.Contains(symId))
            {
                found[symId] = (sym, sym);
            }

            LiveDesign.Iterate(sym, TIterationDepth.eIterateAllLevels, child =>
            {
                string cid = child.GetState_UniqueId() ?? string.Empty;
                if (cid.Length > 0 && wanted.Contains(cid))
                {
                    found[cid] = (sym, child);
                }

                return true;
            });
            return true;
        });

        List<string> shown = ids.Where(found.ContainsKey).ToList();
        if (shown.Count > 0)
        {
            ISch_Component firstSymbol = found[shown[0]].Symbol;
            lib.SetState_Current_SchComponent(firstSymbol);
            lib.GraphicallyInvalidate();
        }

        return shown;
    }

    private static List<string> ShowInPcbLib(IClient client, string path, List<string> ids)
    {
        (IPCB_Library lib, LiveBoard backing) = LiveBoard.RequirePcbLib(client, path);
        var wanted = new HashSet<string>(ids, StringComparer.Ordinal);
        var found = new Dictionary<string, IPCB_LibComponent>(StringComparer.Ordinal);
        int count = lib.ComponentCount();
        for (int i = 0; i < count; i++)
        {
            IPCB_LibComponent fp = lib.GetComponent(i);
            if (fp == null)
            {
                continue;
            }

            string fpId = PcbLibObjects.FootprintId(fp);
            if (wanted.Contains(fpId))
            {
                found[fpId] = fp;
            }

            PcbLibObjects.WalkFootprint(fp, child =>
            {
                string cid = BoardObjects.IdOf(child);
                if (cid.Length > 0 && wanted.Contains(cid))
                {
                    found[cid] = fp;
                }
            });
        }

        List<string> shown = ids.Where(found.ContainsKey).ToList();
        if (shown.Count > 0)
        {
            IPCB_LibComponent firstFp = found[shown[0]];
            lib.SetState_CurrentComponent(firstFp);
            lib.SetBoardToComponentByName(firstFp.GetState_Pattern());
            backing.Board.ViewManager_FullUpdate();
        }

        return shown;
    }

    /// <summary>Selects the objects and zooms to them; a union's id shows its members.</summary>
    private static List<string> ShowOnBoard(IClient client, string path, List<string> ids)
    {
        LiveBoard live = LiveBoard.Require(client, path);
        var wanted = new HashSet<string>(ids, StringComparer.Ordinal);
        var unions = new Dictionary<int, string>();
        foreach (string id in ids.Where(id => id.StartsWith("union:", StringComparison.Ordinal)))
        {
            if (int.TryParse(id.Substring("union:".Length), out int index))
            {
                unions[index] = id;
            }
        }

        var primitives = new List<IPCB_Primitive>();
        var shown = new HashSet<string>(StringComparer.Ordinal);
        live.Walk(componentObjects: true, (primitive, owner) =>
        {
            string id = BoardObjects.IdOf(primitive);
            int union = primitive.GetState_UnionIndex();
            if (wanted.Contains(id))
            {
                primitives.Add(primitive);
                shown.Add(id);
            }
            else if (union > 0 && unions.TryGetValue(union, out string? unionId))
            {
                primitives.Add(primitive);
                shown.Add(unionId);
            }
        });

        IPCB_Board board = live.Board;
        board.SelectedObjects_BeginUpdate();
        try
        {
            board.SelectedObjects_Clear();
            primitives.ForEach(board.SelectedObjects_Add);
        }
        finally
        {
            board.SelectedObjects_EndUpdate();
        }

        if (primitives.Count > 0)
        {
            primitives.ForEach(board.AddObjectToHighlightObjectList);
            board.SetState_Navigate_HighlightObjectList(new THighlightMethodSet(THighlightMethod.eHighlight_Zoom, THighlightMethod.eHighlight_Select), true);
        }

        board.ViewManager_FullUpdate();
        return ids.Where(shown.Contains).ToList();
    }

    private static (string Path, string Kind) Document(IClient client, JsonElement input)
    {
        string requested = input.TryGetProperty("document_path", out JsonElement value) ? (value.GetString() ?? string.Empty).Trim() : string.Empty;
        if (requested.Length > 0)
        {
            requested = ReadOperations.RequireAbsolutePath(input, "document_path");
            (string path, string kind) = LiveDesign.FindDocument(client, requested) ?? throw OperationException.NotFound(
                "document_not_found", "No open project or open editor has the document " + requested + ". Call list_project_documents for exact paths.");
            return (path, Kind(kind));
        }

        (string currentPath, string currentKind) = new LiveDesign(client).CurrentDocument();
        if (currentPath.Length == 0)
        {
            throw OperationException.NotFound("no_current_document", "No sheet, library or board is in the active editor tab; pass document_path.");
        }

        return (currentPath, Kind(currentKind));
    }

    private static string Kind(string? documentKind) =>
        string.Equals(documentKind, "SCH", StringComparison.OrdinalIgnoreCase) ? "sheet"
        : string.Equals(documentKind, "SCHLIB", StringComparison.OrdinalIgnoreCase) ? "schlib"
        : string.Equals(documentKind, "PCBLIB", StringComparison.OrdinalIgnoreCase) ? "pcblib"
        : string.Equals(documentKind, "PCB", StringComparison.OrdinalIgnoreCase) ? "board"
        : throw OperationException.BadInput("The document is a " + documentKind + " document; selection works on sheets (.SchDoc), schematic libraries (.SchLib), footprint libraries (.PcbLib) and boards (.PcbDoc).");
}
