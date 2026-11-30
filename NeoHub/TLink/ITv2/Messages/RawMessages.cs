using DSC.TLink.Serialization;

namespace DSC.TLink.ITv2.Messages;

/// <summary>Warren's build: send any ITv2 command word with an arbitrary payload (no transaction).</summary>
public record RawMessage : IMessageData
{
    [IgnoreProperty] public ushort CommandCode { get; init; }
    public byte[] Data { get; init; } = Array.Empty<byte>();
}

/// <summary>Warren's build: arbitrary command that takes a command sequence and expects a CommandResponse.</summary>
public record RawCommandMessage : CommandMessageBase
{
    [IgnoreProperty] public ushort CommandCode { get; init; }
    public byte[] Data { get; init; } = Array.Empty<byte>();
}
