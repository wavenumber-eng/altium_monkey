#nullable enable

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json;
using AgentMonkey.Core.Operations;
using Basic;
using RT_ClientServerInterface;
using rt_basic;
using Rt_Schematic;

namespace AgentMonkey.Altium;

/// <summary>What every edit of a live schematic shares: the client document, the process bracket, robot messages and units.</summary>
internal static class SchEdit
{
    // Robot-manager messages. Altium's undo robot records a primitive added to or
    // removed from its container on PrimitiveRegistration, and a changed one
    // between BeginModify and EndModify. It closes one undo step per process.
    internal const ushort PrimitiveRegistration = 1;
    internal const ushort BeginModify = 2;
    internal const ushort EndModify = 3;

    private const int MaximumProblems = 50;

    /// <summary>The client document of a project schematic, opened for editing if it is not open.</summary>
    internal static IServerDocument OpenClientDocument(IClient client, string path) =>
        client.GetDocumentByPath(path) ?? client.OpenDocument("SCH", path) ??
            throw new OperationException(500, "document_not_open", "Altium did not open " + path + " for editing.");

    /// <summary>
    /// Runs <paramref name="work"/> as one SCH process, which Altium's Undo reverts
    /// as one step. Null context and parameters, as for an edit of a sheet that is
    /// not shown.
    /// </summary>
    internal static void InProcess(IClient client, Action work)
    {
        IProcessControl process = client.GetServerModuleByName("SCH").GetProcessControl();
        process.PreProcess(null, null);
        try
        {
            work();
        }
        finally
        {
            process.PostProcess(null, null);
        }
    }

    /// <summary>Registers an object added to or removed from its container, so Undo sees it.</summary>
    internal static void Register(ISch_BasicContainer container, ISch_BasicContainer item) =>
        LiveDesign.SchServer.GetState_RobotManager().SendMessage(container, null, PrimitiveRegistration, item);

    /// <summary>Runs every revert, newest first; returns how many failed.</summary>
    internal static int Revert(Stack<Action> reverts, string tool)
    {
        int failed = 0;
        while (reverts.Count > 0)
        {
            try
            {
                reverts.Pop()();
            }
            catch (Exception exception)
            {
                failed++;
                ModuleLog.Info(tool + " could not revert a change: " + exception.Message);
            }
        }

        return failed;
    }

    /// <summary>
    /// The failure, saying whether the changes already made were reverted. Reverting
    /// inside the same process keeps the call one undo step that changes nothing.
    /// </summary>
    internal static OperationException Reverted(OperationException failure, int unreverted) =>
        new OperationException(failure.Status, failure.Code, failure.Message + (unreverted == 0
            ? " The changes already made were reverted, so nothing changed."
            : " " + unreverted + " changes could not be reverted; Undo in Altium reverts the whole call."));

    internal static OperationException Refused(List<string> problems) =>
        new OperationException(409, "changes_refused", "Nothing was changed.\n" + Describe(problems));

    internal static string Describe(List<string> problems) =>
        string.Join("\n", problems.Take(MaximumProblems)) +
        (problems.Count > MaximumProblems ? "\n" + (problems.Count - MaximumProblems) + " more problems." : string.Empty);

    internal static string Quote(string? value) => JsonSerializer.Serialize(value ?? string.Empty);
}
