// Invoked by tools/verify_litematic.py with original, SHA-512 checked releases.
// No game main(), world loading, entry point dispatch or schematic placement.
import fi.dy.masa.litematica.schematic.LitematicaSchematic;
import fi.dy.masa.litematica.world.SchematicWorldHandler;
import fi.dy.masa.malilib.util.data.tag.converter.DataConverterNbt;
import com.google.gson.internal.UnsafeAllocator;
import net.minecraft.client.Minecraft;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.NbtAccounter;
import net.minecraft.nbt.NbtIo;
import net.minecraft.nbt.NbtUtils;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.BitSet;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Locale;

public final class VerifyLitematica {
    // MaLiLib FileUtils consults Minecraft.getInstance().gameDirectory when
    // the mod's default config values are initialized. Construct only the
    // directory context, never call a client constructor or a game main().
    // The schematic reader, NBT codecs, block palette and registries run
    // exactly as shipped by Mojang and the two Modrinth release artifacts.
    static void prepareDirectoryContext() throws Exception {
        need(Minecraft.getInstance()==null,"refusing a live Minecraft runtime");
        var shell = UnsafeAllocator.INSTANCE.newInstance(Minecraft.class);
        var dir = Minecraft.class.getDeclaredField("gameDirectory");
        dir.setAccessible(true);
        dir.set(shell, Path.of(".").toRealPath().toFile());
        var singleton = Minecraft.class.getDeclaredField("instance");
        singleton.setAccessible(true);
        singleton.set(null,shell);
        need(Files.isSameFile(Minecraft.getInstance().gameDirectory.toPath(),Path.of(".")), "wrong isolated directory");
    }
    static void need(boolean ok, String message) {
        if (!ok) throw new IllegalArgumentException(message);
    }
    static void origin(Class<?> type, String expected) throws Exception {
        Path jar = Path.of(type.getProtectionDomain().getCodeSource().getLocation().toURI());
        need(Files.isSameFile(jar, Path.of(expected)), "unexpected class origin for " + type);
    }
    static void check(Path work, PrintStream console) throws Exception {
        String top = Files.readString(work.resolve("top.txt"));
        Path file = work.resolve(top + ".litematic");
        LitematicaSchematic schematic = LitematicaSchematic.createFromFile(file.getParent(), file.getFileName().toString());
        need(schematic != null, "official schematic loader returned null");
        var metadata = schematic.getMetadata();
        need(metadata.getSchematicVersion()==7 && metadata.getMinecraftDataVersion()==5136,
             "wrong loaded schematic or data version");
        need(metadata.getName().equals(top), "unexpected loaded schematic name");
        need(schematic.getSubRegionCount() == 1, "expected one region");
        String name = schematic.getAreaSizes().keySet().iterator().next();
        need(schematic.getSubRegionPosition(name).equals(BlockPos.ZERO), "unexpected region offset");
        var container = schematic.getSubRegionContainer(name);
        var size = container.getSize();
        int w = size.getX(), h = size.getY(), d = size.getZ();
        need(w > 0 && h > 0 && d > 0, "empty or negative schematic");
        int[] bounds = {w, h, d};
        int volume = Math.multiplyExact(w, Math.multiplyExact(h, d));
        need(size.equals(metadata.getEnclosingSize()) && volume == metadata.getTotalVolume(), "dimension mismatch");
        var entities = new HashMap<>(schematic.getBlockEntityMapForRegion(name));
        int entityCount = entities.size();
        var seen = new BitSet(volume);
        int parts = 0;
        long properties = 0;
        int comparatorCount = 0, composterCount = 0, intermediateSignals = 0;
        for (String line : Files.readAllLines(work.resolve("offsets.csv"))) {
            int[] off = Arrays.stream(line.split(",")).mapToInt(Integer::parseInt).toArray();
            need(off.length==7, "invalid tile placement");
            CompoundTag nbt = NbtIo.readCompressed(work.resolve("part-"+(parts++)+".nbt"), NbtAccounter.create(128L<<20));
            need(nbt.getIntOr("DataVersion", -1) == 5136, "wrong structure version");
            var dimensions=nbt.getList("size").orElseThrow();
            need(dimensions.size()==3, "invalid structure size vector");
            for (int k=0;k<3;k++) {
                need(dimensions.getInt(k).orElseThrow()==off[k+3] && off[k]>=0 && off[k+3]>=1
                     && off[k+3]<=48 && off[k]<=bounds[k]-off[k+3],
                     "invalid tile dimensions");
            }
            var palette = nbt.getList("palette").orElseThrow();
            var cells = nbt.getList("blocks").orElseThrow();
            need(cells.size()==off[6], "wrong tile count");
            BlockState[] types = new BlockState[palette.size()];
            int[] fields = new int[palette.size()];
            for (int i=0;i<palette.size();i++) {
                CompoundTag tag = palette.getCompound(i).orElseThrow();
                BlockState state = NbtUtils.readBlockState(BuiltInRegistries.BLOCK, tag);
                need(!state.isAir(), "unknown or empty block in vanilla reference palette");
                CompoundTag round = NbtUtils.writeBlockState(state);
                need(tag.getStringOr("id","").equals(round.getStringOr("id","?")), "vanilla ID mismatch");
                var from = tag.getCompoundOrEmpty("properties");
                var to = round.getCompoundOrEmpty("properties");
                for (String k : from.keySet()) need(from.get(k).equals(to.get(k)), "vanilla property mismatch: "+tag);
                fields[i]=from.size();
                types[i]=state;
            }
            for (int i=0;i<cells.size();i++) {
                CompoundTag b = cells.getCompound(i).orElseThrow();
                var p = b.getList("pos").orElseThrow();
                need(p.size()==3, "invalid voxel coordinate");
                for (int k=0;k<3;k++) {
                    int coordinate=p.getInt(k).orElseThrow();
                    need(coordinate>=0 && coordinate<off[k+3], "voxel outside tile");
                }
                int x = off[0]+p.getInt(0).orElseThrow(), y = off[1]+p.getInt(1).orElseThrow(), z = off[2]+p.getInt(2).orElseThrow();
                need(x>=0 && y>=0 && z>=0 && x<w && y<h && z<d, "out of bounds");
                int index = (y*d+z)*w+x;
                need(!seen.get(index),"duplicate cell");
                seen.set(index);
                int state = b.getIntOr("state",-1);
                need(state>=0 && state<types.length, "invalid palette index");
                var actual=container.get(x,y,z);
                if (!types[state].equals(actual)) {
                    throw new IllegalStateException("block mismatch at "+x+","+y+","+z+" expected "+types[state]+" read "+actual);
                }
                properties+=fields[state];
                boolean comparator = actual.getBlock()==Blocks.COMPARATOR;
                if (actual.getBlock()==Blocks.COMPOSTER) ++composterCount;
                if (comparator) {
                    ++comparatorCount;
                    need(b.contains("nbt"),"missing comparator state");
                }
                if (b.contains("nbt")) {
                    var payload = entities.remove(new BlockPos(x,y,z));
                    need(payload!=null, "missing Litematica block entity");
                    CompoundTag decoded = DataConverterNbt.toVanillaCompound(payload).copy();
                    need(decoded.getIntOr("x",x)==x && decoded.getIntOr("y",y)==y && decoded.getIntOr("z",z)==z, "tile coordinates changed");
                    decoded.remove("x"); decoded.remove("y"); decoded.remove("z");
                    need(decoded.equals(b.getCompound("nbt").orElseThrow()), "tile payload mismatch");
                    if (comparator) {
                        need(decoded.getStringOr("id","").equals("minecraft:comparator"),"unexpected comparator entity");
                        int level=decoded.getIntOr("OutputSignal",-1);
                        need(level>=0 && level<=15, "invalid comparator signal");
                        var attrs=NbtUtils.writeBlockState(actual).getCompoundOrEmpty("properties");
                        boolean powered=attrs.getStringOr("powered","false").equals("true");
                        need(powered==(level>0),"inconsistent comparator states at "+x+","+y+","+z);
                        if (level>0 && level<15) ++intermediateSignals;
                    }
                }
            }
        }
        need(entities.isEmpty() && seen.cardinality()==metadata.getTotalBlocks(), "extra or missing block entities or blocks");
        for(int i=seen.nextClearBit(0);i<volume;i=seen.nextClearBit(i+1)) {
            need(container.get(i%w, i/(w*d), i/w%d).isAir(), "extra voxel");
        }
        Path sites=work.resolve("sites.csv");
        if (Files.isRegularFile(sites)) {
            var rows=Files.readAllLines(sites);
            boolean analog=rows.get(0).equals("composter");
            need(analog || rows.get(0).equals("torch"), "unknown ROM storage type");
            int lanes=analog?11:32;
            need(rows.size()==1+64*lanes,"incorrect number of ROM sites");
            StringBuilder image=new StringBuilder();
            for (int word=0;word<64;word++) {
                long value=0;
                for (int lane=0;lane<lanes;lane++) {
                    int[] xyz=Arrays.stream(rows.get(1+word*lanes+lane).split(",")).mapToInt(Integer::parseInt).toArray();
                    need(xyz.length==3, "invalid ROM coordinate");
                    for (int k=0;k<3;k++) need(xyz[k]>=0 && xyz[k]<bounds[k], "ROM site outside schematic");
                    var cell=container.get(xyz[0],xyz[1],xyz[2]);
                    if (analog) {
                        need(cell.getBlock()==Blocks.COMPOSTER,"expected a composter storage site");
                        var propertiesTag=NbtUtils.writeBlockState(cell).getCompoundOrEmpty("properties");
                        int level=Integer.parseInt(propertiesTag.getStringOr("level","0"));
                        need(level>=0 && level<=8 && level!=7,"unstable storage digit");
                        value|=(long)Math.min(level,7)<<(3*lane);
                    } else {
                        need(cell.isAir() || cell.getBlock()==Blocks.REDSTONE_TORCH,"unexpected torch mask block");
                        if (!cell.isAir()) value|=1L<<lane;
                    }
                }
                need(value<0x100000000L,"nonzero upper padding bit");
                image.append(String.format(Locale.ROOT,"%08x\n",value));
            }
            byte[] digest=MessageDigest.getInstance("SHA-256").digest(image.toString().getBytes(StandardCharsets.US_ASCII));
            console.println("MINECHIP_PROGRAM "+work.getFileName()+" "+HexFormat.of().formatHex(digest));
        }
        console.println("MINECHIP_LITEMATICA "+work.getFileName()+" "+Arrays.toString(new long[]{
            w,h,d,volume,seen.cardinality(),entityCount,properties,parts,comparatorCount,composterCount,intermediateSignals}));
    }
    public static void main(String[] args) throws Exception {
        need(args.length>=4 && Boolean.getBoolean("java.awt.headless"), "expected headless inputs");
        PrintStream output = System.out;
        origin(SharedConstants.class, args[0]);
        origin(Minecraft.class, args[0]);
        origin(LitematicaSchematic.class,args[1]);
        origin(SchematicWorldHandler.class,args[1]);
        origin(DataConverterNbt.class,args[2]);
        SharedConstants.tryDetectVersion();
        need(SharedConstants.getCurrentVersion().dataVersion().version()==5136,"wrong Minecraft runtime");
        Bootstrap.bootStrap();
        output.println("MINECHIP_BOOTSTRAP 5136");
        prepareDirectoryContext();
        SchematicWorldHandler.INSTANCE.setDynamicRegistryManager(RegistryAccess.fromRegistryOfRegistries(BuiltInRegistries.REGISTRY));
        for(int i=3;i<args.length;i++) check(Path.of(args[i]),output);
    }
}
