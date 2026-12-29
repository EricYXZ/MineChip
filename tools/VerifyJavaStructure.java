// Run by verify_java_structure.py with the local, unmodified Java 26.4 classes.
// No client, server, world or mod initializer is started.
import it.unimi.dsi.fastutil.longs.Long2IntOpenHashMap;
import java.io.PrintStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;
import net.minecraft.SharedConstants;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.ListTag;
import net.minecraft.nbt.NbtAccounter;
import net.minecraft.nbt.NbtIo;
import net.minecraft.server.Bootstrap;
import net.minecraft.util.datafix.DataFixTypes;
import net.minecraft.util.datafix.DataFixers;
import net.minecraft.world.level.block.entity.StructureBlockEntity;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate;

public final class VerifyJavaStructure {
    private static final int VERSION = 5136;
    private static final int LIMIT = StructureBlockEntity.MAX_SIZE_PER_AXIS;

    private static void require(boolean ok, String error) {
        if (!ok) throw new IllegalArgumentException(error);
    }

    private static ListTag list(CompoundTag tag, String name) {
        return tag.getList(name).orElseThrow();
    }

    private static int[] dimensions(CompoundTag root, int expected) {
        require(root.getIntOr("DataVersion", -1) == expected, "wrong DataVersion");
        require(!root.contains("palettes"), "expected a single circuit palette");
        require(list(root, "entities").isEmpty(), "unexpected moving entities");
        ListTag size = list(root, "size");
        require(size.size() == 3, "bad size");
        int[] result = new int[3];
        long volume = 1;
        for (int i = 0; i < 3; ++i) {
            result[i] = size.getInt(i).orElseThrow();
            require(result[i] > 0, "non-positive size");
            volume = Math.multiplyExact(volume, result[i]);
        }
        return result;
    }

    // Positive palette index + 1 means an unchecked input. A negative value
    // is a verified voxel. Reassembling the split files consumes each once.
    private static final class Snapshot {
        final int[] size;
        final String idKey, propertiesKey;
        final ListTag palette;
        final Long2IntOpenHashMap cells;
        final Map<Long, CompoundTag> payloads = new HashMap<>();
        final int count;
        long properties;

        Snapshot(CompoundTag root, Snapshot whole, int[] placement, int source) {
            size = dimensions(root, source);
            idKey = source == VERSION ? "id" : "Name";
            propertiesKey = source == VERSION ? "properties" : "Properties";
            palette = list(root, "palette").copy();
            ListTag blocks = list(root, "blocks");
            count = blocks.size();
            require(count > 0, "empty circuit");
            if (whole != null) {
                for (int i = 0; i < 3; ++i) {
                    require(size[i] <= LIMIT && size[i] == placement[i + 3]
                            && placement[i] >= 0 && placement[i] <= whole.size[i] - size[i],
                            "tile extent or structure block limit");
                }
                require(placement[6] == count, "tile count differs from manifest");
            }
            cells = new Long2IntOpenHashMap(count);
            for (int i = 0; i < count; ++i) {
                CompoundTag entry = blocks.getCompound(i).orElseThrow();
                ListTag pos = list(entry, "pos");
                long key = key(pos, null);
                int state = entry.getIntOr("state", -1);
                require(state >= 0 && state < palette.size(), "bad palette index");
                require(cells.put(key, state + 1) == 0, "duplicate input voxel");
                if (entry.contains("nbt")) {
                    payloads.put(key, entry.getCompound("nbt").orElseThrow().copy());
                }
                if (whole != null) {
                    long absolute = whole.key(pos, placement);
                    int prior = -whole.cells.remove(absolute) - 1;
                    require(prior >= 0, "unexpected or overlapping tile voxel");
                    require(whole.palette.get(prior).equals(palette.get(state))
                            && Objects.equals(whole.payloads.get(absolute), payloads.get(key)),
                            "tile state or block entity differs from whole chip");
                }
            }
        }

        long key(ListTag pos, int[] offset) {
            require(pos.size() == 3, "bad position");
            long index = 0;
            for (int i = 0; i < 3; ++i) {
                int a = pos.getInt(i).orElseThrow();
                if (offset != null) a = Math.addExact(a, offset[i]);
                require(a >= 0 && a < size[i], "position outside template");
                index = index * size[i] + a;
            }
            return index;
        }

        void check(CompoundTag saved) {
            require(Arrays.equals(size, dimensions(saved, VERSION)), "size changed");
            ListTag blocks = list(saved, "blocks");
            ListTag canonical = list(saved, "palette");
            require(count == blocks.size(), "block count changed");
            // The vanilla loader reorders blocks and palette entries, and
            // expands omitted defaults. Compare by position and property.
            int[] mapped = new int[palette.size()];
            Arrays.fill(mapped, -1);
            int[] fields = new int[mapped.length];
            for (int i = 0; i < count; ++i) {
                CompoundTag entry = blocks.getCompound(i).orElseThrow();
                ListTag pos = list(entry, "pos");
                long key = key(pos, null);
                int previous = cells.get(key);
                require(previous > 0, "unexpected or repeated output position");
                cells.put(key, -previous);
                int a = previous - 1;
                int b = entry.getIntOr("state", -1);
                require(b >= 0 && b < canonical.size(), "bad output palette index");
                if (mapped[a] == -1) {
                    CompoundTag before = palette.getCompound(a).orElseThrow();
                    CompoundTag after = canonical.getCompound(b).orElseThrow();
                    if (!before.getString(idKey).orElseThrow().equals(after.getStringOr("id", ""))) {
                        throw new IllegalArgumentException("block id changed at " + pos + ": " + before + " -> " + after);
                    }
                    CompoundTag attrs = before.getCompoundOrEmpty(propertiesKey);
                    CompoundTag actual = after.getCompoundOrEmpty("properties");
                    for (String field : attrs.keySet()) {
                        if (!attrs.get(field).equals(actual.get(field))) {
                            throw new IllegalArgumentException("property changed at " + pos + ": " + before + " -> " + after);
                        }
                    }
                    mapped[a] = b;
                    fields[a] = attrs.size();
                }
                require(mapped[a] == b, "inconsistent output palette");
                properties += fields[a];
                require(Objects.equals(payloads.get(key), entry.getCompound("nbt").orElse(null)),
                        "block entity changed");
            }
        }
    }

    private record Loaded(Snapshot snapshot, StructureTemplate template) {}

    private static Loaded load(Path file, Snapshot whole, int[] placement, int source) throws Exception {
        CompoundTag root = NbtIo.readCompressed(file, NbtAccounter.create(768L << 20));
        Snapshot snapshot = new Snapshot(root, whole, placement, source);
        // Record the original palette and payloads first. The DataFixer must
        // recover them without help from MineChip's own palette converter.
        if (source != VERSION) {
            root = DataFixTypes.STRUCTURE.updateToCurrentVersion(DataFixers.getDataFixer(), root, source);
        }
        return new Loaded(snapshot, StructureTemplate.load(BuiltInRegistries.BLOCK, root));
    }

    private static Snapshot verify(Path file, Snapshot whole, int[] placement, int source) throws Exception {
        // End the source NBT tree's lifetime before constructing a second
        // tree with the game's save method. No dense volume is allocated.
        Loaded loaded = load(file, whole, placement, source);
        loaded.snapshot.check(loaded.template.save(new CompoundTag()));
        return loaded.snapshot;
    }

    public static void main(String[] args) throws Exception {
        PrintStream out = System.out;
        Path client = Path.of(StructureTemplate.class.getProtectionDomain()
                .getCodeSource().getLocation().toURI());
        require(Files.isSameFile(client, Path.of(args[0])), "unexpected StructureTemplate class origin");
        SharedConstants.tryDetectVersion();
        Bootstrap.bootStrap();
        int source = Integer.parseInt(args[2]);
        Snapshot chip = verify(Path.of(args[1]), null, null, source);
        int parts = 0;
        int splitBlocks = 0;
        int splitEntities = 0;
        if (args.length == 4) {
            for (String line : Files.readAllLines(Path.of(args[3]))) {
                int[] placement = Arrays.stream(line.split(",")).mapToInt(Integer::parseInt).toArray();
                require(placement.length == 7, "bad placement row");
                Snapshot part = verify(Path.of("part-" + parts + ".nbt"), chip, placement, source);
                splitBlocks += part.count;
                splitEntities += part.payloads.size();
                ++parts;
            }
            require(chip.cells.isEmpty(), "incomplete split coverage");
        }
        out.println("MINECHIP_STRUCTURE " + Arrays.toString(new long[]{
            VERSION, LIMIT, chip.size[0], chip.size[1], chip.size[2],
            chip.count, chip.payloads.size(), chip.palette.size(), chip.properties,
            parts, splitBlocks, splitEntities
        }));
    }
}
