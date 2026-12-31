package eda;

import com.google.gson.*;
import java.io.*;
import java.math.BigInteger;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.locks.LockSupport;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/** Blind ROM qualification on a disposable, already programmed save.
 * The only actuator is the board's RUN lever. No program, reference trace,
 * test driver or expected values are available to this process. */
public final class FlashMonitor implements ClientModInitializer {
    private ServerPlayer player;
    private ServerLevel level;
    private BlockPos run,root;
    private List<BlockPos> keys,lamps,states,address,data;
    private PrintWriter raw,reads;
    private boolean high,started,parked,distributed;
    private volatile boolean done;
    private boolean closing;
    private int t,limit,delay,period,wait,count,observed,rise,fall,armed,cap,batch;
    private long epoch;
    private String archive;
    private String lastLampBits;
    private String stateKinds;

    private static BlockPos pos(JsonArray v){
        if(v.size()!=3)throw new IllegalArgumentException("invalid coordinate");
        return new BlockPos(v.get(0).getAsInt(), v.get(1).getAsInt(), v.get(2).getAsInt());
    }
    private static List<BlockPos> bus(JsonObject cfg,String key,int width){
        var result=new ArrayList<BlockPos>();
        for(var v:cfg.getAsJsonArray(key))result.add(pos(v.getAsJsonArray()));
        if(result.size()!=width || new HashSet<>(result).size()!=width)
            throw new IllegalArgumentException("invalid port "+key);
        return result;
    }
    private void load() throws IOException {
        var cfg=JsonParser.parseString(Files.readString(Path.of("well.json"))).getAsJsonObject();
        if(!cfg.get("format").getAsString().equals("minechip/flash-run-1") ||
            !cfg.get("check").getAsBoolean())throw new IOException("test copies only");
        archive=cfg.get("archive").getAsString();
        run=pos(cfg.getAsJsonArray("run")); root=pos(cfg.getAsJsonArray("root"));
        int lights=cfg.getAsJsonArray("lamps").size();
        int inputs=cfg.getAsJsonArray("switches").size();
        if(lights<1 || lights>65536 || inputs<1 || inputs>65536)
            throw new IOException("invalid port widths");
        distributed=cfg.has("distributed") && cfg.get("distributed").getAsBoolean();
        keys=bus(cfg,"switches",inputs); lamps=bus(cfg,"lamps",lights);
        int width=cfg.get("width").getAsInt();
        if(width<1 || width>65536)throw new IOException("invalid register count");
        if(cfg.has("stateKinds")){
            stateKinds=cfg.get("stateKinds").getAsString();
            if(stateKinds.length()!=width || !stateKinds.matches("[br]+"))
                throw new IOException("incomplete state probe types");
        }
        states=bus(cfg,"states",width); address=bus(cfg,"address",cfg.getAsJsonArray("address").size());
        data=bus(cfg,"data",cfg.getAsJsonArray("data").size());
        if(address.isEmpty() || data.isEmpty())throw new IOException("missing ROM probes");
        cap=cfg.get("rate").getAsInt(); limit=cfg.get("edges").getAsInt();
        delay=cfg.get("delay").getAsInt(); period=cfg.get("period").getAsInt(); wait=cfg.get("wait").getAsInt();
        if(limit<4 || limit>4096 || cap<200 || cap>3000 || delay<=period/2 || delay>=period
           || wait<32 || wait>20000 || period<32 || period>20000)throw new IOException("invalid timing");
        raw=new PrintWriter(Files.newBufferedWriter(Path.of("raw-trace.csv")),true);
        raw.println("edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed");
        reads=new PrintWriter(Files.newBufferedWriter(Path.of("rom-reads.csv")),true);
        reads.println("edge,sample_gt,address,word");
    }
    private boolean on(BlockPos p, Block kind){
        var st=level.getBlockState(p);
        if(!st.is(kind))throw new IllegalStateException("wrong terminal at "+p.toShortString()+" "+st);
        return st.getValue(kind==Blocks.REPEATER || kind==Blocks.LEVER ?
                BlockStateProperties.POWERED:BlockStateProperties.LIT);
    }
    private String bits(List<BlockPos> pins,Block type){
        var buf=new StringBuilder();
        for(var p:pins)buf.append(on(p,type)?'1':'0');
        return buf.toString();
    }
    private String stateBits(){
        var buf=new StringBuilder();
        for(int i=0;i<states.size();i++){
            var p=states.get(i);
            var state=level.getBlockState(p);
            if(stateKinds!=null && stateKinds.charAt(i)=='r'){
                if(!state.is(Blocks.REPEATER))throw new IllegalStateException("missing repeater Q "+p);
                buf.append(state.getValue(BlockStateProperties.POWERED)?'1':'0');
            }else{
                if(!(state.getBlock() instanceof CopperBulbBlock))throw new IllegalStateException("missing bulb Q "+p);
                buf.append(state.getValue(BlockStateProperties.LIT)?'1':'0');
            }
        }
        return buf.toString();
    }
    private java.math.BigInteger number(List<BlockPos> pins){
        var result=java.math.BigInteger.ZERO;
        for(int i=0;i<pins.size();i++)if(on(pins.get(i),Blocks.REPEATER))result=result.setBit(i);
        return result;
    }
    private void power(boolean want){
        if(on(run,Blocks.LEVER)==want)throw new IllegalStateException("unexpected RUN level");
        var state=level.getBlockState(run);
        ((LeverBlock)state.getBlock()).pull(state,level,run,player);
        if(on(run,Blocks.LEVER)!=want)throw new IllegalStateException("RUN did not switch");
    }
    private void status(String result,String detail) throws IOException {
        var record=new JsonObject();
        record.addProperty("status",result);
        record.addProperty("detail",detail);
        record.addProperty("tick",t);
        record.addProperty("vector",observed-1);
        record.addProperty("samples",observed);
        record.addProperty("lamp_count",lamps.size());
        if(lastLampBits!=null){
            var word=new BigInteger(new StringBuilder(lastLampBits).reverse().toString(),2);
            record.addProperty("last_led_hex",String.format(Locale.ROOT,"%0"+((lamps.size()+3)/4)+"x",word));
        }
        record.addProperty("archive_sha256",archive);
        record.addProperty("run_transitions",parked?2:started?1:0);
        record.addProperty("rate",cap);
        Files.writeString(Path.of("play-status.json"),record+"\n");
    }
    private void tick(MinecraftServer server) throws IOException {
        t++;
        if(t<100)return;
        if(!started){
            if(!level.hasChunkAt(root) || !level.hasChunkAt(run) ||
                    states.stream().anyMatch(p->!level.hasChunkAt(p))){
                if(t>5000)throw new IOException("required ROM board chunks are not available");
                return;
            }
            if(on(root,Blocks.REPEATER) || on(run,Blocks.LEVER) || bits(keys,Blocks.LEVER).contains("1"))
                throw new IOException("board must start with all levers off");
            armed=t+wait;
            epoch=System.nanoTime();
            started=true;
            server.tickRateManager().requestGameToSprint((limit+4)*period+wait*3);
        }
        // Cap the new process only. Do not accumulate scheduling debt.
        if(++batch==24){
            long left=epoch+24_000_000_000L/cap-System.nanoTime();
            if(left>0)LockSupport.parkNanos(left);
            epoch=System.nanoTime();batch=0;
        }
        if(t<armed)return;
        if(t==armed){
            if(stateBits().contains("1"))throw new IOException("nonzero power-on state");
            Files.writeString(Path.of("initial-rom.csv"),String.format(Locale.ROOT,
                "sample_gt,address,word%n%d,%d,%0"+((data.size()+3)/4)+"x%n",t,number(address),number(data)));
            power(true);
        }
        if(t>armed+(limit+3)*period+wait)throw new IOException("missing oscillator transition");
        boolean now=on(root,Blocks.REPEATER);
        if(now&&!high){
            if(parked || (count>0 && (t-rise!=period || observed!=count)))throw new IOException("bad period");
            rise=t;count++;
        }
        if(!now&&high){
            fall=t;
            if(fall-rise!=period/2)throw new IOException("invalid half period");
            if(count==limit){power(false);parked=true;}
        }
        high=now;
        if(count>observed && t==rise+delay){
            String switches=bits(keys,Blocks.LEVER);
            if(switches.contains("1"))throw new IOException("data or manual clock changed");
            lastLampBits=bits(lamps,distributed?Blocks.REPEATER:Blocks.REDSTONE_LAMP);
            raw.printf(Locale.ROOT,"%d,%d,%d,%d,%s,%s,%s%n",observed,rise,fall,t,switches,
                    stateBits(),lastLampBits);
            reads.printf(Locale.ROOT,"%d,%d,%d,%0"+((data.size()+3)/4)+"x%n",observed,t,number(address),number(data));
            observed++;
        }
        if(parked && observed==limit && t>=fall+wait+period){
            if(high || on(run,Blocks.LEVER) || raw.checkError() || reads.checkError())throw new IOException("drain failed");
            raw.close();reads.close();
            server.tickRateManager().stopSprinting(player.createCommandSourceStack());
            status("PASS","recorded blind RUN samples");
            done=true;
        }
    }
    @Override public void onInitializeClient(){
        try{load();}catch(IOException e){throw new IllegalStateException(e);}
        ServerTickEvents.END_SERVER_TICK.register(s->{
            if(done || s.getPlayerList().getPlayers().isEmpty())return;
            try{
                if(level==null){level=s.overworld();player=s.getPlayerList().getPlayers().getFirst();}
                if(!s.isSingleplayer() || s.isPublished() || s.getPlayerList().getPlayers().size()!=1)
                    throw new IOException("local single player required");
                tick(s);
            }catch(Exception e){
                try{
                    if(started && !parked && on(run,Blocks.LEVER))power(false);
                    status("FAIL",e.toString());
                    Files.writeString(Path.of("failure.txt"),e.toString()+"\n");
                }catch(Exception ignored){}
                done=true;
            }
        });
        ClientTickEvents.END_CLIENT_TICK.register(c->{
            if(!done || closing)return;
            closing=true;
            if(c.hasSingleplayerServer())c.disconnectWithSavingScreen();
            c.stop();
        });
    }
}
