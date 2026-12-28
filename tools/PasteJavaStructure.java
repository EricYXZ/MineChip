// Isolated Fabric test fixture. Its only design input is one vanilla .nbt file.
// Compile via paste_java_structure.py. Never install this jar into a user profile.
package minechip.trial;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.PrintWriter;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.BitSet;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.NbtAccounter;
import net.minecraft.nbt.NbtIo;
import net.minecraft.nbt.NbtUtils;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.FullChunkStatus;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.RandomSource;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.CopperBulbBlock;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructurePlaceSettings;
import net.minecraft.world.level.levelgen.structure.templatesystem.StructureTemplate;
import net.minecraft.world.level.storage.LevelResource;

public final class PasteJavaStructure implements ClientModInitializer {
    // Java 26.4 StructureBlockEntity uses these flags in Strict mode.
    private static final int FLAGS = Block.UPDATE_CLIENTS | Block.UPDATE_SKIP_ALL_SIDEEFFECTS;
    private static final int QUIET = 48;
    private static final int TICKETS_PER_TICK = 6;
    private static final Path FILE = Path.of("chip.nbt");
    private final Map<Long, Integer> outputs = new HashMap<>();
    private final List<Integer> watched = new ArrayList<>();
    private List<ChunkPos> chunks = List.of();
    private BlockPos origin;
    private BlockState[] palette;
    private long[] sites;
    private int[] indices;
    private String digest;
    private ServerLevel level;
    private StructureTemplate template;
    private int tick, placed, quiet, requested, ready, pending, peak, lamps;
    private volatile boolean done;

    private static void require(boolean ok, String message) {
        if (!ok) throw new IllegalStateException(message);
    }

    private void load() throws Exception {
        var cfg = JsonParser.parseString(Files.readString(Path.of("placement.json"))).getAsJsonObject();
        require("minechip/strict-paste-1".equals(cfg.get("format").getAsString()), "bad fixture config");
        var low = cfg.getAsJsonArray("low");
        origin = new BlockPos(low.get(0).getAsInt(), low.get(1).getAsInt(), low.get(2).getAsInt());
        digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(FILE)));
        require(digest.equals(cfg.get("sha256").getAsString()), "changed input template");
        var root = NbtIo.readCompressed(FILE, NbtAccounter.create(768L << 20));
        require(root.getIntOr("DataVersion", -1) == 5136 && !root.contains("palettes")
                && root.getList("entities").orElseThrow().isEmpty(), "wrong version, entities or palettes");
        var size = root.getList("size").orElseThrow();
        int w = size.getIntOr(0, 0), h = size.getIntOr(1, 0), d = size.getIntOr(2, 0);
        require(w > 0 && h > 0 && d > 0 && (long) w * h * d <= 128L * 1024 * 1024
                && origin.getY() >= level.getMinY() && origin.getY() + h - 1 <= level.getMaxY(),
                "invalid fixture bounds");
        var entries = root.getList("palette").orElseThrow();
        palette = new BlockState[entries.size()];
        for (int i = 0; i < palette.length; ++i) {
            var state = NbtUtils.readBlockState(BuiltInRegistries.BLOCK, entries.getCompound(i).orElseThrow());
            require(!state.isAir() && (!state.hasBlockEntity() || state.is(Blocks.COMPARATOR)),
                    "unexpected air or non-circuit block entity");
            require(!state.is(Blocks.LEVER) || !state.getValue(BlockStateProperties.POWERED),
                    "the source board must be parked");
            palette[i] = state;
        }
        var cells = root.getList("blocks").orElseThrow();
        require(!cells.isEmpty() && cells.size() == cfg.get("blocks").getAsInt(), "bad cell count");
        sites = new long[cells.size()];
        indices = new int[cells.size()];
        var occupied = new LinkedHashSet<ChunkPos>();
        var seen = new BitSet(w * h * d);
        for (int i = 0; i < cells.size(); ++i) {
            var cell = cells.getCompound(i).orElseThrow();
            var pos = cell.getList("pos").orElseThrow();
            int x = pos.getIntOr(0, -1), y = pos.getIntOr(1, -1), z = pos.getIntOr(2, -1);
            require(pos.size() == 3 && x >= 0 && x < w && y >= 0 && y < h && z >= 0 && z < d,
                    "invalid relative position");
            int key = (x * h + y) * d + z;
            require(!seen.get(key), "duplicate site");
            seen.set(key);
            BlockPos p = origin.offset(x, y, z);
            occupied.add(ChunkPos.containing(p));
            sites[i] = p.asLong();
            indices[i] = cell.getInt("state").orElseThrow();
            BlockState state = palette[indices[i]];
            if (state.is(Blocks.REDSTONE_LAMP)) ++lamps;
            if (state.is(Blocks.LEVER) || state.is(Blocks.REDSTONE_LAMP)
                    || state.getBlock() instanceof CopperBulbBlock) watched.add(i);
            if (state.is(Blocks.COMPARATOR)) {
                var tag = cell.getCompound("nbt").orElseThrow();
                int value = tag.getIntOr("OutputSignal", -1);
                require(tag.getStringOr("id", "").equals("minecraft:comparator")
                        && value >= 0 && value <= 15, "invalid comparator NBT");
                outputs.put(sites[i], value);
            } else require(!cell.contains("nbt"), "unexpected payload");
        }
        require(outputs.size() == cfg.get("block_entities").getAsInt(), "wrong block-entity count");
        require(lamps == cfg.get("lamp_count").getAsInt(), "wrong lamp count");
        require(occupied.size() == cfg.get("chunks").getAsInt(), "occupied chunks disagree");
        chunks = List.copyOf(occupied);
        template = StructureTemplate.load(BuiltInRegistries.BLOCK, root);
        // The large CompoundTag tree is no longer retained while chunks generate.
    }

    private boolean ready() {
        var source = level.getChunkSource();
        int stop = Math.min(requested + TICKETS_PER_TICK, chunks.size());
        while (requested < stop) {
            ChunkPos chunk = chunks.get(requested++);
            require(source.updateChunkForced(chunk, true), "unexpected pre-existing ticket");
        }
        if (requested < chunks.size()) return false;
        pending = 0;
        for (var pos : chunks) {
            var chunk = source.getChunkNow(pos.x(), pos.z());
            if (chunk == null || !chunk.getFullStatus().isOrAfter(FullChunkStatus.BLOCK_TICKING)
                    || !source.isPositionTicking(pos.pack())) return false;
            pending = Math.addExact(pending, chunk.getBlockTicks().count());
        }
        return true;
    }

    private void checkSite(int i, boolean empty) {
        var p = BlockPos.of(sites[i]);
        var state = level.getBlockState(p);
        if (empty ? !state.isAir() : state != palette[indices[i]]) {
            throw new IllegalStateException("unexpected site at " + p + ": " + state
                    + ", expected " + (empty ? "air" : palette[indices[i]]));
        }
    }

    private void audit() {
        for (int i = 0; i < sites.length; ++i) checkSite(i, false);
        for (var entry : outputs.entrySet()) {
            var pos = BlockPos.of(entry.getKey());
            if (!(level.getBlockEntity(pos) instanceof ComparatorBlockEntity block)
                    || block.getOutputSignal() != entry.getValue())
                throw new IllegalStateException("comparator differs at " + pos);
        }
    }

    private void paste() throws Exception {
        require(pending == 0, "pending updates before placement");
        for (int i = 0; i < sites.length; ++i) checkSite(i, true);
        status("RUNNING", "placing the single strict template");
        // Vanilla load orders supports before non-solid blocks, then block
        // entities. Its strict path keeps the supplied states without
        // firing placement callbacks on a partially constructed circuit.
        var settings = new StructurePlaceSettings().setIgnoreEntities(true).setKnownShape(true);
        require(template.placeInWorld(level, origin, origin, settings, RandomSource.create(0L), FLAGS),
                "StructureTemplate.placeInWorld rejected the template");
        template = null;
        placed = tick;
        audit();
        status("RUNNING", "checking the parked board");
    }

    private void status(String result, String detail) throws Exception {
        var value = new JsonObject();
        value.addProperty("format", "minechip/strict-paste-1");
        value.addProperty("status", result);
        value.addProperty("detail", detail);
        value.addProperty("template_sha256", digest);
        value.addProperty("tick", tick);
        value.addProperty("placed_tick", placed);
        value.addProperty("strict_flags", FLAGS);
        value.addProperty("chunks", chunks.size());
        value.addProperty("forced", requested);
        value.addProperty("blocks", sites == null ? 0 : sites.length);
        value.addProperty("block_entities", outputs.size());
        value.addProperty("lamp_count", lamps);
        value.addProperty("watched_controls_registers_lamps", watched.size());
        value.addProperty("quiet_ticks", quiet);
        value.addProperty("pending", pending);
        value.addProperty("peak_pending_after_paste", peak);
        Files.writeString(Path.of("paste-status.json"), value + "\n");
    }

    private void step(MinecraftServer server) throws Exception {
        require(server.isSingleplayer() && !server.isPublished()
                && server.getPlayerList().getPlayers().size() == 1, "local single-player trial only");
        if (++tick < 40) return;
        if (level == null) {
            require(Files.isSameFile(server.getWorldPath(LevelResource.ROOT), Path.of("saves/chip")),
                    "unexpected world directory");
            level = server.overworld();
            require(level.getChunkSource().getForceLoadedChunks().isEmpty(), "expected fresh world");
            load();
            status("RUNNING", "loading occupied chunks");
            return;
        }
        require(tick < 6000, "timeout loading or stabilizing the circuit");
        if (!ready()) {
            require(placed == 0, "lost a ticking chip chunk");
            ready = 0;
            return;
        }
        if (placed == 0) {
            if (++ready >= 4) paste();
            return;
        }
        for (int i : watched) checkSite(i, false);
        peak = Math.max(peak, pending);
        quiet = pending == 0 ? quiet + 1 : 0;
        if (quiet < QUIET) return;
        audit();
        require(level.getChunkSource().getForceLoadedChunks().size() == chunks.size(),
                "unexpected forced chunks");
        server.saveEverything(true, true, true);
        status("PASS", "single strict template placed, parked state and comparators preserved");
        done = true;
    }

    @Override public void onInitializeClient() {
        ServerTickEvents.END_SERVER_TICK.register(server -> {
            if (done || server.getPlayerList().getPlayers().isEmpty()) return;
            try {
                step(server);
            } catch (Exception error) {
                try (var trace = new PrintWriter(Files.newBufferedWriter(Path.of("failure.txt")))) {
                    error.printStackTrace(trace);
                    status("FAIL", error.toString());
                } catch (Exception secondary) {
                    error.printStackTrace();
                }
                done = true;
            }
        });
        ClientTickEvents.END_CLIENT_TICK.register(client -> { if (done) client.stop(); });
    }
}
