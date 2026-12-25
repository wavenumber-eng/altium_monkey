#nullable enable

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.DesignObjects;
using AgentMonkey.Core.Operations;
using RT_ClientServerInterface;
using RT_MBA2.SDK;

namespace AgentMonkey.Altium;

/// <summary>
/// Object editor for Multi-Board Assembly documents (.MbaDoc):
/// - create_objects: add PCB (.PcbDoc), STEP (.step/.stp), or sub-assembly (.MbaDoc) parts with optional 3D pose (mm)
/// - update_objects: update part 3D pose (location, z, rotation_x/y/z in mm/degrees) with expect conflict checks
/// - delete_objects: remove parts or mates
/// </summary>
internal sealed class MultiBoardEdit : IObjectEditor
{
    private readonly IClient client;
    private readonly IMBA2_SDK_Document mba;

    internal MultiBoardEdit(IClient client, string path, Utf8JsonWriter json, LengthUnit unit)
    {
        this.client = client;
        mba = MultiBoardObjects.RequireMba(client, path);
        Path = path;
        // Multi-Board Assemblies always report and accept poses in assembly millimetres.
        Writer = new ObjectWriter(json, LengthUnit.Mm, 0, 0);
        Extent = default;
        SnapGrid = null;
    }

    public string Path { get; }

    public string Kind => "mba";

    public ObjectWriter Writer { get; }

    public CoordBox Extent { get; }

    public long? SnapGrid { get; }

    public EditResult Create(List<JsonElement> objects, bool dryRun)
    {
        var problems = new List<string>();
        for (int i = 0; i < objects.Count; i++)
        {
            string where = "objects[" + i + "]";
            JsonElement item = objects[i];
            string kind = ObjectEdits.Text(item, "kind") ?? string.Empty;
            if (kind != "part")
            {
                problems.Add(where + ": create_objects on a Multi-Board Assembly (.MbaDoc) creates kind \"part\" (with source_document).");
                continue;
            }

            HashSet<string> given = ObjectEdits.Given(item);
            ObjectEdits.Fields(where, kind, given, new[] { "source_document" }, new[] { "location", "z", "rotation_x", "rotation_y", "rotation_z" }, problems);
            string src = ObjectEdits.Text(item, "source_document") ?? string.Empty;
            if (!ReadOperations.TryNormalizeAbsolutePath(src, out string fullSrc) || !File.Exists(fullSrc))
            {
                problems.Add(where + ".source_document must be an existing full path to a .PcbDoc, .step/.stp, or .MbaDoc file.");
            }
            else
            {
                string ext = System.IO.Path.GetExtension(fullSrc).ToUpperInvariant();
                if (ext is not (".PCBDOC" or ".STEP" or ".STP" or ".MBADOC"))
                {
                    problems.Add(where + ".source_document must end in .PcbDoc, .step, .stp, or .MbaDoc.");
                }
                else if (ext is ".STEP" or ".STP" && !ReadOperations.IsValidStepFile(fullSrc))
                {
                    problems.Add(where + ".source_document does not have a valid ISO-10303-21 STEP header.");
                }
            }

            ValidateFinitePoseFields(item, where, problems);
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        if (dryRun)
        {
            result.Created.AddRange(objects.Select(item => ObjectEdits.Planned(item, "part", string.Empty)));
            return result;
        }

        var madeIds = new List<string>();
        foreach (JsonElement item in objects)
        {
            ReadOperations.TryNormalizeAbsolutePath(ObjectEdits.Text(item, "source_document"), out string src);
            string ext = System.IO.Path.GetExtension(src).ToUpperInvariant();
            var addedParts = new List<IMBA2_SDK_Part>();
            if (ext == ".PCBDOC")
            {
                IMBA2_SDK_Part? p = mba.AddPCBPart(src);
                if (p != null) addedParts.Add(p);
            }
            else if (ext is ".STEP" or ".STP")
            {
                IMBA2_SDK_Part? p = mba.AddSTEPPart(src);
                if (p != null) addedParts.Add(p);
            }
            else
            {
                IMBA2_SDK_ArrayList? list = mba.AddMBAPart(src);
                int count = list?.GetCount() ?? 0;
                for (int k = 0; k < count; k++)
                {
                    if (list!.GetItems(k) is IMBA2_SDK_Part p) addedParts.Add(p);
                }
            }

            if (addedParts.Count == 0)
            {
                throw new OperationException(500, "create_failed", "Altium did not add part from " + src + ".");
            }

            bool hasPose = item.TryGetProperty("location", out _) || item.TryGetProperty("z", out _) ||
                item.TryGetProperty("rotation_x", out _) || item.TryGetProperty("rotation_y", out _) || item.TryGetProperty("rotation_z", out _);
            foreach (IMBA2_SDK_Part part in addedParts)
            {
                if (hasPose)
                {
                    MultiBoardMath.Pose3D cur = MultiBoardObjects.ToPose(part.GetTransform());
                    double x = item.TryGetProperty("location", out JsonElement loc) ? loc.GetProperty("x").GetDouble() : cur.X;
                    double y = item.TryGetProperty("location", out JsonElement loc2) ? loc2.GetProperty("y").GetDouble() : cur.Y;
                    double z = ObjectEdits.Number(item, "z") ?? cur.Z;
                    double rx = ObjectEdits.Number(item, "rotation_x") ?? cur.RotationX;
                    double ry = ObjectEdits.Number(item, "rotation_y") ?? cur.RotationY;
                    double rz = ObjectEdits.Number(item, "rotation_z") ?? cur.RotationZ;
                    mba.SetPartTransform(part, MultiBoardObjects.FromPose(new MultiBoardMath.Pose3D(x, y, z, rx, ry, rz)));
                }

                madeIds.Add("part:" + part.GetPartId());
            }
        }

        mba.SetModified(true);
        result.Created.AddRange(ReadBack(madeIds));
        return result;
    }

    public EditResult Update(List<JsonElement> changes, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, IMBA2_SDK_Part> parts = IndexParts();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        var work = new List<(string Id, IMBA2_SDK_Part Part, TMBAMat4 OldMat, MultiBoardMath.Pose3D NextPose)>();

        for (int i = 0; i < changes.Count; i++)
        {
            string where = "changes[" + i + "]";
            string id = ObjectEdits.Text(changes[i], "id") ?? string.Empty;
            if (!seen.Add(id))
            {
                problems.Add(where + ": " + id + " appears in an earlier change; combine all fields into one change.");
                continue;
            }

            if (!parts.TryGetValue(id, out IMBA2_SDK_Part? part))
            {
                problems.Add(where + ": no Multi-Board part has id " + id + ".");
                continue;
            }

            JsonElement set = changes[i].GetProperty("set");
            JsonElement expect = changes[i].GetProperty("expect");
            var setNames = set.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
            var expectNames = expect.EnumerateObject().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
            if (setNames.Count == 0 || !setNames.SetEquals(expectNames))
            {
                problems.Add(where + ": expect must match the exact fields in set.");
                continue;
            }

            ValidateFinitePoseFields(set, where + ".set", problems);
            TMBAMat4 oldMat = part.GetTransform();
            MultiBoardMath.Pose3D cur = MultiBoardObjects.ToPose(oldMat);
            double nx = cur.X, ny = cur.Y, nz = cur.Z, nrx = cur.RotationX, nry = cur.RotationY, nrz = cur.RotationZ;
            foreach (JsonProperty prop in set.EnumerateObject())
            {
                JsonElement exp = expect.GetProperty(prop.Name);
                switch (prop.Name)
                {
                    case "location":
                        double ex = exp.GetProperty("x").GetDouble();
                        double ey = exp.GetProperty("y").GetDouble();
                        if (Math.Abs(ex - cur.X) > 0.01 || Math.Abs(ey - cur.Y) > 0.01)
                        {
                            problems.Add(where + ": location does not match expected position (mm).");
                        }

                        nx = prop.Value.GetProperty("x").GetDouble();
                        ny = prop.Value.GetProperty("y").GetDouble();
                        break;
                    case "z":
                        if (Math.Abs(exp.GetDouble() - cur.Z) > 0.01) problems.Add(where + ": z does not match expected value (mm).");
                        nz = prop.Value.GetDouble();
                        break;
                    case "rotation_x":
                        if (Math.Abs(exp.GetDouble() - cur.RotationX) > 0.05) problems.Add(where + ": rotation_x does not match expected value.");
                        nrx = prop.Value.GetDouble();
                        break;
                    case "rotation_y":
                        if (Math.Abs(exp.GetDouble() - cur.RotationY) > 0.05) problems.Add(where + ": rotation_y does not match expected value.");
                        nry = prop.Value.GetDouble();
                        break;
                    case "rotation_z":
                        if (Math.Abs(exp.GetDouble() - cur.RotationZ) > 0.05) problems.Add(where + ": rotation_z does not match expected value.");
                        nrz = prop.Value.GetDouble();
                        break;
                    default:
                        problems.Add(where + ": field " + prop.Name + " cannot be updated on a Multi-Board part (allowed: location, z, rotation_x, rotation_y, rotation_z).");
                        break;
                }
            }

            work.Add((id, part, oldMat, new MultiBoardMath.Pose3D(nx, ny, nz, nrx, nry, nrz)));
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        if (dryRun)
        {
            result.Updated.AddRange(ReadBack(work.Select(w => w.Id).ToList()));
            return result;
        }

        var reverts = new Stack<Action>();
        try
        {
            foreach (var (_, part, oldMat, nextPose) in work)
            {
                mba.SetPartTransform(part, MultiBoardObjects.FromPose(nextPose));
                reverts.Push(() => mba.SetPartTransform(part, oldMat));
            }
        }
        catch (Exception ex)
        {
            throw SchEdit.Reverted(new OperationException(500, "edit_failed", "Altium refused the Multi-Board transform update: " + ex.Message), SchEdit.Revert(reverts, "update_objects"));
        }

        mba.SetModified(true);
        result.Updated.AddRange(ReadBack(work.Select(w => w.Id).ToList()));
        return result;
    }

    public EditResult Delete(List<string> ids, bool dryRun)
    {
        var problems = new List<string>();
        Dictionary<string, IMBA2_SDK_Part> parts = IndexParts();
        Dictionary<string, IMBA2_SDK_MatingPair> mates = IndexMates();
        foreach (string id in ids)
        {
            if (!parts.ContainsKey(id) && !mates.ContainsKey(id))
            {
                problems.Add("No Multi-Board part or mate has id " + id + ".");
            }
        }

        if (problems.Count > 0)
        {
            throw SchEdit.Refused(problems);
        }

        var result = new EditResult();
        result.Deleted.AddRange(ReadBack(ids));
        if (dryRun)
        {
            return result;
        }

        foreach (string id in ids)
        {
            if (mates.TryGetValue(id, out IMBA2_SDK_MatingPair? mate))
            {
                mba.RemoveMate(mate);
            }
            else if (parts.TryGetValue(id, out IMBA2_SDK_Part? part))
            {
                mba.RemovePart(part);
            }
        }

        mba.SetModified(true);
        return result;
    }

    private static void ValidateFinitePoseFields(JsonElement obj, string where, List<string> problems)
    {
        if (obj.TryGetProperty("location", out JsonElement loc) && loc.ValueKind == JsonValueKind.Object)
        {
            if (!double.IsFinite(loc.GetProperty("x").GetDouble()) || !double.IsFinite(loc.GetProperty("y").GetDouble()))
            {
                problems.Add(where + ".location coordinates must be finite numbers.");
            }
        }

        foreach (string field in new[] { "z", "rotation_x", "rotation_y", "rotation_z" })
        {
            if (ObjectEdits.Number(obj, field) is double v && !double.IsFinite(v))
            {
                problems.Add(where + "." + field + " must be a finite number.");
            }
        }
    }

    private Dictionary<string, IMBA2_SDK_Part> IndexParts()
    {
        var map = new Dictionary<string, IMBA2_SDK_Part>(StringComparer.Ordinal);
        int count = mba.GetPartCount();
        for (int i = 0; i < count; i++)
        {
            IMBA2_SDK_Part? p = mba.GetPart(i);
            if (p != null) map["part:" + p.GetPartId()] = p;
        }

        return map;
    }

    private Dictionary<string, IMBA2_SDK_MatingPair> IndexMates()
    {
        var map = new Dictionary<string, IMBA2_SDK_MatingPair>(StringComparer.Ordinal);
        IMBA2_SDK_ArrayList? list = mba.GetDataModel()?.GetMates();
        int count = list?.GetCount() ?? 0;
        for (int i = 0; i < count; i++)
        {
            if (list!.GetItems(i) is IMBA2_SDK_MatingPair m) map["mate:" + m.GetMateId()] = m;
        }

        return map;
    }

    private List<FoundObject> ReadBack(List<string> ids)
    {
        var wanted = new HashSet<string>(ids, StringComparer.Ordinal);
        var found = new Dictionary<string, FoundObject>(StringComparer.Ordinal);
        MultiBoardObjects.VisitMba(mba, Writer, new ReadWarnings(), item =>
        {
            if (wanted.Contains(item.Row.Id)) found[item.Row.Id] = item;
        });
        return ids.Where(found.ContainsKey).Select(id => found[id]).ToList();
    }
}
