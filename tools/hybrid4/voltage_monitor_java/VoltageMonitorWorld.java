package eda;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.CopperBulbBlock;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/**
 * Passive Java 26.4 adapter, deliberately outside the production lab.
 * Instantiate once per world process after the placed geometry is checked.
 * A new cold-load process must construct a new adapter and reader.
 */
public final class VoltageMonitorWorld implements VoltageMonitor.Source {
    private final ServerLevel world;
    private final Map<VoltageMonitor.Point,BlockPos> positions = new HashMap<>();
    private final Map<VoltageMonitor.Point,ComparatorBlockEntity> identity = new HashMap<>();

    public VoltageMonitorWorld(ServerLevel world) {
        this.world = Objects.requireNonNull(world);
    }

    /** Verify membership and disjoint I/O before the first sensor access. */
    public static void bind(VoltageMonitor monitor, List<BlockPos> probes,
                            List<BlockPos> inputs, List<BlockPos> outputs) {
        var registered = new java.util.HashSet<>(probes);
        if (registered.size()!=probes.size())
            throw new IllegalArgumentException("duplicate probe in observer plan");
        registered.removeAll(inputs);
        registered.removeAll(outputs);
        int found = 0;
        for (var pos : registered)
            if (monitor.covers(new VoltageMonitor.Point(pos.getX(),pos.getY(),pos.getZ()))) found++;
        if (found!=monitor.physicalCount())
            throw new IllegalArgumentException("voltage reader is not an internal, inspected Q probe");
    }

    @Override public int read(int index, VoltageMonitor.Point p, char kind) {
        BlockPos pos = positions.computeIfAbsent(p,q -> new BlockPos(q.x(),q.y(),q.z()));
        var state = world.getBlockState(pos);
        if (kind=='A') {
            if (!state.is(Blocks.COMPARATOR) ||
                    !(world.getBlockEntity(pos) instanceof ComparatorBlockEntity sensor) ||
                    sensor.isRemoved())
                throw new IllegalStateException("missing retained comparator "+index);
            ComparatorBlockEntity old = identity.putIfAbsent(p,sensor);
            if (old!=null && old!=sensor)
                throw new IllegalStateException("replaced retained comparator "+index);
            // This is the only amplitude read of this entity during a GT.
            return sensor.getOutputSignal();
        }
        if (kind=='R' && state.is(Blocks.REPEATER))
            return state.getValue(BlockStateProperties.POWERED) ? 15 : 0;
        if (kind=='B' && state.getBlock() instanceof CopperBulbBlock)
            return state.getValue(BlockStateProperties.LIT) ? 15 : 0;
        throw new IllegalStateException("wrong binary state device "+index);
    }

    /** Original Probe.read encoding, reusing every overlapping Q observation. */
    public String readProbes(VoltageMonitor monitor, long gt, List<BlockPos> probes) {
        var result = new StringBuilder(probes.size());
        for (BlockPos pos : probes) {
            var p = new VoltageMonitor.Point(pos.getX(),pos.getY(),pos.getZ());
            if (monitor.covers(p)) result.append(Integer.toHexString(monitor.level(gt,p)));
            else result.append(Probe.read(world,List.of(pos)));
        }
        return result.toString();
    }
}
