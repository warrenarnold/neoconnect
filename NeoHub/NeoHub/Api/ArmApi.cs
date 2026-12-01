// Arm by mode over REST (NeoConnect). Uses the add-on's saved default access code - no PIN is passed in.
// POST /api/arm/{sessionId}   body: { "partition": 1, "mode": "InstantStayArm" | 17 }
using System.Text.Json.Nodes;
using DSC.TLink.ITv2.Enumerations;
using NeoHub.Services;

namespace NeoHub.Api;

public static class ArmApi
{
    public static void MapArmApi(this WebApplication app)
    {
        app.MapPost("/api/arm/{sessionId}", async (string sessionId, JsonObject body, IPanelCommandService commands) =>
        {
            var partition = (byte)(body["partition"]?.GetValue<int>() ?? 1);
            var raw = body["mode"];
            ArmingMode mode;
            if (raw is JsonValue v && v.TryGetValue<int>(out var n)) mode = (ArmingMode)n;
            else if (!Enum.TryParse(raw?.ToString(), true, out mode)) return Results.BadRequest(new { error = "unknown mode" });
            if (mode == ArmingMode.Disarm || !Enum.IsDefined(mode)) return Results.BadRequest(new { error = $"unsupported mode {mode}" });
            var r = await commands.ArmAsync(sessionId, partition, mode, null);
            return r.Success ? Results.Json(new { ok = true, partition, mode = mode.ToString() })
                             : Results.Problem(r.ErrorMessage ?? "arm failed");
        });
    }
}