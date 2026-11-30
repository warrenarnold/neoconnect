using System.Collections.Concurrent;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace DSC.TLink.ITv2.MediatR;

/// <summary>
/// Warren's build: rolling log of ITv2 traffic (in = panel notifications, out = our commands,
/// reply = panel's answer) so the HTTP API can show exactly what the panel says.
/// Any property whose name contains "Code" with a string value (user PINs, installer code) is masked.
/// </summary>
public static class PanelTrafficLog
{
    public record Entry(long Seq, DateTime At, string Session, string Direction, string Type, string Detail);

    private static readonly ConcurrentQueue<Entry> Queue = new();
    private static long _seq;
    private static readonly JsonSerializerOptions Options = new() { WriteIndented = false };
    private static readonly Regex Secret = new("\"([A-Za-z]*Code[A-Za-z]*)\":\"[^\"]*\"", RegexOptions.Compiled);

    public static string Describe(object? message)
    {
        if (message is null) return "null";
        string text;
        try { text = JsonSerializer.Serialize(message, message.GetType(), Options); }
        catch { text = message.ToString() ?? ""; }
        return Secret.Replace(text, "\"$1\":\"***\"");
    }

    public static void Add(string session, string direction, object? message, string? note = null)
    {
        var entry = new Entry(Interlocked.Increment(ref _seq), DateTime.UtcNow, session, direction,
            message?.GetType().Name ?? "null", (note is null ? "" : note + " ") + Describe(message));
        Queue.Enqueue(entry);
        while (Queue.Count > 1000 && Queue.TryDequeue(out _)) { }
    }

    public static IReadOnlyList<Entry> Since(long seq) => Queue.Where(e => e.Seq > seq).ToList();
}
