using DSC.TLink.ITv2.Messages;

namespace NeoHub.Services.PanelConfiguration.Sections;

/// <summary>
/// Partition enable mask from installer programming section [200][001].
/// One byte, one bit per partition (bit 0 = partition 1). Values are exposed per partition.
/// (Warren's build: upstream treated this as one byte per partition at [200][p], which the
/// HS2128 rejects on write and misreads as "disabled" for every partition but the first.)
/// </summary>
public class PartitionEnableSection(PanelCapabilities capabilities)
    : SectionGroup<PartitionEnable>(capabilities)
{
    public override string DisplayName => "Partition Enable";
    public override int MaxItems => Capabilities.MaxPartitions;

    protected override ushort[] GetItemAddress(int item) => [200, 1];

    private PartitionEnable[] FromMask(byte mask)
        => Enumerable.Range(0, MaxItems)
            .Select(i => i < 8 && (mask & (1 << i)) != 0 ? PartitionEnable.Enabled : PartitionEnable.Disabled)
            .ToArray();

    private byte ToMask()
    {
        byte mask = 0;
        for (int i = 0; i < Math.Min(8, Values.Count); i++)
            if (Values[i] == PartitionEnable.Enabled) mask |= (byte)(1 << i);
        return mask;
    }

    public override async Task ReadAllAsync(SendSectionRead send, CancellationToken ct)
    {
        var response = await send(new SectionRead { SectionAddress = [200, 1], Count = 1 }, ct);
        var mask = response?.SectionData is { Length: > 0 } d ? d[0] : (byte)0x01;
        Import(FromMask(mask).Select(v => (byte)v).ToArray());
    }

    public override async Task ReadAsync(SendSectionRead send, int item, CancellationToken ct)
        => await ReadAllAsync(send, ct);

    public override async Task<SectionResult> WriteAsync(
        SendSectionWrite send, int item, PartitionEnable value, CancellationToken ct)
    {
        if (item < 1 || item > 8) return new SectionResult(false, "Partition out of range");
        if (Values.Count < MaxItems) Import(new byte[MaxItems]);
        byte mask = ToMask();
        mask = value == PartitionEnable.Enabled ? (byte)(mask | (1 << (item - 1))) : (byte)(mask & ~(1 << (item - 1)));
        if ((mask & 0x01) == 0) return new SectionResult(false, "Refusing to disable partition 1");
        var result = await send(new SectionWrite { SectionAddress = [200, 1], SectionData = [mask] }, ct);
        if (result.Success) Import(FromMask(mask).Select(v => (byte)v).ToArray());
        return result;
    }

    // File export/import keep the upstream per-partition byte layout.
    protected override PartitionEnable[] DeserializeAll(byte[] data, int count)
    {
        var result = new PartitionEnable[count];
        for (int i = 0; i < Math.Min(data.Length, count); i++)
            result[i] = data[i] == 1 ? PartitionEnable.Enabled : PartitionEnable.Disabled;
        return result;
    }

    protected override byte[] SerializeAll(PartitionEnable[] values)
        => values.Select(v => (byte)v).ToArray();

    public override string FormatItemValue(int item) => this[item].ToString();
}

public enum PartitionEnable : byte
{
    Disabled = 0,
    Enabled = 1,
}
