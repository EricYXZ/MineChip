package minechip;

import com.google.gson.*;
import java.io.*;
import java.net.*;
import java.nio.channels.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.*;
import java.util.concurrent.*;
import net.fabricmc.api.ClientModInitializer;
import net.minecraft.client.Minecraft;
import net.minecraft.client.server.IntegratedServer;
import net.minecraft.commands.arguments.blocks.BlockStateParser;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.block.LeverBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/** One bounded JSON request per private Unix socket connection. No network listener. */
public final class Bridge implements ClientModInitializer {
    private static final Gson JSON = new Gson();
    private static final Path DIR = Path.of(System.getProperty("user.home"), ".minechip");
    private static final Set<String> COMMANDS = Set.of(
        "setblock", "fill", "tp", "teleport", "time", "weather", "gamemode", "give", "effect");

    public void onInitializeClient() {
        Thread.ofPlatform().daemon().name("MineChip bridge").start(() -> {
            try {
                listen();
            } catch (Exception e) {
                System.err.println("MineChip bridge unavailable: " + e);
            }
        });
    }

    private void listen() throws IOException {
        Files.createDirectories(DIR, PosixFilePermissions.asFileAttribute(
            PosixFilePermissions.fromString("rwx------")));
        if (Files.isSymbolicLink(DIR)) throw new IOException("Refusing redirected socket directory");
        Files.setPosixFilePermissions(DIR, PosixFilePermissions.fromString("rwx------"));
        Path path = DIR.resolve("bridge.sock");
        try (var file = FileChannel.open(DIR.resolve("bridge.lock"), StandardOpenOption.CREATE,
                                        StandardOpenOption.WRITE);
             var lock = file.tryLock();
             var listener = ServerSocketChannel.open(StandardProtocolFamily.UNIX)) {
            if (lock == null) throw new IOException("Another Minecraft bridge is running");
            if (Files.isRegularFile(path) || Files.isDirectory(path))
                throw new IOException("Unexpected file at " + path);
            Files.deleteIfExists(path);
            listener.bind(UnixDomainSocketAddress.of(path));
            while (true) {
                var peer = listener.accept();
                Thread.startVirtualThread(() -> serve(peer));
            }
        }
    }

    private void serve(SocketChannel peer) {
        try (peer) {
            var timeout = CompletableFuture.delayedExecutor(12, TimeUnit.SECONDS);
            timeout.execute(() -> { try { peer.close(); } catch (IOException ignored) {} });
            String reply;
            try {
                var bytes = Channels.newInputStream(peer).readNBytes(1048577);
                if (bytes.length > 1048576) throw new IOException("Request too large");
                var req = JsonParser.parseString(new String(bytes, StandardCharsets.UTF_8)).getAsJsonObject();
                var result = new CompletableFuture<Object>();
                // Only the render thread reads the client and only the server thread edits the level.
                var mc = Minecraft.getInstance();
                mc.execute(() -> {
                    if (result.isDone()) return;
                    var server = mc.getSingleplayerServer();
                    if (server == null) {
                        result.completeExceptionally(new IllegalStateException("Open a single-player world"));
                        return;
                    }
                    server.execute(() -> {
                        if (result.isDone()) return;
                        try {
                            result.complete(handle(server, req));
                        } catch (Exception e) {
                            result.completeExceptionally(e);
                        }
                    });
                });
                reply = JSON.toJson(result.orTimeout(8, TimeUnit.SECONDS).get());
            } catch (Exception e) {
                reply = JSON.toJson(Map.of("error", Objects.toString(e.getCause(), e.toString())));
            }
            Channels.newOutputStream(peer).write(reply.getBytes(StandardCharsets.UTF_8));
        } catch (IOException ignored) {
            // Disconnected or timed out. Do not replay a possibly completed write.
        }
    }

    private static BlockPos position(ServerLevel world, JsonObject req) {
        var pos = new BlockPos(req.get("x").getAsBigDecimal().intValueExact(),
                               req.get("y").getAsBigDecimal().intValueExact(),
                               req.get("z").getAsBigDecimal().intValueExact());
        if (!world.isInWorldBounds(pos) || !world.getChunkSource().hasChunk(pos.getX() >> 4, pos.getZ() >> 4))
            throw new IllegalArgumentException("Position outside loaded world: " + pos);
        return pos;
    }

    private static Object handle(IntegratedServer server, JsonObject req) throws Exception {
        var players = server.getPlayerList().getPlayers();
        if (server.isPublished() || !server.isRunning() || players.size() != 1)
            throw new IllegalStateException("Requires a private, loaded single-player world");
        var player = players.getFirst();
        var level = player.level();
        String op = req.get("op").getAsString();
        boolean enabled = server.getWorldData().isAllowCommands();
        if (op.equals("status")) {
            return Map.of("world", server.getWorldData().getLevelName(), "commands", enabled,
                "dimension", level.dimension().identifier().toString(), "tick", server.getTickCount(),
                "position", List.of(player.getX(), player.getY(), player.getZ()),
                "yaw", player.getYRot(), "pitch", player.getXRot(), "paused", server.isPaused(),
                "gamemode", player.gameMode().toString());
        }
        if (op.equals("read")) {
            var pos = position(level, req);
            return Map.of("state", level.getBlockState(pos).toString(),
                          "neighbor_signal", level.getBestNeighborSignal(pos));
        }
        if (!enabled || server.isPaused())
            throw new IllegalStateException("Enable commands and resume the game before editing");
        switch (op) {
            case "lever" -> {
                var pos = position(level, req);
                var state = level.getBlockState(pos);
                if (!(state.getBlock() instanceof LeverBlock lever))
                    throw new IllegalArgumentException("No lever at " + pos);
                if (state.getValue(BlockStateProperties.POWERED) != req.get("powered").getAsBoolean())
                    lever.pull(state, level, pos, player);
                return Map.of("powered", level.getBlockState(pos).getValue(BlockStateProperties.POWERED));
            }
            case "command" -> {
                String cmd = req.get("command").getAsString().strip();
                if (cmd.length() > 512 || !COMMANDS.contains(cmd.split(" ", 2)[0])
                        || cmd.matches("(?s).*[{}\\r\\n].*"))
                    throw new IllegalArgumentException("Unsupported command or NBT");
                var response = new JsonObject();
                var source = player.createCommandSourceStack().withSuppressedOutput().withCallback((ok, value) -> {
                    response.addProperty("success", ok);
                    response.addProperty("result", value);
                });
                server.getCommands().performPrefixedCommand(source, cmd);
                if (!response.has("success") || !response.get("success").getAsBoolean())
                    throw new IllegalArgumentException("Command failed or made no change: " + cmd);
                return response;
            }
            case "place" -> {
                var blocks = req.getAsJsonArray("blocks");
                if (blocks.isEmpty() || blocks.size() > 4096) throw new IllegalArgumentException("Expected 1..4096 blocks");
                var plan = new LinkedHashMap<BlockPos, BlockState>();
                for (var item : blocks) {
                    var block = item.getAsJsonObject();
                    var pos = position(level, block);
                    String name = block.get("state").getAsString();
                    if (!name.matches("(minecraft:)?[a-z0-9_]+(\\[[a-z0-9_=,]+\\])?"))
                        throw new IllegalArgumentException("Invalid block state: " + name);
                    var state = BlockStateParser.parseForBlock(BuiltInRegistries.BLOCK, name, false).blockState();
                    if (plan.put(pos, state) != null || !level.getBlockState(pos).isAir())
                        throw new IllegalArgumentException("Duplicate or occupied position: " + pos);
                }
                int count = 0;
                for (var entry : plan.entrySet()) {
                    if (!level.setBlockAndUpdate(entry.getKey(), entry.getValue()))
                        throw new IllegalStateException("Placement stopped after " + count + " blocks");
                    count++;
                }
                return Map.of("placed", count);
            }
            default -> throw new IllegalArgumentException("Unknown operation");
        }
    }
}
