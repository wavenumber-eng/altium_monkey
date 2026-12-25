#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_MBA2.SDK;
using RT_Workspace;
using Rt_Schematic;
using Rt_SystemDesign.Interfaces;
using Rt_UnifiedDataModel;

namespace AgentMonkey.Altium;

/// <summary>
/// Reads live Altium Multi-Board documents:
/// - Multi-Board Schematic (.MbsDoc): modules, entries, connections, parameters, text
/// - Multi-Board Assembly (.MbaDoc): 3D parts (mm pose via 4x4 transform) and mates
/// </summary>
internal static class MultiBoardObjects
{
    internal static bool IsMbsKind(string? kind, string path)
    {
        if (path.EndsWith(".MbsDoc", StringComparison.OrdinalIgnoreCase)) return true;
        string k = (kind ?? string.Empty).ToUpperInvariant();
        return k is "SDDOC" or "MBS" or "MBSDOC" or "MULTIBOARDSCHEMATIC" or "SYSTEMDESIGN";
    }

    internal static bool IsMbaKind(string? kind, string path)
    {
        if (path.EndsWith(".MbaDoc", StringComparison.OrdinalIgnoreCase)) return true;
        string k = (kind ?? string.Empty).ToUpperInvariant();
        return k is "MBA" or "MBADOC" or "MULTIBOARDASSEMBLY" or "MBA2";
    }

    internal static IMBA2_SDK_Document RequireMba(IClient client, string path)
    {
        IServerDocument? doc = client.GetDocumentByPath(path);
        if (doc == null)
        {
            throw new OperationException(
                409,
                "mba_not_open",
                "Multi-Board Assembly '" + Path.GetFileName(path) + "' is not currently open in Altium. " +
                "Auto-opening a 3D .MbaDoc rebuilds heavy 3D STEP models on Altium's UI thread and can stall the UI for 30-120+ seconds. " +
                "For live electrical multi-board review, call get_multiboard_system on the .PrjMbd (.MbsDoc). " +
                "For fast headless inspection without stalling Altium's UI, run `x3 inspect mba \"" + path + "\" --json`, " +
                "`x3 compile <project.PrjMbd>`, or `x3 inspect system-nets <project.PrjMbd> --json`. " +
                "Only ask the user to open the .MbaDoc manually in Altium if live 3D mechanical updates, clearance checks, or STEP export are actually needed.");
        }

        return doc as IMBA2_SDK_Document ??
            throw new OperationException(500, "mba_unavailable", "Altium opened " + path + ", but it does not expose IMBA2_SDK_Document.");
    }

    internal static (IServerDocument ServerDoc, ISch_Document? SchDoc) RequireMbs(IClient client, string path)
    {
        IServerDocument? serverDoc = client.GetDocumentByPath(path)
            ?? client.OpenDocument("SdDoc", path)
            ?? client.OpenDocument("MultiBoardSchematic", path);
        if (serverDoc == null)
        {
            throw new OperationException(500, "mbs_unavailable", "Altium did not open Multi-Board Schematic " + path + ".");
        }

        ISch_Document? schDoc = serverDoc as ISch_Document ?? LiveDesign.SchServer.GetSchDocumentByPath(path);
        return (serverDoc, schDoc);
    }

    internal static ISdDocument? TryPinSdDocument(IClient client, string mbsPath, IProject? owningProject = null)
    {
        // Pin strongly via IUnifiedDataModel.BeginRead()/LoadDocumentByPath to prevent Altium's WeakReference GC drop!
        IProject? proj = owningProject ?? FindOwningProject(mbsPath);
        if (proj != null)
        {
            try
            {
                IUnifiedDataModel? dm = proj.DM_DataModel();
                if (dm != null)
                {
                    dm.BeginRead();
                    try
                    {
                        if (dm.LoadDocumentByPath(mbsPath) is ISdDocument loaded)
                        {
                            return loaded;
                        }
                    }
                    finally
                    {
                        dm.EndRead();
                    }
                }
            }
            catch
            {
                // Fall through to open server document check.
            }
        }

        try
        {
            IServerDocument? open = client.GetDocumentByPath(mbsPath);
            if (open is ISdDocument sd)
            {
                return sd;
            }
        }
        catch { }

        return null;
    }

    private static IProject? FindOwningProject(string docPath)
    {
        foreach (IProject project in LiveDesign.OpenProjects())
        {
            foreach (IDocument doc in LiveDesign.LogicalDocuments(project))
            {
                if (LiveDesign.SamePath(doc.DM_FullPath() ?? string.Empty, docPath))
                {
                    return project;
                }
            }
        }

        return null;
    }

    internal static void VisitMbs(IServerDocument serverDoc, ISch_Document? schDoc, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        string mbsPath = serverDoc.GetFileName() ?? string.Empty;
        ISdDocument? sdDoc = serverDoc as ISdDocument ?? (mbsPath.Length > 0 ? TryPinSdDocument(DXP.GlobalVars.Client, mbsPath) : null);

        if (sdDoc != null)
        {
            VisitSdDocument(sdDoc, warnings, visit);
            return;
        }

        if (schDoc == null)
        {
            // Newly created or SystemDesignerDrawing-hosted .MbsDoc without populated ISdDocument:
            return;
        }

        // Fallback for schematic-backed .MbsDoc fixtures:
        SheetObjects.Visit(schDoc, writer, warnings, found =>
        {
            string mappedKind = found.Row.Kind switch
            {
                "sheet_symbol" => "module",
                "wire" => "connection",
                _ => found.Row.Kind,
            };
            if (mappedKind == found.Row.Kind)
            {
                visit(found);
                return;
            }

            var remappedRow = new ObjectRow(found.Row.Id, mappedKind)
            {
                Parent = found.Row.Parent,
                Layer = found.Row.Layer,
                Net = found.Row.Net,
                Union = found.Row.Union,
                Bounds = found.Row.Bounds,
                Texts = found.Row.Texts,
            };
            visit(new FoundObject(remappedRow, found.Write));
        });
    }

    private static void VisitSdDocument(ISdDocument sdDoc, ReadWarnings warnings, Action<FoundObject> visit)
    {
        int modCount = warnings.Try(() => sdDoc.GetModuleCount(), 0, "ISdDocument.GetModuleCount");
        for (int i = 0; i < modCount; i++)
        {
            int idx = i;
            ISdModule? mod = warnings.Try<ISdModule?>(() => sdDoc.GetModule(idx), null, "ISdModule " + idx);
            if (mod == null) continue;
            string id = mod.GetId() ?? ("module:" + idx);
            string des = mod.GetDesignator() ?? string.Empty;
            string title = mod.GetTitle() ?? string.Empty;
            string source = mod.GetSource() ?? string.Empty;
            string boardFile = mod.GetBoardFileName() ?? string.Empty;
            var row = new ObjectRow(id, "module")
            {
                Texts = new[] { des, title, source, boardFile },
            };
            visit(new FoundObject(row, w =>
            {
                w.Json.WriteString("designator", des);
                w.Json.WriteString("name", title);
                w.Json.WriteString("source_document", source);
                w.Json.WriteString("file_name", boardFile);
            }));
        }

        int connCount = warnings.Try(() => sdDoc.GetConnectionCount(), 0, "ISdDocument.GetConnectionCount");
        for (int i = 0; i < connCount; i++)
        {
            int idx = i;
            ISdConnection? conn = warnings.Try<ISdConnection?>(() => sdDoc.GetConnection(idx), null, "ISdConnection " + idx);
            if (conn == null) continue;
            string id = conn.GetId() ?? ("connection:" + idx);
            string des = conn.GetDesignator() ?? string.Empty;
            string connKind = AltiumNames.EnumText(conn.GetConnectionType().ToString());
            string source = conn.GetSource() ?? string.Empty;
            var row = new ObjectRow(id, "connection")
            {
                Texts = new[] { des, connKind, source },
            };
            visit(new FoundObject(row, w =>
            {
                w.Json.WriteString("designator", des);
                w.Json.WriteString("name", des);
                w.Json.WriteString("description", connKind);
                w.Json.WriteString("source_document", source);
            }));
        }
    }

    internal static void VisitMba(IMBA2_SDK_Document mba, ObjectWriter writer, ReadWarnings warnings, Action<FoundObject> visit)
    {
        IMBA2_SDK_DataModel? model = warnings.Try<IMBA2_SDK_DataModel?>(() => mba.GetDataModel(), null, "MBA data model");
        int partCount = warnings.Try(() => mba.GetPartCount(), 0, "MBA part count");
        for (int i = 0; i < partCount; i++)
        {
            int idx = i;
            IMBA2_SDK_Part? part = warnings.Try<IMBA2_SDK_Part?>(() => mba.GetPart(idx), null, "MBA part " + idx);
            if (part == null) continue;
            FoundObject? found = warnings.Try<FoundObject?>(() => ReadPart(part), null, "MBA part " + idx);
            if (found != null) visit(found);
        }

        IMBA2_SDK_ArrayList? mates = model == null ? null : warnings.Try<IMBA2_SDK_ArrayList?>(() => model.GetMates(), null, "MBA mates");
        int mateCount = mates == null ? 0 : warnings.Try(() => mates.GetCount(), 0, "MBA mate count");
        for (int i = 0; i < mateCount; i++)
        {
            int idx = i;
            if (warnings.Try<IMBA2_SDK_CoreObject?>(() => mates!.GetItems(idx), null, "MBA mate " + idx) is IMBA2_SDK_MatingPair mate)
            {
                FoundObject? found = warnings.Try<FoundObject?>(() => ReadMate(mate), null, "MBA mate " + idx);
                if (found != null) visit(found);
            }
        }
    }

    internal static FoundObject ReadPart(IMBA2_SDK_Part part)
    {
        string id = "part:" + part.GetPartId();
        string name = part.GetName() ?? string.Empty;
        string partType = AltiumNames.EnumText(part.GetPartType().ToString());
        string sourceDoc = part.GetDocumentPath() ?? part.GetDesignFileName() ?? string.Empty;
        MultiBoardMath.Pose3D pose = ToPose(part.GetTransform());

        // Multi-Board Assembly poses are always expressed explicitly in millimetres (assembly_origin),
        // independent of Altium's 32-bit PCB coordinate grid, avoiding 5.45m overflow and mil/mm mixing.
        var row = new ObjectRow(id, "part")
        {
            Texts = new[] { name, sourceDoc, partType },
        };
        return new FoundObject(row, w =>
        {
            w.Json.WriteString("name", name);
            w.Json.WriteString("part_type", partType);
            w.Json.WriteString("source_document", sourceDoc);
            w.Json.WriteStartObject("location");
            w.Json.WriteNumber("x", pose.X);
            w.Json.WriteNumber("y", pose.Y);
            w.Json.WriteEndObject();
            w.Json.WriteNumber("z", pose.Z);
            w.Json.WriteNumber("rotation_x", pose.RotationX);
            w.Json.WriteNumber("rotation_y", pose.RotationY);
            w.Json.WriteNumber("rotation_z", pose.RotationZ);
        });
    }

    internal static FoundObject ReadMate(IMBA2_SDK_MatingPair mate)
    {
        string id = "mate:" + mate.GetMateId();
        string mateType = AltiumNames.EnumText(mate.GetMateType().ToString());
        string orientation = AltiumNames.EnumText(mate.GetMateOrientation().ToString());
        string partA = mate.GetItemA()?.GetFace()?.GetComponent()?.GetPart()?.GetName() ?? string.Empty;
        string partB = mate.GetItemB()?.GetFace()?.GetComponent()?.GetPart()?.GetName() ?? string.Empty;
        string label = (partA.Length > 0 || partB.Length > 0) ? (partA + " <-> " + partB) : id;
        var row = new ObjectRow(id, "mate")
        {
            Texts = new[] { label, mateType, orientation },
        };
        return new FoundObject(row, w =>
        {
            w.Json.WriteString("name", label);
            w.Json.WriteString("mate_type", mateType);
            w.Json.WriteString("description", orientation);
        });
    }

    internal static MultiBoardMath.Pose3D ToPose(TMBAMat4 m) =>
        MultiBoardMath.ToPose(new[]
        {
            m.M00, m.M01, m.M02, m.M03,
            m.M10, m.M11, m.M12, m.M13,
            m.M20, m.M21, m.M22, m.M23,
            m.M30, m.M31, m.M32, m.M33,
        });

    internal static TMBAMat4 FromPose(MultiBoardMath.Pose3D pose)
    {
        double[] d = MultiBoardMath.FromPose(pose);
        return new TMBAMat4
        {
            M00 = d[0], M01 = d[1], M02 = d[2], M03 = d[3],
            M10 = d[4], M11 = d[5], M12 = d[6], M13 = d[7],
            M20 = d[8], M21 = d[9], M22 = d[10], M23 = d[11],
            M30 = d[12], M31 = d[13], M32 = d[14], M33 = d[15],
        };
    }
}
