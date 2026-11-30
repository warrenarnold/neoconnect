// Panel programming REST API (Warren's NeoHub build).
// GET  /api/config/{sessionId}[?refresh=true]           -> zones (definition, attributes, partitions, label) + partition enables
// POST /api/config/{sessionId}/zone/{zone}               body: { "definition": "Delay2"|2, "partitions": [1,2], "force_armable": bool, "bypassable": bool, "installer_code": "optional" }
// POST /api/config/{sessionId}/partition/{partition}     body: { "enabled": true, "installer_code": "optional" }
// The installer code defaults to the one stored in NeoHub's connection settings.
using System.Text.Json;
using System.Text.Json.Nodes;
using DSC.TLink.ITv2.MediatR;
using DSC.TLink.ITv2.Messages;
using MediatR;
using NeoHub.Services;
using NeoHub.Services.PanelConfiguration;
using NeoHub.Services.PanelConfiguration.Sections;

namespace NeoHub.Api;

public static class ConfigApi
{
    public static void MapConfigApi(this WebApplication app)
    {
        app.MapGet("/api/config/{sessionId}", async (string sessionId, bool? refresh, IPanelStateService state,
            IPanelConfigurationService cfg, IPanelAccessCodeService codes) =>
        {
            var session = state.GetSession(sessionId);
            if (session is null) return Results.NotFound(new { error = "unknown session" });
            if (refresh != true && session.Configuration?.LastReadAt is null)
                return Results.Conflict(new { error = "panel config not read yet - retry later or GET ?refresh=true" });
            if (refresh == true)
            {
                var code = codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
                if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code stored in NeoHub" });
                var r = await cfg.ReadAllAsync(sessionId, code, CancellationToken.None);
                if (!r.Success) return Results.Problem(r.ErrorMessage);
                session = state.GetSession(sessionId);
            }
            return Results.Json(Describe(session!.Configuration!));
        });

        app.MapPost("/api/config/{sessionId}/zone/{zone:int}", async (string sessionId, int zone, JsonObject body,
            IPanelStateService state, IPanelConfigurationService cfg, IPanelAccessCodeService codes) =>
        {
            var session = state.GetSession(sessionId);
            var config = session?.Configuration;
            if (config?.LastReadAt is null) return Results.BadRequest(new { error = "read config first (GET ?refresh=true)" });
            if (zone < 1 || zone > config.Capabilities.MaxZones) return Results.BadRequest(new { error = "bad zone" });
            var code = body["installer_code"]?.GetValue<string>() ?? codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
            if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code" });

            ZoneDefinition? newDef = null;
            if (body["definition"] is JsonNode d)
            {
                if (d.GetValueKind() == JsonValueKind.Number) newDef = (ZoneDefinition)d.GetValue<int>();
                else if (Enum.TryParse<ZoneDefinition>(d.GetValue<string>(), true, out var parsed)) newDef = parsed;
                else return Results.BadRequest(new { error = $"unknown definition {d}", valid = Enum.GetNames<ZoneDefinition>() });
            }
            int[]? parts = body["partitions"]?.AsArray().Select(x => x!.GetValue<int>()).ToArray();
            var attrs = config.ZoneAttributes[zone];
            var func = attrs.Functional;
            if (body["force_armable"] is JsonNode fa) func = fa.GetValue<bool>() ? func | ZoneFunctionalAttributes.IsForceArmable : func & ~ZoneFunctionalAttributes.IsForceArmable;
            if (body["bypassable"] is JsonNode bp) func = bp.GetValue<bool>() ? func | ZoneFunctionalAttributes.IsBypassable : func & ~ZoneFunctionalAttributes.IsBypassable;

            var result = await cfg.ExecuteInConfigModeAsync(sessionId, code, readWrite: true, async () =>
            {
                var errors = new List<string>();
                var send = cfg.CreateWriteDelegate(sessionId);
                if (newDef is not null && newDef != config.ZoneDefinitions[zone])
                {
                    var r = await config.ZoneDefinitions.WriteAsync(send, zone, newDef.Value, CancellationToken.None);
                    if (!r.Success) errors.Add($"definition: {r.ErrorMessage}");
                }
                if (func != attrs.Functional)
                {
                    var r = await config.ZoneAttributes.WriteAsync(send, zone, attrs with { Functional = func }, CancellationToken.None);
                    if (!r.Success) errors.Add($"attributes: {r.ErrorMessage}");
                }
                if (parts is not null)
                {
                    var a = config.ZoneAssignments.Values;
                    int maxZones = config.Capabilities.MaxZones;
                    for (int p = 0; p < config.Capabilities.MaxPartitions; p++)
                    {
                        bool want = parts.Contains(p + 1);
                        bool have = p < a.GetLength(0) && zone - 1 < a.GetLength(1) && a[p, zone - 1];
                        if (want == have) continue;
                        var zones = new bool[maxZones];
                        for (int z = 0; z < maxZones; z++)
                            zones[z] = p < a.GetLength(0) && z < a.GetLength(1) && a[p, z];
                        zones[zone - 1] = want;
                        var r = await config.ZoneAssignments.WriteAsync(send, p + 1, zones, CancellationToken.None);
                        if (!r.Success) errors.Add($"partition {p + 1}: {r.ErrorMessage}");
                    }
                }
                return errors.Count > 0 ? new SectionResult(false, string.Join("; ", errors)) : new SectionResult(true);
            }, CancellationToken.None);

            return result.Success ? Results.Json(new { ok = true, zone = Zone(config, zone) }) : Results.Problem(result.ErrorMessage);
        });

        app.MapPost("/api/config/{sessionId}/partition/{partition:int}", async (string sessionId, int partition, JsonObject body,
            IPanelStateService state, IPanelConfigurationService cfg, IPanelAccessCodeService codes) =>
        {
            var config = state.GetSession(sessionId)?.Configuration;
            if (config?.LastReadAt is null) return Results.BadRequest(new { error = "read config first (GET ?refresh=true)" });
            if (partition < 1 || partition > config.Capabilities.MaxPartitions) return Results.BadRequest(new { error = "bad partition" });
            var code = body["installer_code"]?.GetValue<string>() ?? codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
            if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code" });
            var enable = body["enabled"]?.GetValue<bool>() ?? true;
            var result = await cfg.ExecuteInConfigModeAsync(sessionId, code, readWrite: true, async () =>
                await config.PartitionEnables.WriteAsync(cfg.CreateWriteDelegate(sessionId), partition,
                    enable ? PartitionEnable.Enabled : PartitionEnable.Disabled, CancellationToken.None), CancellationToken.None);
            return result.Success ? Results.Json(new { ok = true }) : Results.Problem(result.ErrorMessage);
        });
        // Live per-zone status flags straight from the panel (open, tamper, fault, low battery, missed supervision...).
        app.MapGet("/api/config/{sessionId}/zone-status", async (string sessionId, int? count, IMediator mediator) =>
        {
            var resp = await mediator.Send(new SessionCommand
            {
                SessionID = sessionId,
                MessageData = new CommandRequestMessage { Request = new ModuleZoneStatus { ZoneStart = 1, ZoneCount = count ?? 24 } }
            }, CancellationToken.None);
            if (!resp.Success || resp.MessageData is not ModuleZoneStatus st) return Results.Problem(resp.ErrorMessage ?? "no zone status");
            return Results.Json(st.ZoneStatusBytes.Select((b, i) => new
            {
                zone = st.ZoneStart + i,
                raw = ((byte)b).ToString("X2"),
                open = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Open),
                tamper = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Tamper),
                fault = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Fault),
                low_battery = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.LowBattery),
                supervision_missed = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Delinquency),
                alarm = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Alarm),
                alarm_memory = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.AlarmMemory),
                bypassed = b.HasFlag(ModuleZoneStatus.ZoneStatusEnum.Bypass),
            }));
        });

        // Everything the panel said / we sent (PINs masked). ?since=<seq> for new entries only; polls=true to include keep-alives.
        app.MapGet("/api/config/{sessionId}/traffic", (string sessionId, long? since, bool? polls) =>
            Results.Json(PanelTrafficLog.Since(since ?? 0)
                .Where(e => e.Session == sessionId && (polls == true || (e.Type != "ConnectionPoll" && e.Type != "SimpleAck")))
                .Select(e => new { seq = e.Seq, at = e.At, dir = e.Direction, type = e.Type, detail = e.Detail })));

        // Send any ITv2 message by type name. body: { "type": "ModuleZoneStatus", "data": {...}, "request": true, "config_mode": "none|read|write" }
        app.MapPost("/api/config/{sessionId}/send", async (string sessionId, JsonObject body,
            IPanelConfigurationService cfg, IPanelAccessCodeService codes, IMediator mediator) =>
        {
            var typeName = body["type"]?.GetValue<string>();
            var t = typeof(SectionRead).Assembly.GetTypes()
                .FirstOrDefault(x => x.Name == typeName && typeof(IMessageData).IsAssignableFrom(x) && !x.IsAbstract);
            if (t is null) return Results.BadRequest(new { error = $"unknown message type {typeName}" });
            var opts = new JsonSerializerOptions { PropertyNameCaseInsensitive = true };
            var msg = (IMessageData)(JsonSerializer.Deserialize((body["data"] ?? new JsonObject()).ToJsonString(), t, opts) ?? Activator.CreateInstance(t)!);
            if (body["request"]?.GetValue<bool>() == true) msg = new CommandRequestMessage { Request = msg };
            var mode = body["config_mode"]?.GetValue<string>() ?? "none";
            object? output = null;
            async Task<SectionResult> Run()
            {
                var r = await mediator.Send(new SessionCommand { SessionID = sessionId, MessageData = msg }, CancellationToken.None);
                output = new { success = r.Success, error = r.ErrorMessage, reply_type = r.MessageData?.GetType().Name,
                               reply = r.MessageData is null ? null : PanelTrafficLog.Describe(r.MessageData) };
                return new SectionResult(true);
            }
            if (mode == "none") await Run();
            else
            {
                var code = codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
                if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code" });
                var res = await cfg.ExecuteInConfigModeAsync(sessionId, code, mode == "write", Run, CancellationToken.None);
                if (!res.Success) return Results.Problem(res.ErrorMessage);
            }
            return Results.Json(output);
        });

        // Send any ITv2 command word with a hex payload. kind: request (wrapped in 0x0800 command request, reply is the data),
        // command (takes a command sequence, reply is CommandResponse), notify (fire and forget). Async replies also land in /traffic.
        app.MapPost("/api/config/{sessionId}/cmd", async (string sessionId, JsonObject body,
            IPanelConfigurationService cfg, IPanelAccessCodeService codes, IMediator mediator) =>
        {
            var command = (ushort)body["command"]!.GetValue<int>();
            var data = Convert.FromHexString(body["data"]?.GetValue<string>() ?? "");
            var kind = body["kind"]?.GetValue<string>() ?? "request";
            IMessageData msg = kind switch
            {
                "command" => new RawCommandMessage { CommandCode = command, Data = data },
                "notify" => new RawMessage { CommandCode = command, Data = data },
                _ => new CommandRequestMessage { Request = new RawMessage { CommandCode = command, Data = data } },
            };
            var mode = body["config_mode"]?.GetValue<string>() ?? "none";
            var timeout = TimeSpan.FromSeconds(body["timeout"]?.GetValue<int>() ?? 15);
            object? output = null;
            async Task<SectionResult> Run()
            {
                using var cts = new CancellationTokenSource(timeout);
                try
                {
                    var r = await mediator.Send(new SessionCommand { SessionID = sessionId, MessageData = msg }, cts.Token);
                    output = new { success = r.Success, error = r.ErrorMessage, reply_type = r.MessageData?.GetType().Name,
                                   reply = r.MessageData is null ? null : PanelTrafficLog.Describe(r.MessageData) };
                }
                catch (OperationCanceledException)
                {
                    output = new { success = false, error = $"no reply within {timeout.TotalSeconds}s (check /traffic)" };
                }
                return new SectionResult(true);
            }
            if (mode == "none") await Run();
            else
            {
                var code = codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
                if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code" });
                var res = await cfg.ExecuteInConfigModeAsync(sessionId, code, mode == "write", Run, CancellationToken.None);
                if (!res.Success) return Results.Problem(res.ErrorMessage);
            }
            return Results.Json(output);
        });

        app.MapPost("/api/config/{sessionId}/raw", async (string sessionId, JsonObject body,
            IPanelConfigurationService cfg, IPanelAccessCodeService codes, IMediator mediator) =>
        {
            var code = body["installer_code"]?.GetValue<string>() ?? codes.GetConnectionCode(sessionId, PanelAccessCodeKind.Installer);
            if (string.IsNullOrEmpty(code)) return Results.BadRequest(new { error = "no installer code" });
            var addr = body["address"]!.AsArray().Select(x => (ushort)x!.GetValue<int>()).ToArray();
            byte count = (byte)(body["count"]?.GetValue<int>() ?? 0);
            byte index = (byte)(body["index"]?.GetValue<int>() ?? 0);
            string? writeHex = body["write"]?.GetValue<string>();
            int? module = body["module"]?.GetValue<int>();
            object? output = null;
            var result = await cfg.ExecuteInConfigModeAsync(sessionId, code, readWrite: writeHex is not null, async () =>
            {
                IMessageData msg = writeHex is null
                    ? new SectionRead { SectionAddress = addr, Count = count, Index = index, Module = module }
                    : new SectionWrite { SectionAddress = addr, Count = count, Index = index, Module = module, SectionData = Convert.FromHexString(writeHex) };
                var resp = await mediator.Send(new SessionCommand { SessionID = sessionId, MessageData = msg }, CancellationToken.None);
                if (!resp.Success) return new SectionResult(false, resp.ErrorMessage);
                if (resp.MessageData is SectionReadResponse r)
                    output = new { address = r.SectionAddress, index = r.Index, count = r.Count, data = Convert.ToHexString(r.SectionData ?? []) };
                else output = new { ok = true, reply_type = resp.MessageData?.GetType().Name, reply = PanelTrafficLog.Describe(resp.MessageData) };
                return new SectionResult(true);
            }, CancellationToken.None);
            return result.Success ? Results.Json(output) : Results.Problem(result.ErrorMessage);
        });
    }

    private static object Zone(PanelConfigurationState c, int z)
    {
        var a = c.ZoneAssignments.Values;
        var parts = Enumerable.Range(0, c.Capabilities.MaxPartitions)
            .Where(p => p < a.GetLength(0) && z - 1 < a.GetLength(1) && a[p, z - 1]).Select(p => p + 1).ToArray();
        var attr = c.ZoneAttributes[z];
        return new
        {
            zone = z,
            label = c.ZoneLabels[z],
            definition = c.ZoneDefinitions[z].ToString(),
            definition_code = (int)c.ZoneDefinitions[z],
            partitions = parts,
            attributes_raw = $"{(byte)attr.Functional:X2}{(byte)attr.Physical:X2}",
            force_armable = attr.Functional.HasFlag(ZoneFunctionalAttributes.IsForceArmable),
            bypassable = attr.Functional.HasFlag(ZoneFunctionalAttributes.IsBypassable),
            chime = attr.Functional.HasFlag(ZoneFunctionalAttributes.IsDoorChime),
        };
    }

    private static object Describe(PanelConfigurationState c) => new
    {
        last_read = c.LastReadAt,
        max_zones = c.Capabilities.MaxZones,
        partitions = Enumerable.Range(1, c.Capabilities.MaxPartitions)
            .Select(p => new { partition = p, enabled = c.PartitionEnables[p] == PartitionEnable.Enabled, label = c.PartitionLabels[p] }),
        zones = Enumerable.Range(1, c.Capabilities.MaxZones).Select(z => Zone(c, z))
    };
}
