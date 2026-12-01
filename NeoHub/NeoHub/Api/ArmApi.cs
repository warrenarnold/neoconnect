// Arm by mode over REST (NeoConnect). Uses the given user code, else the add-on's saved default (may be empty = quick arm). The code is never logged.
// POST /api/arm/{sessionId}   body: { "partition": 1, "mode": "InstantStayArm" | 17, "code": "optional user code" }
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
            var code = body["code"]?.ToString();
            if (string.IsNullOrWhiteSpace(code)) code = null;
            else if (!code.All(char.IsDigit) || code.Length > 8) return Results.BadRequest(new { error = "code must be digits" });
            var r = await commands.ArmAsync(sessionId, partition, mode, code);
            return r.Success ? Results.Json(new { ok = true, partition, mode = mode.ToString() })
                             : Results.Problem(r.ErrorMessage ?? "arm failed");
        });
    }
}