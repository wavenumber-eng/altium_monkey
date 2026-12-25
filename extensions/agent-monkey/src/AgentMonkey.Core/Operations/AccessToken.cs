using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace AgentMonkey.Core.Operations;

/// <summary>The per-user bearer token that every operation except health requires.</summary>
public static class AccessToken
{
    /// <summary>Minimum accepted token length in characters (128+ bits of hex entropy).</summary>
    public const int MinimumLength = 32;

    /// <summary>Reads the token file, or returns null when it is missing, empty, or shorter than <see cref="MinimumLength"/>.</summary>
    public static string? ReadFile(string path)
    {
        try
        {
            string token = File.ReadAllText(path, Encoding.ASCII).Trim();
            return token.Length < MinimumLength ? null : token;
        }
        catch (Exception exception) when (exception is IOException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    /// <summary>True when <paramref name="authorization"/> is exactly <c>Bearer &lt;expected&gt;</c>.</summary>
    public static bool Matches(string? authorization, string expected)
    {
        const string scheme = "Bearer ";
        if (authorization is null ||
            string.IsNullOrEmpty(expected) ||
            expected.Length < MinimumLength ||
            !authorization.StartsWith(scheme, StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        byte[] presented = Encoding.UTF8.GetBytes(authorization.Substring(scheme.Length).Trim());
        byte[] wanted = Encoding.UTF8.GetBytes(expected);
        return CryptographicOperations.FixedTimeEquals(presented, wanted);
    }
}
