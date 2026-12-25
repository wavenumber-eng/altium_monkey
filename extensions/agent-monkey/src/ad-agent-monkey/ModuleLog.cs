using System;
using System.Globalization;
using System.IO;
using System.Text;

namespace AgentMonkey.Altium;

/// <summary>Append-only log at %LOCALAPPDATA%\AgentMonkey\agent-monkey.log. Never throws.</summary>
internal static class ModuleLog
{
    private const long MaxLogBytes = 5 * 1024 * 1024;
    private static readonly object Gate = new object();

    public static string Path { get; } = System.IO.Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AgentMonkey", "agent-monkey.log");

    public static void Info(string message)
    {
        try
        {
            string line = DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture) +
                " [" + Environment.ProcessId.ToString(CultureInfo.InvariantCulture) + "] " + message + Environment.NewLine;
            lock (Gate)
            {
                Directory.CreateDirectory(System.IO.Path.GetDirectoryName(Path)!);
                RotateIfNeeded();
                File.AppendAllText(Path, line, new UTF8Encoding(false));
            }
        }
        catch
        {
            // Logging must never break Altium.
        }
    }

    private static void RotateIfNeeded()
    {
        try
        {
            if (File.Exists(Path) && new FileInfo(Path).Length >= MaxLogBytes)
            {
                File.Move(Path, Path + ".1", overwrite: true);
            }
        }
        catch
        {
        }
    }
}
