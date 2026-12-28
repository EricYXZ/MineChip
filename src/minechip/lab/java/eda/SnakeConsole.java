package eda;

import com.google.gson.*;
import com.mojang.blaze3d.platform.InputConstants;
import java.io.IOException;
import java.io.PrintWriter;
import java.lang.management.ManagementFactory;
import java.lang.management.ThreadMXBean;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.commands.Commands;
import net.minecraft.commands.arguments.IntegerArgument;
import net.minecraft.core.BlockPos;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/**
 * A joystick and a passive set of probes for a private, prebuilt Snake board.
 * Only eight input levers and RUN are touched. Each new input is applied
 * while parked, after the last full high pulse and the readout have finished.
 * No firmware, game simulation, target state or reference trace is available.
 */
public final class SnakeConsole implements ClientModInitializer {
    private enum Phase { IDLE, ARM, RUN, DRAIN, FAILED }
    private record Burst(int count,int mask) {}
    private static final int RESET=1, PAUSE=2, DIRECTIONS=60, WRAP=64, SEED=128;
    private static final int[] HOTKEYS={
        InputConstants.KEY_UP,InputConstants.KEY_RIGHT,InputConstants.KEY_DOWN,InputConstants.KEY_LEFT,
        InputConstants.KEY_F6,InputConstants.KEY_F7,InputConstants.KEY_F8};
    private static final String[] SHORTCUTS={"up","right","down","left","toggle","step","reset"};
    private static final Set<String> CONFIG=Set.of("format","check","archive","rate","edges","segments",
            "switches","run","root","lamps","states","address","data","wait","period","delay");
    private final List<Burst> plan=new ArrayList<>();
    private KeyTrial keyTrial;
    /**
     * Isolated input-only regression. It sends key events to action(), never
     * writes a lever or touches the CPU. Timed events occur during HIGH so
     * the production controller must finish the pulse before any input change.
     * No events are sent to restart the first watchdog batch or to halt the
     * stalled board. Those transitions must happen in the interactive path.
     */
    private static final class KeyTrial {
        final List<String> sent=new ArrayList<>();
        private static final String[] KEYS={"wrap","toggle","down","blur","step","reset",
                "wrap","toggle","reset","up","toggle","toggle"};
        boolean finished(){return sent.size()==KEYS.length;}
        String poll(Phase phase,boolean high,int samples){
            if(finished())return null;
            int before=switch(sent.size()){case 2->263;case 3->277;case 11->459;default->-1;};
            if(before<0 ? phase!=Phase.IDLE : phase!=Phase.RUN || !high || samples!=before)
                return null;
            String command=KEYS[sent.size()];
            sent.add(samples+":"+command);
            return command;
        }
    }
    private final AtomicReference<String> key=new AtomicReference<>();
    private final ThreadMXBean mx=ManagementFactory.getThreadMXBean();
    private final boolean measure=mx.isCurrentThreadCpuTimeSupported() && mx.isThreadCpuTimeEnabled();
    private MinecraftServer server;
    private ServerLevel level;
    private ServerPlayer player;
    private Phase phase=Phase.IDLE;
    private BlockPos run,root;
    private List<BlockPos> switches,lamps,states,address,data;
    private PrintWriter raw,reads,bursts;
    private String archive,previousQ,previousLamps;
    private boolean testing,high,resetQueued,resetPulse;
    private volatile boolean done,ready;
    // Each sprint has a finite watchdog. An interactive run re-arms in
    // batches while the player is present, without imposing a game length.
    private static final int BATCH=256;
    private volatile boolean foreground=true;
    // Losing focus may pause the integrated server before it sees the client flag.
    // Preserve the event across the entire pause, even if focus returns first.
    private final AtomicBoolean focusLost=new AtomicBoolean();
    private boolean continuous;
    private int stalled;
    private int t,rate,cap,period,delay,wait,limit,pressed,remaining,target,active;
    private int arm,on,rise,fall,stop,park,timeout,first,count,samples,segments,transitions,moves;
    private int previousAddress,previousData,paceTick;
    private long startNs,paceNs,cpuNs,totalNs,totalCpu,lastHint;

    private static int num(JsonElement element) {
        return element.getAsBigDecimal().intValueExact();
    }
    private static BlockPos point(JsonElement element) {
        var xyz=element.getAsJsonArray();
        if(xyz.size()!=3 || num(xyz.get(1))< -64 || num(xyz.get(1))>319)
            throw new IllegalArgumentException("bad terminal coordinates");
        return new BlockPos(num(xyz.get(0)),num(xyz.get(1)),num(xyz.get(2)));
    }
    private static List<BlockPos> pins(JsonObject cfg,String name,int size){
        var pins=new ArrayList<BlockPos>();
        for(var xyz:cfg.getAsJsonArray(name))pins.add(point(xyz));
        if(size!=pins.size())throw new IllegalArgumentException("invalid port "+name);
        return List.copyOf(pins);
    }
    private static PrintWriter csv(String file,String header) throws IOException {
        var out=new PrintWriter(Files.newBufferedWriter(Path.of(file)),true);
        out.println(header);
        return out;
    }
    private void load() throws IOException {
        var cfg=JsonParser.parseString(Files.readString(Path.of("well.json"))).getAsJsonObject();
        if("minechip/snake-keys-1".equals(cfg.get("format").getAsString()))keyTrial=new KeyTrial();
        if(!cfg.keySet().equals(CONFIG) || (keyTrial==null && !"minechip/snake-console-1".equals(cfg.get("format").getAsString())))
            throw new IOException("unknown console configuration");
        testing=cfg.get("check").getAsBoolean();
        archive=cfg.get("archive").getAsString();
        run=point(cfg.get("run"));root=point(cfg.get("root"));
        switches=pins(cfg,"switches",9);lamps=pins(cfg,"lamps",256);
        address=pins(cfg,"address",6);data=pins(cfg,"data",32);
        int width=cfg.getAsJsonArray("states").size();
        if(width<lamps.size() || width>4096)throw new IOException("unsupported register count");
        states=pins(cfg,"states",width);
        var unique=new HashSet<>(Set.of(run,root));
        for(var list:List.of(switches,lamps,address,data,states))for(var p:list)
            if(!unique.add(p))throw new IOException("overlapping console pins");
        wait=num(cfg.get("wait"));period=num(cfg.get("period"));delay=num(cfg.get("delay"));
        rate=cap=num(cfg.get("rate"));limit=num(cfg.get("edges"));
        if(!archive.matches("[0-9a-f]{64}") || wait<32 || wait>20000 || period<32 || period>20000 ||
                period%2!=0 || delay<=period/2 || delay>=period || cap<200 || cap>2400)
            throw new IOException("invalid archive or timing bounds");
        int total=0;
        for(var entry:cfg.getAsJsonArray("segments")){
            var pair=entry.getAsJsonArray();
            int length=num(pair.get(0)),mask=num(pair.get(1));
            if(pair.size()!=2 || length<1 || length>4096 || mask<0 || mask>255 ||
                    Integer.bitCount(mask&DIRECTIONS)>1 || plan.size()>=256)
                throw new IOException("bad input segment");
            plan.add(new Burst(length,mask));
            total+=length;
        }
        if(keyTrial!=null){
            if(!testing || !plan.isEmpty() || limit!=460)throw new IOException("invalid keyboard test");
        }else if(total!=limit || limit>4096 || testing!=(limit!=0))throw new IOException("invalid sequence");
        raw=csv("raw-trace.csv","edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed");
        reads=csv("rom-reads.csv","edge,sample_gt,address,word");
        bursts=csv("segments.csv","segment,first_edge,count,inputs,arm_gt,run_gt,stop_gt,park_gt");
    }

    @Override public void onInitializeClient(){
        try{load();}catch(Exception e){throw new IllegalStateException("invalid Snake board",e);}
        if(!testing) CommandRegistrationCallback.EVENT.register((dispatcher,registry,env)->{
            var cmd=Commands.literal("snake").executes(c->action(c.getSource().getPlayer(),"help",0));
            for(String name:List.of("help","start","up","right","down","left","neutral",
                    "pause","resume","stop","step","reset","wrap","seed","rate")){
                var op=Commands.literal(name).executes(c->action(c.getSource().getPlayer(),name,0));
                if(name.equals("step") || name.equals("rate")){
                    boolean speed=name.equals("rate");
                    op.then(Commands.argument("value",IntegerArgument.integer(speed?200:1,speed?cap:256))
                        .executes(c->action(c.getSource().getPlayer(),name,IntegerArgument.getInteger(c,"value"))));
                }
                cmd.then(op);
            }
            dispatcher.register(cmd);
        });
        ServerTickEvents.END_SERVER_TICK.register(s->{
            if(done || phase==Phase.FAILED || s.getPlayerList().getPlayers().isEmpty())return;
            try{
                if(server==null){server=s;player=s.getPlayerList().getPlayers().getFirst();level=s.overworld();}
                if(server!=s || !s.isSingleplayer() || s.isPublished() ||
                   s.getPlayerList().getPlayers().size()!=1 || player!=s.getPlayerList().getPlayers().getFirst())
                    throw new IOException("local single-player copy required");
                tick();
            }catch(Exception e){fail(e);}
        });
        ClientTickEvents.END_CLIENT_TICK.register(c->{
            if(done){c.stop();return;}
            boolean focused=c.isWindowActive() && !c.isPaused();
            if(!testing && ready && foreground && !focused){
                focusLost.set(true);
                key.set(null);
            }
            foreground=focused;
            if(testing || !ready || !foreground || c.gui.screen()!=null){
                pressed=0;return;
            }
            int now=0;
            for(int i=0;i<HOTKEYS.length;i++)if(InputConstants.isKeyDown(HOTKEYS[i])){
                now|=1<<i;
                if((pressed&(1<<i))==0)key.set(SHORTCUTS[i]);
            }
            pressed=now;
        });
    }
    private void tell(String message){
        if(!testing)player.sendSystemMessage(Component.literal("贪吃蛇  ·  "+message));
    }
    private void help(){
        tell("F6 连续运行 / 暂停，方向键转向，F7 走一个板钟，F8 复位。切出游戏会停钟。");
        tell("/snake start   /snake pause   /snake resume   /snake stop   /snake reset");
        tell("/snake up | right | down | left | neutral    /snake step 14    /snake rate 200");
        tell("/snake wrap 切换穿墙，/snake seed 切换果实。转向会先停钟，等待拉杆信号稳定后续跑。");
    }
    private int action(ServerPlayer who,String command,int value){
        if((testing && keyTrial==null) || !ready || who!=player || done || phase==Phase.FAILED || server.isPublished())return 0;
        try{
            if(command.equals("help")){help();return 1;}
            if(command.equals("rate")){
                if(value!=0)rate=value;
                tell("快进上限 "+rate+" GT/s，本次可调至 "+cap+" GT/s");return 1;
            }
            if(phase==Phase.IDLE){
                if(lever(run) || lever(switches.get(8)) || clock() || server.tickRateManager().isSprinting()
                   || server.tickRateManager().isFrozen()){
                    tell("请关 RUN 和 STEP，结束其他快进或冻结，等原版信号稳定。");return 0;
                }
                target=inputMask() & ~RESET;
            }
            if(command.equals("toggle"))command=(continuous || remaining>0)?"pause":"resume";
            switch(command){
                case "up","right","down","left","neutral" -> {
                    int direction=switch(command){
                        case "up"->4;case "right"->8;case "down"->16;case "left"->32;default->0;
                    };
                    target=(target&~DIRECTIONS)|direction;
                    tell("方向 "+command+"，下次 CPU 读取摇杆时生效。");
                }
                case "wrap","seed" -> {
                    int option=command.equals("wrap")?WRAP:SEED;target^=option;
                    tell((option==WRAP?"穿墙":"备用果实")+((target&option)!=0?"已选中":"已关闭"));
                }
                case "pause","stop" -> {
                    continuous=false;remaining=0;resetQueued=false;
                    target=command.equals("pause")?target|PAUSE:target&~PAUSE;
                    tell("将在完整脉冲结束后停钟。");
                }
                case "reset" -> {continuous=false;target&=WRAP|SEED;remaining=0;resetQueued=true;}
                case "start","resume","step" -> {
                    if(resetPulse || resetQueued || continuous || remaining>0){tell("操作进行中，请先暂停。");return 0;}
                    target&=~PAUSE;
                    continuous=!command.equals("step");
                    stalled=0;
                    remaining=continuous?BATCH:Math.max(1,value);
                }
                default -> {return 0;}
            }
            if(phase==Phase.IDLE)next();
            return 1;
        }catch(Exception e){fail(e);return 0;}
    }
    private boolean read(BlockPos pos,Block kind){
        var state=level.getBlockState(pos);
        if(!state.is(kind))throw new IllegalStateException("wrong terminal at "+pos);
        return state.getValue(kind==Blocks.REDSTONE_LAMP?BlockStateProperties.LIT:BlockStateProperties.POWERED);
    }
    private boolean clock(){return read(root,Blocks.REPEATER);}
    private boolean lever(BlockPos p){return read(p,Blocks.LEVER);}
    private int inputMask(){
        int value=0;
        for(int i=0;i<8;i++)if(lever(switches.get(i)))value|=1<<i;
        return value;
    }
    private String bits(List<BlockPos> bus,Block kind){
        var value=new StringBuilder(bus.size());
        for(var p:bus)value.append(read(p,kind)?'1':'0');
        return value.toString();
    }
    private String registers(){
        var value=new StringBuilder(states.size());
        for(var p:states){
            var state=level.getBlockState(p);
            if(!(state.getBlock() instanceof CopperBulbBlock))
                throw new IllegalStateException("changed state terminal at "+p);
            value.append(state.getValue(BlockStateProperties.LIT)?'1':'0');
        }
        return value.toString();
    }
    private int number(List<BlockPos> bus){
        int n=0;
        for(int i=0;i<bus.size();i++)if(read(bus.get(i),Blocks.REPEATER))n|=1<<i;
        return n;
    }
    private void pull(BlockPos p,boolean want){
        if(!p.equals(run) && !switches.subList(0,8).contains(p))
            throw new IllegalArgumentException("not a joystick or RUN lever");
        if(lever(p)==want)return;
        var state=level.getBlockState(p);
        ((LeverBlock)state.getBlock()).pull(state,level,p,player);
        if(lever(p)!=want)throw new IllegalStateException("stuck input "+p);
        if(p.equals(run))transitions++;
        moves++;
    }
    private void inputs(int mask){
        if(lever(run) || lever(switches.get(8)) || clock())throw new IllegalStateException("unstable input window");
        for(int i=0;i<8;i++)pull(switches.get(i),(mask&(1<<i))!=0);
    }

    /** Cap the average rate of each short batch, without catching up after expensive ticks. */
    private void pace(){
        int n=t-paceTick;
        if(n<24)return;
        long cpu=measure?Math.max(0,mx.getCurrentThreadCpuTime()-cpuNs):0;
        long budget=Math.max(n*1_000_000_000L/rate,Math.min(cpu*2,120_000_000L));
        long left;
        while((left=budget-(System.nanoTime()-paceNs))>0 && !Thread.currentThread().isInterrupted())
            LockSupport.parkNanos(left);
        totalCpu+=cpu;paceTick=t;paceNs=System.nanoTime();
        if(measure)cpuNs=mx.getCurrentThreadCpuTime();
    }
    private void complete() throws IOException {
        if(samples!=limit || transitions!=2*segments || phase!=Phase.IDLE || clock() || lever(run))
            throw new IOException("incomplete sequence");
        for(var out:List.of(raw,reads,bursts)){
            if(out.checkError())throw new IOException("failed writing observation");
            out.close();
        }
        status("PASS","recorded physical levers, ROM, Q and lamps");
        done=true;
    }
    private void next() throws IOException{
        if(phase!=Phase.IDLE)throw new IllegalStateException("unexpected phase");
        if(testing && keyTrial==null){
            if(segments==plan.size()){
                complete();return;
            }
            var burst=plan.get(segments);
            remaining=burst.count();target=burst.mask();
        }
        if(resetQueued){
            resetPulse=true;resetQueued=false;remaining=1;
        }
        if(continuous && remaining==0)remaining=BATCH;
        if(remaining==0){
            inputs(target);
            status("IDLE","parked");
            return;
        }
        active=target|(resetPulse?RESET:0);
        inputs(active);
        arm=t;first=samples;count=0;high=false;rise=fall=-1;
        timeout=t+2*wait+(remaining+3)*period+128;
        startNs=paceNs=System.nanoTime();paceTick=t;
        if(measure)cpuNs=mx.getCurrentThreadCpuTime();
        phase=Phase.ARM;
        server.tickRateManager().requestGameToSprint(timeout-t+128);
    }
    private void finishSprint(){
        server.tickRateManager().stopSprinting(player.createCommandSourceStack());
        totalNs+=System.nanoTime()-startNs;
        phase=Phase.IDLE;
    }
    private void observe() throws IOException{
        if(fall!=rise+period/2)throw new IOException("missing full falling edge");
        String controls=bits(switches,Blocks.LEVER);
        if(inputMask()!=active || lever(switches.get(8)))throw new IOException("joystick changed while clocked");
        String q=registers(),lit=bits(lamps,Blocks.REDSTONE_LAMP);
        int pc=number(address),instruction=number(data);
        if(continuous){
            // A live CPU can go many edges between lamp writes. Park only
            // if every Q and both instruction buses have stopped changing.
            stalled=q.equals(previousQ) && lit.equals(previousLamps) && pc==previousAddress
                    && instruction==previousData ? stalled+1 : 0;
            if(stalled>=6){
                continuous=false;remaining=0;
                tell("电路状态已稳定，自动停钟。按 F8 复位，再按 F6 开始。");
            }
        }
        previousQ=q;previousLamps=lit;
        previousAddress=pc;previousData=instruction;
        raw.printf(Locale.ROOT,"%d,%d,%d,%d,%s,%s,%s%n",samples,rise,fall,t,controls,previousQ,previousLamps);
        reads.printf(Locale.ROOT,"%d,%d,%d,%08x%n",samples,t,previousAddress,previousData);
        samples++;
    }
    private void tick() throws IOException{
        t++;
        if(t<90)return;
        if(!ready){
            for(var bus:List.of(states,lamps,switches,address,data,List.of(run,root))){
                if(bus.stream().anyMatch(p->!level.hasChunkAt(p))){
                    if(t>5000)throw new IOException("missing board chunks");
                    return;
                }
            }
            if(clock() || lever(run) || lever(switches.get(8)) || inputMask()!=0)
                throw new IOException("world must start with all levers off");
            ready=true;
            if(testing && keyTrial==null)next();
            else{help();status("IDLE","ready");}
        }
        String command=key.getAndSet(null);
        boolean focused=testing || foreground;
        if(keyTrial!=null){
            if(keyTrial.finished() && phase==Phase.IDLE){
                if(inputMask()!=(target|PAUSE) || (target&PAUSE)==0)throw new IOException("not paused");
                complete();return;
            }
            if(samples>limit || t>5000+20*wait+(limit+40)*period)
                throw new IOException("keyboard trial did not stop");
            command=keyTrial.poll(phase,high,samples);
            if("blur".equals(command)){
                // Reproduce a lost-focus event already followed by focus regain.
                focusLost.set(true);
                command=null;
            }
        }
        boolean missedFocus=focusLost.getAndSet(false);
        if(!focused || missedFocus){
            if((continuous || remaining>0) && !resetPulse && !resetQueued)action(player,"pause",0);
        }else if(command!=null)action(player,command,0);
        if(phase==Phase.IDLE || phase==Phase.FAILED || done)return;
        if(t>timeout)throw new IOException("clock stopped or pulse missing");
        pace();
        long now=System.nanoTime();
        if(!testing && now-lastHint>900_000_000L){
            lastHint=now;
            String message=switch(phase){
                case ARM -> "等待输入稳定";case DRAIN -> "排空末次脉冲";
                default -> "板钟 "+samples+(continuous?"   ·   连续运行":"   ·   剩余 "+remaining+" 拍");
            };
            String display=previousLamps==null?"等待采样":"亮灯 "+previousLamps.chars().filter(bit->bit=='1').count();
            player.sendOverlayMessage(Component.literal(message+"    "+display+"    F6 停钟    ↑ ↓ ← → 转向"));
        }
        if(phase==Phase.ARM){
            if((!testing || keyTrial!=null) && !resetPulse && (remaining==0 || target!=active || resetQueued)){
                finishSprint();next();return;
            }
            if(t<arm+wait)return;
            if(clock() || lever(run) || lever(switches.get(8)) || inputMask()!=active)
                throw new IOException("clock or input edited during setup");
            if(samples==0){
                if(testing && registers().contains("1"))throw new IOException("nonzero initial state");
                Files.writeString(Path.of("initial-rom.csv"),String.format(Locale.ROOT,
                        "sample_gt,address,word%n%d,%d,%08x%n",t,number(address),number(data)));
            }
            pull(run,true);on=t;phase=Phase.RUN;
        }
        boolean state=clock();
        if(phase==Phase.RUN){
            if(!lever(run) || lever(switches.get(8)))throw new IOException("clock controls changed");
            if(state && !high){
                if(count>0 && (t-rise!=period || samples!=first+count))throw new IOException("bad board period");
                rise=t;count++;remaining=Math.max(0,remaining-1);
            }
            if(!state && high){
                fall=t;
                if(fall-rise!=period/2)throw new IOException("incomplete clock pulse");
                if(remaining==0 || target!=active || resetQueued){
                    pull(run,false);
                    stop=t;park=t+period+wait;phase=Phase.DRAIN;
                }
            }
        }else if(state || lever(run))throw new IOException("extra clock after RUN was disabled");
        high=state;
        if(count>0 && samples<first+count && t-rise==delay)observe();
        if(phase==Phase.DRAIN && t>=park){
            if(samples!=first+count || inputMask()!=active || lever(switches.get(8))
                || !registers().equals(previousQ) || !bits(lamps,Blocks.REDSTONE_LAMP).equals(previousLamps)
                || number(address)!=previousAddress || number(data)!=previousData)
                throw new IOException("parked state changed after observation");
            bursts.printf(Locale.ROOT,"%d,%d,%d,%s,%d,%d,%d,%d%n",
                    segments,first,count,bits(switches,Blocks.LEVER),arm,on,stop,t);
            segments++;finishSprint();
            if(!testing && !continuous && remaining==0 && !resetQueued)tell(resetPulse?"已复位，按 F6 开始":"板钟已停止，F6 继续。");
            resetPulse=false;
            next();
        }
    }
    private void status(String value,String detail) throws IOException {
        var out=new JsonObject();
        out.addProperty("status",value);out.addProperty("detail",detail);
        out.addProperty("archive_sha256",archive);out.addProperty("tick",t);
        out.addProperty("samples",samples);out.addProperty("segments",segments);
        out.addProperty("lamp_count",lamps.size());
        out.addProperty("switches_written",moves);out.addProperty("run_transitions",transitions);
        out.addProperty("peak_rate_limit",cap);out.addProperty("active_wall_seconds",totalNs/1e9);
        if(keyTrial!=null)out.add("key_events",new Gson().toJsonTree(keyTrial.sent));
        if(measure)out.addProperty("server_thread_cpu_seconds",totalCpu/1e9);
        if(!value.equals("FAIL")){
            out.addProperty("clock",clock());out.addProperty("running",lever(run));
        }
        Files.writeString(Path.of("play-status.json"),out+"\n");
    }
    private void fail(Exception e){
        boolean ours=phase!=Phase.IDLE && phase!=Phase.FAILED;
        phase=Phase.FAILED;ready=false;
        e.printStackTrace();
        try{
            if(ours && player!=null){
                if(lever(run))pull(run,false);
                server.tickRateManager().stopSprinting(player.createCommandSourceStack());
            }
        }catch(Exception ignored){}
        try{
            if(player!=null)tell("已中止，请关闭此副本。"+e.getMessage());
            Files.writeString(Path.of("failure.txt"),e+"\n");status("FAIL",e.toString());
        }catch(IOException ignored){}
        if(testing)done=true;
    }
}
