package eda;

import com.google.gson.*;
import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/** Clock-triggered photography on a disposable copy. Operate RUN once,
 * observe the board's own rising edges, and freeze only for framebuffer IO.
 * No register, data switch, clock pin or output lamp is ever assigned. */
final class BoardCamera {
    private final BlockPos run, root;
    private final List<BlockPos> lamps=new ArrayList<>();
    private final JsonArray vector;
    private final int period, delay;
    private boolean powered, started;
    private long origin, time;
    private int target, edge;
    private volatile String sampled;

    BoardCamera() throws IOException {
        var spec=JsonParser.parseString(Files.readString(Path.of("osc.json"))).getAsJsonObject();
        run=position(spec.getAsJsonArray("run"));
        root=position(spec.getAsJsonArray("root"));
        vector=spec.getAsJsonArray("expected");
        period=spec.get("period_gt").getAsInt();
        delay=spec.get("sampleDelay").getAsInt();
        if(spec.has("reset")||!spec.get("inputs").getAsString().matches("0+")
                ||period<4||delay<=0||delay>=period)
            throw new IOException("camera needs zero-input power-on oscillator plan");
        for(String line:Files.readAllLines(Path.of("test.txt"))) {
            var fields=line.trim().split("\\s+");
            if(fields[0].equals("out"))lamps.add(new BlockPos(Integer.parseInt(fields[1]),
                Integer.parseInt(fields[2]),Integer.parseInt(fields[3])));
        }
        if(lamps.isEmpty())throw new IOException("no registered lamps");
    }
    private static BlockPos position(JsonArray p) {
        return new BlockPos(p.get(0).getAsInt(),p.get(1).getAsInt(),p.get(2).getAsInt());
    }
    private String read(Level world) {
        var bits=new StringBuilder();
        for(var p:lamps){
            var state=world.getBlockState(p);
            if(!state.is(Blocks.REDSTONE_LAMP))return "";
            bits.append(state.getValue(BlockStateProperties.LIT)?'1':'0');
        }
        return bits.toString();
    }
    boolean ready(Level client) {return target==0 || (sampled!=null&&sampled.equals(read(client)));}
    void record(JsonObject row) {
        row.addProperty("edge",edge);
        if(target>0){
            row.addProperty("lamps",sampled);
            row.addProperty("sample_gt",time);
        }
    }
    int begin(ServerLevel world,int stop) throws IOException {
        sampled=null;
        if(stop<edge||stop>vector.size())throw new IOException("non-monotone or unknown clock edge");
        target=stop;
        if(stop==0)return 0;
        var manager=world.getServer().tickRateManager();
        if(!started){
            var sw=world.getBlockState(run);
            if(!sw.is(Blocks.LEVER)||sw.getValue(BlockStateProperties.POWERED))
                throw new IOException("board has no inactive RUN lever");
            ((LeverBlock)sw.getBlock()).pull(sw,world,run,world.getServer().getPlayerList().getPlayers().getFirst());
            started=true;
        }
        long ticks=(long)(target-edge)*period;
        if(ticks>10000000L)throw new IOException("excessive frame interval");
        if(ticks>0)manager.setFrozen(false);
        // Stop sprinting a little before the target so the client's chunk
        // rebuild queue can catch up. The redstone itself runs untouched.
        if(ticks>64)manager.requestGameToSprint((int)ticks-32);
        return (int)ticks+period;
    }
    boolean observe(ServerLevel world) throws IOException {
        if(target==0 || sampled!=null)return true;
        var clk=world.getBlockState(root);
        if(!clk.is(Blocks.REPEATER))throw new IOException("missing clock root");
        boolean high=clk.getValue(BlockStateProperties.POWERED);
        if(high&&!powered){
            if(edge>0&&world.getGameTime()-origin!=period)throw new IOException("unexpected board period");
            origin=world.getGameTime();
            edge++;
        }
        powered=high;
        if(edge<target||world.getGameTime()-origin<delay)return false;
        if(edge!=target||world.getGameTime()-origin!=delay)throw new IOException("missed sample edge "+target);
        String expected=vector.get(edge-1).getAsJsonObject().get("out").getAsString();
        var actual=read(world);
        if(!expected.equals(actual))throw new IOException("lamp mismatch at "+edge+" actual "+actual);
        time=world.getGameTime();
        world.getServer().tickRateManager().setFrozen(true);
        sampled=actual;
        return true;
    }
}
