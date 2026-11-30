// Methodical read-only sweep of the panel's installer programming sections (Warren's NeoHub build).
// POST /api/config/{sid}/sweep/start   body: { "chunk_seconds": 90, "gap_seconds": 4, "levels": 3 }
// GET  /api/config/{sid}/sweep/status
// POST /api/config/{sid}/sweep/stop
// Results: $NEOHUB_PERSIST_PATH/sweep/<run>/results.jsonl (one line per read) + status.json.
// Read only. Never writes. Sensitive sections (access codes, DLS/integration keys) are stored as length only.
using System.Diagnostics;
using System.Text.Json;
using System.Text.Json.Nodes;
using DSC.TLink.ITv2.MediatR;
using DSC.TLink.ITv2.Messages;
using MediatR;
using NeoHub.Services;
using NeoHub.Services.PanelConfiguration;

namespace NeoHub.Api;

public static class SweepApi
{
    private static CancellationTokenSource? _cts;
    private static Task? _task;
    private static readonly object _lock = new();
    private static readonly JsonObject Status = new() { ["state"] = "idle" };
    private static string? _dir;

    // Top-level sections whose contents are never stored (codes / keys). Length only.
    private static readonly HashSet<int> RedactTop = [6, 403, 851];
    // Sections never touched at all (tests, deletes, resets, defaults).
    private static bool Skip(IReadOnlyList<ushort> a)
    {
        if (a.Count == 1) return a[0] >= 901 && a[0] != 900 || a[0] >= 989;
        if (a[0] == 804 && a.Count >= 2 && a[1] >= 900) return true;   // [804][9xx] delete/replace/show/reset
        if (a.Count >= 2 && a[a.Count - 1] >= 990) return true;           // any *[99x] reset/default leaf
        return false;
    }

    public static void MapSweepApi(this WebApplication app)
    {
        app.MapGet("/api/config/{sid}/sweep/status", () => { lock (_lock) return Results.Json(JsonNode.Parse(Status.ToJsonString())); });

        app.MapPost("/api/config/{sid}/sweep/stop", () => { _cts?.Cancel(); return Results.Json(new { ok = true }); });

        app.MapPost("/api/config/{sid}/sweep/start", (string sid, JsonObject? body) =>
        {
            if (_task is { IsCompleted: false }) return Results.Conflict(new { error = "sweep already running" });
            var opts = new SweepOptions(
                body?["chunk_seconds"]?.GetValue<int>() ?? 600,
                body?["gap_seconds"]?.GetValue<int>() ?? 4,
                body?["levels"]?.GetValue<int>() ?? 3,
                body?["only_top"]?.AsArray().Select(x => x!.GetValue<int>()).ToArray(),
                body?["dig"]?.GetValue<bool>() ?? false,
                body?["dig_plan"]?.AsArray().Select(x => x!.GetValue<string>()).ToArray(),
                body?["dig_only"]?.GetValue<bool>() ?? false);
            var root = Environment.GetEnvironmentVariable("NEOHUB_PERSIST_PATH") ?? "/config";
            _dir = Path.Combine(root, "sweep", DateTime.UtcNow.ToString("yyyyMMdd-HHmmss"));
            Directory.CreateDirectory(_dir);
            _cts = new CancellationTokenSource();
            var services = app.Services;
            _task = Task.Run(() => RunAsync(services, sid, opts, _cts.Token));
            return Results.Json(new { ok = true, dir = _dir });
        });
    }

    private record SweepOptions(int ChunkSeconds, int GapSeconds, int Levels, int[]? OnlyTop, bool Dig = false, string[]? DigPlan = null, bool DigOnly = false);
    private record ReadResult(ushort[] Addr, string Kind, string? Data, int Len, string? Error, string? ReplyType, long Ms);

    private static void Set(string k, JsonNode? v) { lock (_lock) { Status[k] = v; Status["updated"] = DateTime.UtcNow.ToString("o"); } }

    private static async Task RunAsync(IServiceProvider services, string sid, SweepOptions o, CancellationToken ct)
    {
        using var scope = services.CreateScope();
        var sp = scope.ServiceProvider;
        var mediator = sp.GetRequiredService<IMediator>();
        var cfg = sp.GetRequiredService<IPanelConfigurationService>();
        var codes = sp.GetRequiredService<IPanelAccessCodeService>();
        var state = sp.GetRequiredService<IPanelStateService>();
        await using var writer = new StreamWriter(Path.Combine(_dir!, "results.jsonl"), append: true) { AutoFlush = true };
        int reads = 0, hits = 0, chunks = 0, pauses = 0;
        Set("state", "running"); Set("dir", _dir); Set("started", DateTime.UtcNow.ToString("o"));
        long lastSeq = PanelTrafficLog.Since(0).Select(e => e.Seq).DefaultIfEmpty(0).Max();
        var cache = new Dictionary<string, ReadResult>();
        var sweepRoot = Path.GetDirectoryName(_dir!)!;
        foreach (var f in Directory.GetDirectories(sweepRoot).Where(d => d != _dir).Select(d => Path.Combine(d, "results.jsonl")).Where(File.Exists))
            foreach (var line in File.ReadLines(f))
            {
                try
                {
                    var j = JsonNode.Parse(line)!;
                    var kind = j["kind"]!.GetValue<string>();
                    if (kind is not ("data" or "other" or "rejected")) continue;
                    var addr = j["addr"]!.GetValue<string>().Split('.').Select(ushort.Parse).ToArray();
                    cache[K(addr)] = new ReadResult(addr, kind, j["data"]?.GetValue<string>(), j["len"]!.GetValue<int>(),
                        j["error"]?.GetValue<string>(), j["reply"]?.GetValue<string>(), 0);
                }
                catch { }
            }
        Set("resumed_from_cache", cache.Count);

        // Reads a list of addresses in long programming sessions; stops a session early on any alarm-ish panel event.
        async Task<List<ReadResult>> ReadAll(string phase, List<ushort[]> addrs)
        {
            var fromCache = addrs.Where(a => !Skip(a) && cache.ContainsKey(K(a))).Select(a => cache[K(a)]).ToList();
            var results = new List<ReadResult>(fromCache);
            var queue = new Queue<ushort[]>(addrs.Where(a => !Skip(a) && !cache.ContainsKey(K(a))));
            Set("phase_cached", fromCache.Count);
            Set("phase", phase); Set("phase_total", queue.Count);
            while (queue.Count > 0 && !ct.IsCancellationRequested)
            {
                var session = state.GetSession(sid);
                var code = codes.GetConnectionCode(sid, PanelAccessCodeKind.Installer);
                if (session is null || string.IsNullOrEmpty(code)) { Set("state", "waiting for panel session"); await Task.Delay(30000, ct); continue; }
                if (session.IsInProgrammingMode) { Set("state", "waiting: panel already in programming (someone at keypad?)"); await Task.Delay(60000, ct); continue; }
                if (Alarmy()) { pauses++; Set("pauses", pauses); Set("state", "paused (panel activity)"); await Task.Delay(TimeSpan.FromMinutes(3), ct); Alarmy(); continue; }
                Set("state", "running");
                var batch = new List<ReadResult>();
                var reused = new List<ReadResult>();
                int transient = 0;
                await session.ConfigLock.WaitAsync(ct);
                try
                {
                    chunks++;
                    var sw = Stopwatch.StartNew();
                    var res = await cfg.ExecuteInConfigModeAsync(sid, code, readWrite: false, async () =>
                    {
                        while (queue.Count > 0 && sw.Elapsed.TotalSeconds < o.ChunkSeconds && !ct.IsCancellationRequested)
                        {
                            if (batch.Count % 10 == 0 && Alarmy(peek: true)) break;
                            var key = K(queue.Peek());
                            if (cache.TryGetValue(key, out var cached)) { queue.Dequeue(); reused.Add(cached); continue; }
                            var r = await ReadOne(mediator, sid, queue.Peek());
                            bool isTransient = r.Kind is "timeout" || (r.Kind is "error" or "exception" &&
                                ((r.Error ?? "").Contains("not found", StringComparison.OrdinalIgnoreCase) || (r.Error ?? "").Contains("canceled", StringComparison.OrdinalIgnoreCase)));
                            if (isTransient) { transient++; if (transient >= 2) break; continue; }
                            if (r.Kind is "error" or "exception") r = r with { Kind = "rejected" };
                            queue.Dequeue();
                            batch.Add(r);
                        }
                        return new SectionResult(true);
                    }, CancellationToken.None);
                    if (!res.Success) { Set("last_enter_error", res.ErrorMessage); await Task.Delay(20000, CancellationToken.None); }
                }
                finally { session.ConfigLock.Release(); }
                foreach (var r in batch)
                {
                    reads++; if (r.Kind == "data") hits++;
                    await writer.WriteLineAsync(JsonSerializer.Serialize(new
                    {
                        phase, addr = string.Join(".", r.Addr.Select(a => a.ToString("000"))), level = r.Addr.Length,
                        kind = r.Kind, len = r.Len, data = r.Data, error = r.Error, reply = r.ReplyType, ms = r.Ms
                    }));
                }
                results.AddRange(batch); results.AddRange(reused);
                if (transient >= 2) { Set("state", "panel link trouble - backing off"); await Task.Delay(60000, ct); }
                Set("reads", reads); Set("data_hits", hits); Set("chunks", chunks); Set("phase_left", queue.Count);
                Set("last_addr", batch.Count > 0 ? string.Join(".", batch[^1].Addr) : null);
                await File.WriteAllTextAsync(Path.Combine(_dir!, "status.json"), Status.ToJsonString(), ct);
                await Task.Delay(TimeSpan.FromSeconds(o.GapSeconds), ct);
            }
            return results;
        }

        bool Alarmy(bool peek = false)
        {
            var news = PanelTrafficLog.Since(lastSeq).Where(e => e.Session == sid).ToList();
            if (news.Count == 0) return false;
            if (!peek) lastSeq = news.Max(e => e.Seq);
            bool hit = news.Any(e => e.Direction == "in" && IsAlarmy(e.Type));
            if (peek && !hit) lastSeq = news.Max(e => e.Seq);
            return hit;
        }

        static bool Absent(ReadResult r) => r.Kind != "data" && (r.ReplyType ?? "").Contains("NackCode\":1}");
        static bool Exists(ReadResult r) => r.Kind == "data" || (r.Kind is "other" or "rejected" && !Absent(r));
        static List<ushort[]> Kids(ushort[] p, IEnumerable<int> cs) => cs.Select(c => (ushort[])[.. p, (ushort)c]).ToList();
        int[] probe = [0, 1, 2, 3, 4, 5, 8, 16, 32, 64, 100, 101, 128, 200, 255];
        int[] sparse = [0, 5, 300, 308, 309, 377, 380, 382, 383, 384, 401, 560, 601, 700, 804, 851, 860];
        int[] known = [0, 1, 2, 5, 9, 10, 11, .. Enumerable.Range(151, 8), 200, .. Enumerable.Range(201, 8), 300, 301, 304, 307, 308, 309, 310,
                       .. Enumerable.Range(311, 8), 350, .. Enumerable.Range(351, 27), 380, 381, 382, 383, 384, 385, 401, 560, 601, 602, 603, 604,
                       700, 701, 702, 703, 704, 802, 851, .. Enumerable.Range(860, 17)];

        // Full scan of the given level-1 sections: children, then grandchildren where a child needs a sub-address.
        async Task Deep(string tag, List<(ushort top, int maxChild)> tops, List<ReadResult> prior)
        {
            var seen = prior.Select(p => K(p.Addr)).ToHashSet();
            var kids = tops.SelectMany(t => Kids([t.top], Enumerable.Range(0, t.maxChild + 1))).Where(a => !seen.Contains(K(a))).ToList();
            var l2 = (await ReadAll($"{tag}-children", kids)).Concat(prior.Where(p => tops.Any(t => t.top == p.Addr[0]))).ToList();
            if (o.Levels < 3) return;
            var nacked = l2.Where(r => r.Kind is "other").ToList();
            var p4 = await ReadAll($"{tag}-probe-grandchildren", nacked.SelectMany(r => Kids(r.Addr, [0, 1])).ToList());
            var gp = p4.Where(Exists).Select(r => r.Addr[..2]).DistinctBy(K).ToList();
            Set($"{tag}_level2_with_children", gp.Count);
            var done = p4.Select(r => K(r.Addr)).ToHashSet();
            var p5 = await ReadAll($"{tag}-grandchildren", gp.SelectMany(a => Kids(a, Enumerable.Range(0, 64))).Where(a => !done.Contains(K(a))).ToList());
            // Extend to 255 where hits reach the top of the 0-63 window.
            var ext = p5.Where(r => r.Kind == "data" && r.Addr[2] >= 48).Select(r => r.Addr[..2]).DistinctBy(K).ToList();
            if (ext.Count > 0) await ReadAll($"{tag}-grandchildren-ext", ext.SelectMany(a => Kids(a, Enumerable.Range(64, 192))).ToList());
        }

        try
        {
            if (o.Dig || o.DigPlan is not null) await DigAsync(mediator, state, sid, ct, o.DigPlan);
            if (o.DigOnly) { Set("state", "done"); return; }

            // Phase A: wireless [804] first - that's what we're chasing.
            if (o.OnlyTop is null || o.OnlyTop.Contains(804))
                await Deep("A-804", [(804, 899)], []);

            // Phase 1: every top-level section.
            var top = (o.OnlyTop ?? Enumerable.Range(0, 1000).ToArray()).Where(t => t != 804).ToArray();
            var p1 = await ReadAll("1-top", top.Select(s => new[] { (ushort)s }).ToList());

            // Phase 2: sample children of top sections that didn't return data (known sections skip straight to a full scan).
            var unknownNack = p1.Where(r => r.Kind != "data" && !known.Contains(r.Addr[0])).ToList();
            var p2 = await ReadAll("2-probe-children", unknownNack.SelectMany(r => Kids(r.Addr, probe)).ToList());
            var found = p2.Where(Exists).GroupBy(r => r.Addr[0]).ToDictionary(g => g.Key, g => (int)g.Max(x => x.Addr[1]));
            foreach (var k in known.Where(k => top.Contains(k) && p1.Any(r => r.Addr[0] == k && r.Kind != "data"))) found.TryAdd((ushort)k, 0);
            Set("top_with_children", new JsonArray(found.Keys.OrderBy(k => k).Select(k => (JsonNode)(int)k).ToArray()));

            // Phase 3+: full scan of those.
            var tops = found.Select(kv => (kv.Key, (kv.Value > 255 || sparse.Contains(kv.Key)) ? 999 : 255)).OrderBy(t => t.Key).ToList();
            await Deep("B", tops, p2);
            Set("state", ct.IsCancellationRequested ? "stopped" : "done");
        }
        catch (OperationCanceledException) { Set("state", "stopped"); }
        catch (Exception ex) { Set("state", "error"); Set("error", ex.ToString()); }
        finally
        {
            Set("finished", DateTime.UtcNow.ToString("o"));
            try { File.WriteAllText(Path.Combine(_dir!, "status.json"), Status.ToJsonString()); } catch { }
        }
    }


    // Read-only "dig": status/diagnostic/log requests with payload variants, looking for battery, signal and last-seen data.
    // Only request-type and read-type codes are used: no control (0x09xx), writes (0x074x), keypad (0x0Fxx), upgrade or code reads.
    private static readonly int[] DigRequestCodes = [0x0810, 0x0811, 0x0812, 0x0813, 0x0815, 0x0816, 0x0817, 0x0819, 0x0820, 0x0822, 0x0823,
                                                     0x0840, 0x0841, 0x0842, 0x0243, 0x0234, 0x023F, 0x0100, 0x0101, 0x0102, 0x0106, 0x0613, 0x0614, 0x0615, 0x060D];
    private static readonly int[] DigCommandCodes = [0x0100, 0x0101, 0x0102, 0x0106, 0x0613, 0x0614, 0x060D, 0x0731, 0x0735, 0x0761, 0x0842];
    private static readonly string[] DigPayloads = ["", "00", "01", "0100", "0101", "0102", "0109", "010F", "0118",
        "010101", "010109", "01010109", "0101010F", "01020109", "01030109", "01040109", "01050109", "01060109", "01080109",
        "0101010101", "01010118", "020001", "0200010101", "01000101", "0109010101"];

    private static async Task DigAsync(IMediator mediator, IPanelStateService state, string sid, CancellationToken ct, string[]? custom = null)
    {
        var path = Path.Combine(_dir!, "dig.jsonl");
        await using var w = new StreamWriter(path, append: true) { AutoFlush = true };
        var plan = new List<(string kind, int code, string data)>();
        foreach (var c in DigRequestCodes) foreach (var p in DigPayloads) plan.Add(("request", c, p));
        foreach (var c in DigCommandCodes) foreach (var p in DigPayloads) plan.Add(("command", c, p));
        for (int tt = 0; tt <= 0x40; tt++) { plan.Add(("request", 0x0817, $"01{tt:X2}")); plan.Add(("request", 0x0817, $"0101{tt:X2}")); plan.Add(("request", 0x0817, $"01{tt:X2}0109")); }
        if (custom is not null)
            plan = custom.Select(x => x.Split(':')).Where(a => a.Length == 3 && a[0] is "request" or "command")
                .Select(a => (a[0], Convert.ToInt32(a[1], 16), a[2])).ToList();
        Set("phase", "D-dig"); Set("dig_total", plan.Count);
        int n = 0;
        foreach (var (kind, code, hex) in plan)
        {
            if (ct.IsCancellationRequested) return;
            var session = state.GetSession(sid);
            if (session is null) { await Task.Delay(30000, ct); continue; }
            await session.ConfigLock.WaitAsync(ct);
            try
            {
                long before = PanelTrafficLog.Since(0).Select(e => e.Seq).DefaultIfEmpty(0).Max();
                var data = Convert.FromHexString(hex);
                IMessageData msg = kind == "command"
                    ? new RawCommandMessage { CommandCode = (ushort)code, Data = data }
                    : new CommandRequestMessage { Request = new RawMessage { CommandCode = (ushort)code, Data = data } };
                object? reply;
                var sw = Stopwatch.StartNew();
                using (var cts = new CancellationTokenSource(TimeSpan.FromSeconds(5)))
                {
                    try
                    {
                        var r = await mediator.Send(new SessionCommand { SessionID = sid, MessageData = msg }, cts.Token);
                        reply = new { ok = r.Success, error = r.ErrorMessage, type = r.MessageData?.GetType().Name,
                                      detail = r.MessageData is null ? null : PanelTrafficLog.Describe(r.MessageData) };
                    }
                    catch (OperationCanceledException) { reply = new { ok = false, error = "timeout" }; }
                    catch (Exception ex) { reply = new { ok = false, error = ex.Message }; }
                }
                await Task.Delay(1500, CancellationToken.None); // catch async replies
                var async_ = PanelTrafficLog.Since(before).Where(e => e.Session == sid && e.Direction == "in"
                        && e.Type is not ("ConnectionPoll" or "NotificationDateTimeBroadcast" or "NotificationLifestyleZoneStatus" or "NotificationChimeBroadcast"))
                    .Select(e => new { e.Type, e.Detail }).ToList();
                await w.WriteLineAsync(JsonSerializer.Serialize(new { kind, code = $"0x{code:X4}", data = hex, reply, async_in = async_, ms = sw.ElapsedMilliseconds }));
            }
            finally { session.ConfigLock.Release(); }
            Set("dig_done", ++n);
            if (n % 20 == 0) await File.WriteAllTextAsync(Path.Combine(_dir!, "status.json"), Status.ToJsonString(), ct);
        }
    }

    private static string K(ushort[] a) => string.Join(".", a);

    private static string Sig(ReadResult r) => r.Kind == "data" ? "data"
        : System.Text.RegularExpressions.Regex.Replace($"{r.Kind}|{r.ReplyType}|{r.Error}", @"""?CommandSequence""?\s*[:=]\s*\d+", "");

    private static bool IsAlarmy(string type) =>
        type.Contains("Alarm") || type.Contains("EntryDelay") || type.Contains("ArmDisarm") || type.Contains("Fire")
        || type.Contains("Panic") || type.Contains("Duress") || type.Contains("ExitDelay");

    private static async Task<ReadResult> ReadOne(IMediator mediator, string sid, ushort[] addr)
    {
        var sw = Stopwatch.StartNew();
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(6));
        try
        {
            var resp = await mediator.Send(new SessionCommand
            {
                SessionID = sid,
                MessageData = new SectionRead { SectionAddress = addr, Count = 1, Index = 0 }
            }, cts.Token);
            if (resp.Success && resp.MessageData is SectionReadResponse r)
            {
                var data = r.SectionData ?? [];
                bool redact = RedactTop.Contains(addr[0]);
                return new(addr, "data", redact ? null : Convert.ToHexString(data), data.Length, redact ? "redacted" : null, null, sw.ElapsedMilliseconds);
            }
            return new(addr, resp.Success ? "other" : "error", null, 0, resp.ErrorMessage,
                resp.MessageData is null ? null : $"{resp.MessageData.GetType().Name} {PanelTrafficLog.Describe(resp.MessageData)}",
                sw.ElapsedMilliseconds);
        }
        catch (OperationCanceledException) { return new(addr, "timeout", null, 0, "no reply in 6s", null, sw.ElapsedMilliseconds); }
        catch (Exception ex) { return new(addr, "exception", null, 0, ex.Message, null, sw.ElapsedMilliseconds); }
    }
}
