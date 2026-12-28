package eda;

import com.google.gson.*;
import net.minecraft.commands.arguments.IntegerArgument;
import net.minecraft.commands.arguments.StringArgument;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.lang.management.ThreadMXBean;
import java.math.BigInteger;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.locks.LockSupport;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.ChatFormatting;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.core.BlockPos;
import net.minecraft.network.chat.ClickEvent;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.LeverBlock;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/** Optional single-player console. Only actual input levers are actuated.
 * No block writes, internal probes, firmware image, or prerecorded display.
 * During a bounded sprint the integrated server voluntarily yields to the OS.
 * Outside a job the original world tick rate is unchanged. */
public final class WellConsole implements ClientModInitializer {
    private enum Stage { IDLE, PROGRAM, ARM, RUN, DRAIN, FAILED }
    private Stage stage=Stage.IDLE;
    private final ThreadMXBean mx=ManagementFactory.getThreadMXBean();
    private final List<BlockPos> keys=new ArrayList<>(), lamps=new ArrayList<>();
    private final List<String> checks=new ArrayList<>();
    private MinecraftServer server;
    private ServerPlayer player;
    private ServerLevel level;
    private JsonObject cfg;
    private BlockPos run,root;
    private int wait,period,delay,rate,t,timer,steps,seq,a,b,edges,at,timeout,moves,part;
    private long lastHint,paceStart,jobStart,jobCpu,spentNs,spentCpu;
    private boolean ready,testing,next,stopping,high,canMeasure,loop;
    private boolean zoomed=true;
    private final List<Integer> words=new ArrayList<>();
    private java.io.PrintWriter observations;
    private int lastRise=-1,observed,roundEdges,cap;
    // UI scratchpad only. The board never reads these fields directly.
    private int editA=0xf3,editB=0xfc;
    private volatile boolean done;
    private String initial;

    private static BlockPos point(JsonArray v) {
        if(v.size()!=3)throw new IllegalArgumentException("invalid pin");
        return new BlockPos(v.get(0).getAsInt(),v.get(1).getAsInt(),v.get(2).getAsInt());
    }
    private int value(String k) {return cfg.get(k).getAsBigDecimal().intValueExact();}
    private void load() throws IOException {
        cfg=JsonParser.parseString(Files.readString(Path.of("well.json"))).getAsJsonObject();
        testing=cfg.get("check").getAsBoolean();
        loop=testing && cfg.has("loop") && cfg.get("loop").getAsBoolean();
        if(loop){
            observations=new java.io.PrintWriter(Files.newBufferedWriter(Path.of("player-lamps.csv")),true);
            observations.println("edge,rise_gt,sample_gt,led_hex");
        }
        wait=value("wait");period=value("period");delay=value("delay");rate=cap=value("rate");
        roundEdges=value("edges");
        if(!cfg.get("format").getAsString().equals("minechip/well-console-1") ||
                (roundEdges!=94 && roundEdges!=667) || wait<20 || wait>20000 || period<40 || period>20000 ||
                delay<=period/2 || delay>=period || rate<200 || rate>3000)
            throw new IOException("invalid console timing");
        run=point(cfg.getAsJsonArray("run"));root=point(cfg.getAsJsonArray("root"));
        for(var p:cfg.getAsJsonArray("switches"))keys.add(point(p.getAsJsonArray()));
        for(var p:cfg.getAsJsonArray("lamps"))lamps.add(point(p.getAsJsonArray()));
        var points=new HashSet<>(lamps);
        points.addAll(keys);points.add(root);points.add(run);
        if(lamps.size()!=128 || keys.size()!=9 || points.size()!=139)
            throw new IOException("invalid console terminals");
        canMeasure=mx.isCurrentThreadCpuTimeSupported() && mx.isThreadCpuTimeEnabled();
    }
    @Override public void onInitializeClient() {
        try { load(); } catch(Exception e){throw new IllegalStateException("missing verified board",e);}
        CommandRegistrationCallback.EVENT.register((dispatcher,registry,env)->{
            var cmd=Commands.literal("well").executes(c->action(c.getSource(),"help",""));
            for(String name:List.of("help","run","next","pause","view","desk","step","edit","zoom")){
                var op=Commands.literal(name).executes(c->action(c.getSource(),name,""));
                if(name.equals("step"))op.then(Commands.argument("edges",IntegerArgument.integer(1,roundEdges))
                    .executes(c->action(c.getSource(),name,Integer.toString(IntegerArgument.getInteger(c,"edges")))));
                cmd.then(op);
            }
            for(String name:List.of("program","play")){
                cmd.then(Commands.literal(name).then(Commands.argument("A",StringArgument.word())
                    .then(Commands.argument("B",StringArgument.word())
                        .executes(c->action(c.getSource(),name,
                            StringArgument.getString(c,"A")+" "+StringArgument.getString(c,"B"))))));
            }
            cmd.then(Commands.literal("rate").then(Commands.argument("cap",IntegerArgument.integer(200,cap))
                    .executes(c->action(c.getSource(),"rate",Integer.toString(IntegerArgument.getInteger(c,"cap"))))));
            cmd.then(Commands.literal("cell").then(Commands.argument("bit",IntegerArgument.integer(0,15))
                    .executes(c->action(c.getSource(),"cell",Integer.toString(IntegerArgument.getInteger(c,"bit"))))));
            for(String mode:List.of("left","right","both","off")){
                cmd.then(Commands.literal("mirror").then(Commands.literal(mode)
                        .executes(c->action(c.getSource(),"mirror",mode))));
            }
            dispatcher.register(cmd);
        });
        ServerTickEvents.END_SERVER_TICK.register(s->{
            if(done || stage==Stage.FAILED || s.getPlayerList().getPlayers().isEmpty())return;
            try {
                if(server==null){server=s;level=s.overworld();player=s.getPlayerList().getPlayers().getFirst();}
                if(s!=server || !s.isSingleplayer() || s.isPublished() ||
                    s.getPlayerList().getPlayers().size()!=1 || player!=s.getPlayerList().getPlayers().getFirst())
                    throw new IllegalStateException("only the isolated local world is supported");
                tick();
            } catch(Exception e){fail(e);}
        });
        ClientTickEvents.END_CLIENT_TICK.register(client->{if(done)client.stop();});
    }
    private void tell(String text) {player.sendSystemMessage(Component.literal("余烬井  ·  "+text));}
    private Component button(String label,ChatFormatting color,String command){
        return Component.literal(label).withStyle(color)
                .withStyle(s->s.withClickEvent(new ClickEvent.RunCommand("/well "+command)));
    }
    private void editor(){
        String pair=String.format(Locale.ROOT,"%02X %02X",editA,editB);
        player.sendSystemMessage(Component.literal("余烬井  /  图案编程    ")
                .append(Component.literal("A "+pair.substring(0,2)).withStyle(ChatFormatting.GOLD))
                .append("    ").append(Component.literal("B "+pair.substring(3)).withStyle(ChatFormatting.AQUA)));
        for(int y=0;y<2;y++){
            var line=Component.literal(y==0?" 上  ":" 下  ");
            for(int x=0;x<8;x++){
                if(x==4)line.append("   ");
                int mask=1<<(4*y+x%4);
                boolean lit=((x<4?editA:editB)&mask)!=0;
                var tint=x<4?ChatFormatting.GOLD:ChatFormatting.AQUA;
                line.append(button(lit?"[■]":"[□]",lit?tint:ChatFormatting.GRAY,"cell "+(8*y+x)));
            }
            player.sendSystemMessage(line);
        }
        player.sendSystemMessage(Component.literal(" ")
                .append(button("[写入并运行]",ChatFormatting.GREEN,"play "+pair))
                .append(button("  [只写入]",ChatFormatting.AQUA,"program "+pair))
                .append(button("  [停钟]",ChatFormatting.RED,"pause")));
    }
    private void help() {
        player.sendSystemMessage(Component.literal("余烬井  ·  按 T 打开聊天，点击 ")
                .append(button("[图案编程]",ChatFormatting.GOLD,"edit"))
                .append(" 或输入 /well edit"));
        tell("/well play FC F3   写入两枚拼块并跑一轮   /well pause   停钟");
        tell("/well rate "+Math.min(cap,600)+"   降速   /well mirror left   左井镜像   /well mirror off   关闭镜像");
        tell("/well program F3 FC   恢复出厂图案   /well run   从当前状态运行");
        tell("/well next   下次画面变化   /well step 1   单步   /well zoom   大屏   /well view   全景   /well desk   操作台");
    }
    private void camera(boolean screen){
        var v=cfg.getAsJsonArray(screen?"screen":"desk");
        player.setGameMode(screen?GameType.SPECTATOR:GameType.CREATIVE);
        if(!player.teleportTo(level,v.get(0).getAsDouble(),v.get(1).getAsDouble(),v.get(2).getAsDouble()+(screen && zoomed?5.0:0.0),
                Set.of(),v.get(3).getAsFloat(),v.get(4).getAsFloat(),false))
            throw new IllegalStateException("camera refused");
    }
    private int action(CommandSourceStack source,String cmd,String args) {
        if(!ready || source.getPlayer()!=player || source.getServer()!=server || server.isPublished() ||
                stage==Stage.FAILED || done)return 0;
        try {
            if(cmd.equals("help")){help();return 1;}
            if(cmd.equals("edit") || cmd.equals("cell")){
                if(cmd.equals("cell")){
                    int cell=Integer.parseInt(args);
                    int bit=1<<(cell/8*4+cell%4);
                    if((cell&4)==0)editA^=bit;else editB^=bit;
                }
                editor();return 1;
            }
            if(cmd.equals("rate")){
                rate=Integer.parseInt(args);
                tell("快进上限 "+rate+" GT/s  ·  本次最高 "+cap+" GT/s");
                return 1;
            }
            if(cmd.equals("desk")){camera(false);return 1;}
            if(cmd.equals("zoom") || cmd.equals("view")){
                zoomed=cmd.equals("zoom");camera(true);return 1;
            }
            if(cmd.equals("pause")){
                if(stage==Stage.RUN){stopping=true;tell("将在本次完整时钟脉冲后停机");}
                else if(stage==Stage.PROGRAM || stage==Stage.ARM){steps=0;tell("本次写入稳定后停机");}
                else if(stage==Stage.IDLE && lever(run)){tell("手动 RUN 已打开，请先拨回原位");}
                else tell("板钟已关闭");
                return 1;
            }
            if(stage!=Stage.IDLE){tell("上一次操作尚未完成。可用 /well pause 停机");return 0;}
            if(lever(run) || lever(keys.get(8)) || clock()){
                tell("请先关闭手动 RUN 和 STEP，等信号稳定");return 0;
            }
            boolean program=cmd.equals("program") || cmd.equals("play");
            if(program){
                if(!args.matches("(?i)[0-9a-f]{2} [0-9a-f]{2}")){
                    tell("每枚拼块使用两位十六进制数，例如 /well play FC F3");return 0;
                }
                a=Integer.parseInt(args.substring(0,2),16);
                b=Integer.parseInt(args.substring(3),16);
                editA=a;editB=b;
            } else if(lever(keys.get(0))){
                tell("运行前请关闭 RESET");return 0;
            }
            if(server.tickRateManager().isSprinting() || server.tickRateManager().isFrozen()){
                tell("请先结束其他快进或冻结操作");return 0;
            }
            if(cmd.equals("mirror")){
                int mode=switch(args){case "left" -> 1;case "right" -> 2;case "both" -> 3;default -> 0;};
                // RESET is low and both clock sources are off. Mirroring is
                // read by the next instruction fetch, never by the lamps.
                for(int k=1;k<8;k++)switchTo(keys.get(k),k==1?mode!=0:(mode & (1<<(k-2)))!=0);
                tell("镜像设置 "+args+"，下次取图案指令生效。用 /well run 继续");
                return 1;
            }
            next=cmd.equals("next");stopping=false;
            steps=switch(cmd){
                case "program" -> 0;
                case "play" -> roundEdges-1;
                case "step" -> args.isEmpty()?1:Integer.parseInt(args);
                case "next" -> 90;
                default -> roundEdges;
            };
            seq=edges=0;
            initial=read();
            if(cmd.equals("play"))camera(true);
            jobStart=paceStart=System.nanoTime();
            jobCpu=canMeasure?mx.getCurrentThreadCpuTime():0;
            at=t;lastHint=0;
            // Bound the client request independently of its redstone clock.
            timeout=t+20*wait+(steps+4)*period;
            server.tickRateManager().requestGameToSprint(timeout-t+128);
            timer=t+wait;
            stage=program?Stage.PROGRAM:Stage.ARM;
            tell(program?"通过操作台写入 "+args+"，请勿同时拨动拉杆":"准备启动，保持当前开关不动");
            return 1;
        }catch(Exception e){fail(e);return 0;}
    }
    private boolean lever(BlockPos p){
        var state=level.getBlockState(p);
        if(!state.is(Blocks.LEVER))throw new IllegalStateException("missing lever "+p);
        return state.getValue(BlockStateProperties.POWERED);
    }
    private void switchTo(BlockPos p,boolean value){
        if(!p.equals(run) && !keys.contains(p))throw new IllegalArgumentException("non-input");
        if(lever(p)==value)return;
        var state=level.getBlockState(p);
        ((LeverBlock)state.getBlock()).pull(state,level,p,player);
        if(lever(p)!=value)throw new IllegalStateException("switch did not move");
        moves++;
    }
    private boolean clock(){
        var state=level.getBlockState(root);
        if(!state.is(Blocks.REPEATER))throw new IllegalStateException("missing clock root");
        return state.getValue(BlockStateProperties.POWERED);
    }
    private String read(){
        var bits=BigInteger.ZERO;
        for(int i=0;i<lamps.size();i++){
            var state=level.getBlockState(lamps.get(i));
            if(!state.is(Blocks.REDSTONE_LAMP))throw new IllegalStateException("missing lamp "+i);
            if(state.getValue(BlockStateProperties.LIT))bits=bits.setBit(i);
        }
        return bits.toString(16);
    }
    private void program(){
        // Use the same low / high / low operation as an operator at the panel.
        // One preparation interval must elapse before every rising edge.
        int slot=seq/3;
        if(slot==5){
            for(int k=0;k<8;k++)switchTo(keys.get(k),false);
            stage=Stage.ARM;
        } else if(seq%3==0){
            int nibble=((slot<2?a:b)>>((slot&1)*4))&15;
            int word=slot==4?1:(3|(slot<<2)|(nibble<<4));
            for(int k=0;k<8;k++)switchTo(keys.get(k),(word&(1<<k))!=0);
        } else {
            if(loop && seq%3==1){
                int pins=0;
                for(int i=0;i<8;i++)if(lever(keys.get(i)))pins|=1<<i;
                words.add(pins);
            }
            switchTo(keys.get(8),seq%3==1);
        }
        seq++;
        timer=t+wait;
    }
    private void pace(){
        int count=t-at;
        if(count<24)return;
        // No catch-up burst after an expensive tick. Cap the time-averaged
        // sprint rate and yield additional time when the server is busy.
        long now=System.nanoTime();
        long elapsed=now-paceStart;
        long cpuCost=canMeasure?mx.getCurrentThreadCpuTime()-jobCpu:0;
        long reserve=cpuCost>0?cpuCost*2:0;
        long target=Math.max(count*1_000_000_000L/rate,Math.min(reserve,120_000_000L));
        while(elapsed<target && !Thread.currentThread().isInterrupted()){
            LockSupport.parkNanos(target-elapsed);
            elapsed=System.nanoTime()-paceStart;
        }
        paceStart=System.nanoTime();at=t;
        spentCpu+=Math.max(cpuCost,0);
        if(canMeasure)jobCpu=mx.getCurrentThreadCpuTime();
    }
    private void tick() throws IOException {
        t++;
        if(t<80)return;
        if(!ready){
            if(clock() || lever(run) || lever(keys.get(8)))throw new IllegalStateException("unparked board");
            for(var p:keys)lever(p);
            read();
            ready=true;
            if(!testing){help();camera(true);}
            timer=t+10;
        }
        if(stage==Stage.IDLE){
            if(testing && t>=timer)smoke();
            return;
        }
        if(loop && lastRise>=0 && t-lastRise==delay){
            observations.println(edges+","+lastRise+","+t+","+read());
            observed++;
        }
        if(t>timeout)throw new IllegalStateException("timed out, check RUN and STEP");
        pace();
        long now=System.nanoTime();
        if(now-lastHint>750_000_000L && !testing){
            lastHint=now;
            String status=switch(stage){
                case PROGRAM -> "操作台写入  "+Math.min(5,1+seq/3)+" / 5";
                case ARM -> "等待输入稳定";
                case RUN -> "板钟  "+edges+" / "+steps+"   ·   /well pause 停钟";
                default -> "等待灯阵稳定";
            };
            player.sendOverlayMessage(Component.literal(status));
        }
        if(stage==Stage.PROGRAM){
            if(t>=timer)program();
        }else if(stage==Stage.ARM){
            if(t<timer)return;
            if(steps==0){finish();return;}
            if(clock() || lever(keys.get(8)) || lever(run))
                throw new IllegalStateException("clock controls changed during preparation");
            initial=read();high=false;
            switchTo(run,true);
            stage=Stage.RUN;
        }else if(stage==Stage.RUN){
            boolean state=clock();
            if(!lever(run) || lever(keys.get(8)))throw new IllegalStateException("clock controls changed");
            if(state && !high){
                if(edges!=0 && t-timer!=period)throw new IllegalStateException("unexpected board period");
                edges++;timer=t;lastRise=t;
                if(testing && part==4 && edges==(roundEdges==94?12:25))send("pause");
            }
            if(next && edges>0 && t-timer==delay && !read().equals(initial))stopping=true;
            if(!state && high && (edges>=steps || stopping)){
                // Let each high phase complete. Do not truncate the final pulse.
                switchTo(run,false);timer=t+wait+period;stage=Stage.DRAIN;
            }
            high=state;
        }else if(stage==Stage.DRAIN){
            if(clock())throw new IllegalStateException("unrequested edge after stop");
            if(t>=timer)finish();
        }
    }
    private void finish(){
        if(clock() || lever(keys.get(8)) || lever(run))throw new IllegalStateException("unparked after job");
        server.tickRateManager().stopSprinting(player.createCommandSourceStack());
        spentNs+=System.nanoTime()-jobStart;
        stage=Stage.IDLE;timer=t+12;
        tell(steps==0?"已写入并复位。输入 /well next 查看首帧。":"已停钟，完成 "+edges+" 个板钟上升沿。");
    }
    private void send(String command){
        server.getCommands().performPrefixedCommand(player.createCommandSourceStack(),"well "+command);
    }
    private void verify(String expected) {
        String output=read();
        if(!output.equals(expected))throw new IllegalStateException("lamp readback "+output+" expected "+expected);
        checks.add(output);
    }
    private void smoke() throws IOException {
        if(loop){
            if(part++==0){
                send("play FC F3");
                if(stage!=Stage.PROGRAM)throw new IllegalStateException("missing programmer");
                return;
            }
            observations.close();
            if(observed!=roundEdges-1 || edges!=roundEdges-1 || observations.checkError())
                throw new IllegalStateException("incomplete programmed loop");
            verify("f0c");
            writeStatus("PASS","full programmed loop");
            done=true;
            return;
        }
        switch(part++){
            case 0 -> {
                send("view");send("zoom");send("desk");
                send("edit");
                for(int i=0;i<16;i++)send("cell "+i);
                if(editA!=0x0c || editB!=0x03 || moves!=0)throw new IllegalStateException("editor touched hardware or mapped the wrong pixel");
                for(int i=8;i<16;i++)send("cell "+i);
                if(editA!=0xfc || editB!=0xf3)throw new IllegalStateException("editor generated wrong program");
                send("rate 200");
                if(rate!=200)throw new IllegalStateException("rate did not change");
                send("rate "+cap);
                send("mirror left");
                if(!lever(keys.get(1)) || !lever(keys.get(2)) || lever(keys.get(3)))
                    throw new IllegalStateException("mirror command failed");
                send("mirror off");
                for(int i=0;i<8;i++)if(lever(keys.get(i)))throw new IllegalStateException("stuck program switch");
                send(String.format(Locale.ROOT,"program %02X %02X",editA,editB));
            }
            case 1 -> {if(!read().equals("0"))throw new IllegalStateException("reset did not clear");send("next");}
            case 2 -> {verify("f0c");send(roundEdges==94?"step 1":"step 18");}
            case 3 -> {verify("f0c00");send("play F3 FC");}
            case 4 -> {
                verify("f03");
                if(edges!=(roundEdges==94?12:25))throw new IllegalStateException("wrong stop count "+edges);
                writeStatus("PASS","program, next, step, play and pause verified");
                done=true;
                return;
            }
            default -> throw new IllegalStateException("invalid check sequence");
        }
        if(stage==Stage.IDLE)throw new IllegalStateException("command was not executed");
    }
    private void writeStatus(String result,String detail) throws IOException {
        JsonObject status=new JsonObject();
        status.addProperty("status",result);
        status.addProperty("detail",detail);
        status.addProperty("checks",checks.size());
        if(loop){
            status.add("program_inputs",new Gson().toJsonTree(words));
            status.addProperty("samples",observed);
            status.addProperty("world_sha256",cfg.get("archive").getAsString());
        }
        status.addProperty("tick",t);
        status.addProperty("switches_written",moves);
        status.addProperty("peak_rate_limit",cap);
        status.addProperty("active_wall_seconds",spentNs/1e9);
        status.addProperty("server_thread_cpu_seconds",spentCpu/1e9);
        status.add("outputs",new Gson().toJsonTree(checks));
        if(result.equals("PASS")){
            status.addProperty("running",lever(run));
            status.addProperty("clock",clock());
        }
        Files.writeString(Path.of("play-status.json"),status.toString()+"\n");
    }
    private void fail(Exception failure) {
        Stage previous=stage;stage=Stage.FAILED;
        failure.printStackTrace();
        if(player!=null && previous!=Stage.IDLE){
            try{
                switchTo(run,false);switchTo(keys.get(8),false);
                server.tickRateManager().stopSprinting(player.createCommandSourceStack());
            }catch(Exception ignored){}
        }
        try{
            if(player!=null)tell("操作已中止，请关闭副本重新启动。"+failure.getMessage());
            Files.writeString(Path.of("failure.txt"),failure.toString()+"\n");
            writeStatus("FAIL",failure.toString());
        }catch(IOException ignored){}
        if(testing)done=true;
    }
}
