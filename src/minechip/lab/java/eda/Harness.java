package eda;

import com.google.gson.JsonObject;
import java.io.*;
import java.nio.file.*;
import java.util.*;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.entity.BarrelBlockEntity;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;

/** Optional V2 rig. All mutation happens on the server thread. The native
 * scheduler, tick lengths, block placement events and lever API stay intact. */
final class Harness {
    private enum Phase { LOADING, INSTALL, SETTLE, DRIVE, SAMPLE, AUTO, READBACK, FINISHED, FAILED }
    private final LabPlan plan;
    private final AutoClock osc;
    private final PrintWriter samples, states, timing, initial, events;
    private final PrintWriter romLog;
    private int romWrites;
    private final Map<BlockPos,String> names=new HashMap<>();
    private volatile boolean done;
    private boolean closing;
    private Phase phase=Phase.LOADING;
    private int t,streak,start,nextBlock,index=-1,errors,pending=-1;
    private long baseline;
    private int barrierIndex;
    private boolean assembling;
    private long placementTime;
    private ServerLevel level;

    private static PrintWriter csv(String file,String header) throws IOException {
        PrintWriter out=new PrintWriter(Files.newBufferedWriter(Path.of(file)));
        out.println(header);
        out.flush();
        return out;
    }

    static void start() {
        try {
            new Harness().attach();
        } catch(Throwable e) {
            failure(e);
            throw new IllegalStateException("EDA initialization failed, see failure.txt",e);
        }
    }

    private Harness() throws Exception {
        Meter.init();
        plan=new LabPlan();
        samples=csv("samples.csv","tick,inputs,expected,observed,cell_power_hex,status");
        states=csv("states.csv","vector,tick,inputs,clock,expected_q,observed_q,status,q_checked");
        timing=csv("timing.csv","vector,start_tick,sample_tick,elapsed_gt,quiet_gt,pending_ticks,changes,status");
        initial=csv("initial.csv","tick,inputs,clock,observed,observed_q,settled_gt,quiet_gt,pending_ticks,status");
        events=csv("events.csv","tick,vector,kind,detail");
        romLog=plan.rom==null?null:csv("rom.csv","tick,vector,kind,levels,changed_cells,slots");
        if(plan.clock!=null)names.put(plan.clock,"clock");
        for(int i=0;i<plan.states.size();i++)names.put(plan.states.get(i),"Q"+i);
        for(int i=0;i<plan.watches.size();i++)
            if(names.putIfAbsent(plan.watches.get(i),"W"+i)!=null)
                throw new IllegalArgumentException("duplicate watched device");
        osc=plan.osc==null?null:new AutoClock(plan.osc);
        status("RUNNING","start");
    }

    private void attach() {
        ServerTickEvents.START_SERVER_TICK.register(s->Meter.serverTick(t+1));
        ServerTickEvents.END_SERVER_TICK.register(s->{
            if(done || s.getPlayerList().getPlayers().isEmpty())return;
            try {
                ++t;
                if(level==null)level=s.overworld();
                step(s);
            } catch(Throwable e) {
                abort(e);
            }
        });
        ClientTickEvents.END_CLIENT_TICK.register(m->{
            if(!done || closing)return;
            closing=true;
            // Leave through the ordinary save screen while the integrated
            // server can still service its stop request. Closing the window
            // first can disconnect the last player and race the server exit.
            // All meters and evidence streams are already closed at this cut.
            if(m.hasSingleplayerServer())m.disconnectWithSavingScreen();
            m.stop();
        });
        // A rare vanilla integrated-server shutdown race can leave the render
        // thread parked in halt() after the server has already disappeared.
        // Mark that trial failed and let the caller run it in a fresh JVM.
        ServerLifecycleEvents.SERVER_STOPPED.register(s->{
            if(!done)return;
            Thread.ofPlatform().daemon(true).name("EDA client teardown").start(()->{
                try {
                    Thread.sleep(30000L);
                    if(s.getRunningThread().isAlive())return;
                    for(var thread:Thread.getAllStackTraces().entrySet()) {
                        if(!thread.getKey().getName().equals("Render thread"))continue;
                        for(var frame:thread.getValue()) {
                            if(frame.getMethodName().equals("halt") &&
                                    frame.getClassName().endsWith(".IntegratedServer")) {
                                Files.writeString(Path.of("teardown-stall.txt"),"IntegratedServer.halt after server exit");
                                Runtime.getRuntime().halt(75);
                            }
                        }
                    }
                } catch(Exception e) {failure(e);}
            });
        });
        // Also cover asynchronous launches without PowerShell -WaitForExit.
        Thread.ofPlatform().daemon(true).name("EDA isolated trial timeout").start(()->{
            try {
                Thread.sleep(1000L*plan.timeoutSeconds);
                if(done)return;
                failure(new IOException("lab timeout at GT "+t+" in "+phase+", vector "+index));
                done=true;
                // The client will normally ask the integrated server to save
                // and stop. An unreachable client tick must not strand a JVM.
                Thread.sleep(30000);
                Runtime.getRuntime().halt(74);
            } catch(InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });
    }

    private void event(int tick,String kind,String detail) {
        events.println(tick+","+index+","+kind+",\""+detail.replace("\"","\"\"")+"\"");
    }

    private void signalChanged(int tick,BlockPos p,BlockState value) {
        String name=names.get(p);
        if(name!=null)event(tick,name,p.toShortString()+" "+value);
        if(osc!=null)osc.changed(tick,p,value);
    }

    private static void failure(Throwable e) {
        e.printStackTrace();
        try(var out=Files.newBufferedWriter(Path.of("failure.txt"),StandardOpenOption.CREATE,StandardOpenOption.APPEND)) {
            e.printStackTrace(new PrintWriter(out));
        } catch(IOException ignored){}
    }

    private void status(String result,String detail) throws IOException {
        JsonObject j=new JsonObject();
        j.addProperty("status",result);
        j.addProperty("phase",phase.name());
        j.addProperty("detail",detail);
        j.addProperty("tick",t);
        j.addProperty("vector",index);
        j.addProperty("total_vectors",osc==null?plan.cases.size():plan.osc.edges.size());
        if(plan.rom!=null) {
            j.addProperty("rom_blind",true);
            j.addProperty("rom_writes",romWrites);
            j.addProperty("rom_cells",plan.rom.cells.size());
        }
        if(osc!=null)osc.summary(j);
        j.addProperty("errors",errors);
        j.addProperty("fast",plan.fast);
        j.addProperty("dynamic",plan.dynamic);
        j.addProperty("reload",plan.reload);
        j.addProperty("build_only",plan.buildOnly);
        j.addProperty("chunks",plan.chunkCount());
        j.addProperty("added_tickets",plan.acquiredCount());
        j.addProperty("keep_chunks",plan.keep);
        j.addProperty("commands_placed",nextBlock);
        if(plan.assembly!=null)j.addProperty("assembly",plan.assembly);
        j.addProperty("inspected_positions",plan.readback.size());
        j.addProperty("palette_size",plan.palette.size());
        j.addProperty("quiet_ticks",plan.quiet);
        j.addProperty("min_ticks",plan.minTicks);
        j.addProperty("max_ticks",plan.maxTicks);
        j.addProperty("settle_ticks",plan.settleTicks);
        j.addProperty("q_bits",plan.states.size());
        Path tmp=Path.of("status.tmp"),dest=Path.of("status.json");
        Files.writeString(tmp,j+"\n");
        // Windows readers, including the status monitor, can briefly deny
        // delete sharing. Retry the same snapshot between ticks. No GT is
        // advanced and a permanent I/O failure still fails the trial.
        for(int attempt=0;;attempt++) {
            try {
                try {
                    Files.move(tmp,dest,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
                } catch(AtomicMoveNotSupportedException e) {
                    Files.move(tmp,dest,StandardCopyOption.REPLACE_EXISTING);
                }
                break;
            } catch(AccessDeniedException e) {
                if(attempt>=15)throw e;
                java.util.concurrent.locks.LockSupport.parkNanos(Math.min(50,1L<<attempt)*1_000_000L);
            }
        }
        events.flush();
    }

    private void step(MinecraftServer server) throws Exception {
        switch(phase) {
            case LOADING -> {
                if(t<plan.warmup)return;
                boolean loaded=plan.loadStep(level);
                streak=loaded?streak+1:0;
                if(t-plan.warmup>=plan.loadTimeout)
                    throw new IllegalStateException("chunk loading timed out: "+plan.waiting);
                if(streak<plan.readyTicks) {
                    if((t-plan.warmup)%100==0)status("RUNNING",plan.waiting);
                    return;
                }
                event(t,"READY",plan.chunkCount()+" chunks at BLOCK_TICKING");
                Meter.observe(level,t,names.isEmpty()?null:this::signalChanged);
                long ticks=(long)(plan.cases.size()+2)*(plan.maxTicks+2L)+
                    3L*plan.settleTicks+plan.commands.size()+1000;
                if(osc!=null)ticks+=plan.osc.budget();
                server.tickRateManager().requestGameToSprint((int)Math.min(Integer.MAX_VALUE,ticks));
                if(plan.reload)settle("RELOAD");
                else if(plan.assembly!=null) {
                    baseline=Meter.epoch();
                    event(t,"ASSEMBLE",plan.assembly);
                    plan.assemble(server,level);
                    settle("ASSEMBLY");
                } else install(server);
            }
            case INSTALL -> install(server);
            case SETTLE -> {
                if(!ready(plan.settleTicks,true))return;
                event(t,"SETTLED","elapsed="+(t-start)+", quiet="+quiet()+", writes="+(Meter.epoch()-baseline));
                if(!plan.reload && barrierIndex<plan.barriers.size()) {
                    ++barrierIndex;
                    install(server);
                    return;
                }
                String a=inputs(),o=outputs(),q=bits(plan.states);
                boolean ok=plan.initialQ!=null
                    ? a.chars().allMatch(c->c=='0') && q.equals(plan.initialQ)
                    : !plan.requireZero || a.chars().allMatch(c->c=='0') && q.indexOf('1')<0;
                initial.println(t+","+a+","+clock()+","+o+","+q+","+(t-start)+","+quiet()+","+pending+","+(ok?"PASS":"FAIL"));
                initial.flush();
                if(!ok)throw new IllegalStateException("unexpected initial inputs="+a+" or registered state="+q);
                if(plan.rom!=null)romSample("startup",0);
                Meter.profile(level,plan);
                if(plan.buildOnly)finish();
                else if(osc!=null){phase=Phase.AUTO;osc.prepare();}
                else {phase=Phase.DRIVE;status("RUNNING","ready to drive");}
            }
            case AUTO -> {osc.tick();Meter.oscillatorSample();}
            case DRIVE -> drive(server);
            case SAMPLE -> {
                if(plan.bursts.containsKey(index))pulseInputs(server);
                Meter.endTick();
                if(!ready(plan.maxTicks,false))return;
                Meter.finish(index);
                var v=plan.cases.get(index);
                String a=inputs(),o=outputs(),q=bits(plan.states);
                boolean qok=v.state().isEmpty()||v.state().equals(q);
                // Blank expected output in observation mode. PASS covers the
                // physical I/O protocol only. The separate verifier checks all outputs.
                boolean outputsOk=plan.rom==null && !plan.levelTrace ? o.equals(v.expected()) : v.expected().isEmpty();
                String result=(a.equals(v.drive())&&outputsOk&&qok)?"PASS":"FAIL";
                if(plan.rom!=null && !plan.rom.timed)romSample("settled",0);
                states.println(index+","+t+","+a+","+clock()+","+v.state()+","+q+","+result+","+(!v.state().isEmpty()));
                String probes=Probe.read(level,plan.probes);
                if(probes.indexOf('?')>=0)throw new IllegalStateException("missing internal probe at vector "+index);
                samples.println(t+","+a+","+v.expected()+","+o+","+probes+","+result);
                interval(result);
                event(t,"SAMPLE",result+" elapsed="+(t-start)+" quiet="+quiet());
                samples.flush();states.flush();timing.flush();events.flush();
                if(!result.equals("PASS")) {
                    ++errors;
                    if(plan.failFast)throw new IllegalStateException("vector "+index+" mismatch: inputs="+a+
                        " wanted="+v.drive()+", outputs="+o+" wanted="+v.expected()+", Q="+q+" wanted="+v.state());
                }
                if(index+1==plan.cases.size())finish();
                else {
                    phase=Phase.DRIVE;
                    if(index%32==0)status("RUNNING","sampling");
                }
            }
            case READBACK,FINISHED,FAILED -> {}
        }
    }

    private void install(MinecraftServer server) throws Exception {
        phase=Phase.INSTALL;
        if(!plan.loadStep(level))throw new IllegalStateException("lost active chunk during build: "+plan.waiting);
        int target=barrierIndex<plan.barriers.size()?plan.barriers.get(barrierIndex):plan.commands.size();
        int end=plan.blocksPerTick==0?target:nextBlock+Math.min(target-nextBlock,plan.blocksPerTick);
        // Optional batching must not allow scheduled signal changes in a
        // half-built bank. Hold vanilla world time between server callbacks,
        // then resume it before the settle window. Synchronous neighbor shapes
        // still run normally inside each placement, exactly as for /setblock.
        if(!assembling && end<target) {
            placementTime=level.getGameTime();
            server.tickRateManager().setFrozen(true);
            assembling=true;
            event(t,"PAUSE_INSTALL","world GT="+placementTime);
        }
        if(assembling && level.getGameTime()!=placementTime)
            throw new IllegalStateException("game time advanced during a split installation");
        if(nextBlock==0 || plan.barriers.contains(nextBlock)) {
            baseline=Meter.epoch();
            status("RUNNING","placing commands through "+target);
            event(t,"INSTALL","from "+nextBlock+" to "+target);
        }
        plan.install(server,level,nextBlock,end);
        nextBlock=end;
        if(end>=target) {
            if(assembling) {
                server.tickRateManager().setFrozen(false);
                assembling=false;
                event(t,"RESUME_INSTALL","world GT="+level.getGameTime());
            }
            settle(barrierIndex>0?"AFTER_SETTLE":"BEFORE_SETTLE");
        }
    }

    private void settle(String name) throws IOException {
        start=t;pending=-1;phase=Phase.SETTLE;
        event(t,"WAIT",name);
        status("RUNNING",name);
    }

    private int quiet() {
        return t-Math.max(start,Meter.lastChangeTick());
    }

    private void interval(String result) {
        timing.println(index+","+start+","+t+","+(t-start)+","+quiet()+","+pending+","+
            (Meter.epoch()-baseline)+","+result);
    }

    private boolean ready(int limit,boolean startup) {
        int elapsed=t-start;
        boolean due=elapsed>=plan.minTicks && quiet()>=plan.quiet;
        if(!plan.dynamic)due=due && elapsed>=(startup?plan.period:plan.period-1);
        if(due || elapsed>=limit) {
            if(!plan.loadStep(level))throw new IllegalStateException("lost ticking region: "+plan.waiting);
            pending=plan.pending();
            if(due && pending==0)return true;
        }
        if(elapsed>=limit) {
            interval("TIMEOUT");
            throw new IllegalStateException("not settled within "+limit+" GT in "+phase+
                ", vector "+index+", quiet="+quiet()+" GT, required="+plan.quiet+
                ", pending block ticks="+pending+", changes="+(Meter.epoch()-baseline));
        }
        return false;
    }

    // Operate only the same declared input levers as drive(). Neither the
    // oscillator feedback nor the receiver state may be written by a trial.
    private void pulseInputs(MinecraftServer server) {
        int elapsed=t-start;
        for(var burst:plan.bursts.get(index)) {
            if(elapsed!=burst.begin()&&elapsed!=burst.end())continue;
            boolean parked=plan.cases.get(index).drive().charAt(burst.pin())=='1';
            boolean high=parked^(elapsed==burst.begin());
            var p=plan.inputs.get(burst.pin());
            var state=level.getBlockState(p);
            if(!state.is(Blocks.LEVER)||state.getValue(BlockStateProperties.POWERED)==high)
                throw new IllegalStateException("input lever missing or out of phase at "+p);
            ((LeverBlock)state.getBlock()).pull(state,level,p,server.getPlayerList().getPlayers().getFirst());
            event(t,"PULSE",burst.pin()+" "+(high?"1":"0"));
        }
    }

    private void drive(MinecraftServer server) throws IOException {
        ++index;
        if(!plan.loadStep(level))throw new IllegalStateException("lost ticking region: "+plan.waiting);
        phase=Phase.SAMPLE;
        start=t;baseline=Meter.epoch();pending=-1;
        var player=server.getPlayerList().getPlayers().getFirst();
        String drive=plan.cases.get(index).drive();
        event(t,"DRIVE",drive);
        Meter.begin(level,t);
        if(plan.rom!=null && plan.rom.program && plan.rom.writes.containsKey(index))
            programRom(server,plan.rom.writes.get(index));
        for(int j=0;j<plan.inputs.size();j++) {
            BlockPos pos=plan.inputs.get(j);
            BlockState st=level.getBlockState(pos);
            if(plan.barrels.contains(pos)) {
                setBarrel(pos,Character.digit(drive.charAt(j),16));
                continue;
            }
            if(!st.is(Blocks.LEVER))throw new IllegalStateException("expected lever at "+pos.toShortString()+" got "+st);
            if(st.getValue(BlockStateProperties.POWERED)!=(drive.charAt(j)=='1'))
                ((LeverBlock)st.getBlock()).pull(st,level,pos,player);
        }
        Meter.endTick();
    }

    /** No expected outputs are provided. Read full storage only outside
     * the timed read workload. The programming and cold runs also retain
     * one physical inventory read after every settled vector. */
    private String romSample(String kind,int changed) {
        var data=new StringBuilder(plan.rom.cells.size());
        var slots=new StringBuilder();
        for(BlockPos p:plan.rom.cells) {
            if(plan.rom.cellBits==4) {
                var b=barrel(p);
                if(b.getContainerSize()!=27)throw new IllegalStateException("unexpected ROM container");
                int strength=AbstractContainerMenu.getRedstoneSignalFromContainer(b);
                data.append(Integer.toHexString(strength));
                for(int i=0;i<27;i++) {
                    var item=b.getItem(i);
                    int count=item.isEmpty()?0:item.getCount();
                    if(count<0 || count>64 || (count>0 && !item.is(Items.STONE)))
                        throw new IllegalStateException("foreign ROM stack at "+p);
                    slots.append(Character.forDigit(count>>4,16)).append(Character.forDigit(count&15,16));
                }
            } else {
                var st=level.getBlockState(p);
                if(!st.is(Blocks.LEVER))throw new IllegalStateException("missing ROM switch at "+p);
                data.append(st.getValue(BlockStateProperties.POWERED)?'1':'0');
            }
        }
        romLog.println(t+","+index+","+kind+","+data+","+changed+","+slots);
        if(romLog.checkError())throw new IllegalStateException("ROM observation failed");
        return data.toString();
    }

    private void programRom(MinecraftServer server,String payload) {
        if(plan.reload || plan.rom==null || !plan.rom.program || !inputs().equals("00000")
                || !payload.equals(plan.rom.writes.get(index)))
            throw new IllegalStateException("unarmed or unlocked ROM write");
        String old=romSample("before",0);
        int changed=0;
        for(int i=0;i<payload.length();i++) {
            if(payload.charAt(i)==old.charAt(i))continue;
            var p=plan.rom.cells.get(i);
            if(plan.rom.cellBits==4)setBarrel(p,Character.digit(payload.charAt(i),16));
            else {
                var st=level.getBlockState(p);
                if(!st.is(Blocks.LEVER))throw new IllegalStateException("missing ROM switch at "+p);
                ((LeverBlock)st.getBlock()).pull(st,level,p,server.getPlayerList().getPlayers().getFirst());
            }
            ++changed;
        }
        ++romWrites;
        if(!romSample("written",changed).equals(payload))
            throw new IllegalStateException("ROM storage readback mismatch");
    }

    private BarrelBlockEntity barrel(BlockPos p) {
        if(!level.getBlockState(p).is(Blocks.BARREL) ||
           !(level.getBlockEntity(p) instanceof BarrelBlockEntity b))
            throw new IllegalStateException("expected input barrel at "+p.toShortString());
        return b;
    }

    // Change only the inventory at a declared input. Read back the vanilla
    // signal, never set a comparator, lamp, clock or internal state directly.
    private void setBarrel(BlockPos p,int value) {
        var b=barrel(p);
        if(AbstractContainerMenu.getRedstoneSignalFromContainer(b)==value)return;
        int slots=b.getContainerSize();
        int total=value==0 ? 0 : value==15 ? slots*64 : 1+(value-1)*slots*64/14;
        for(int i=0;i<slots;i++) {
            int count=Math.min(64,total);
            b.setItem(i,count==0 ? ItemStack.EMPTY : new ItemStack(Items.STONE,count));
            total-=count;
        }
        b.setChanged();
        level.updateNeighbourForOutputSignal(p,Blocks.BARREL);
        if(AbstractContainerMenu.getRedstoneSignalFromContainer(b)!=value)
            throw new IllegalStateException("uncalibrated barrel at "+p.toShortString());
    }

    private String outputs() {
        if(!plan.hexOutputs)return bits(plan.outputs);
        for(var p:plan.outputs)
            if(!level.getBlockState(p).is(Blocks.COMPARATOR) ||
                !(level.getBlockEntity(p) instanceof ComparatorBlockEntity))
                throw new IllegalStateException("invalid analog output at "+p.toShortString());
        return Probe.read(level,plan.outputs);
    }

    private String inputs() {
        StringBuilder out=new StringBuilder(plan.inputs.size());
        for(BlockPos p:plan.inputs) {
            if(plan.barrels.contains(p)) {
                out.append(Integer.toHexString(AbstractContainerMenu.getRedstoneSignalFromContainer(barrel(p))));
                continue;
            }
            var st=level.getBlockState(p);
            if(!st.is(Blocks.LEVER))throw new IllegalStateException("missing lever at "+p.toShortString());
            out.append(st.getValue(BlockStateProperties.POWERED)?'1':'0');
        }
        return out.toString();
    }

    private String clock() {
        return plan.clock==null?"":bits(List.of(plan.clock));
    }

    private String bits(List<BlockPos> positions) {
        var out=new StringBuilder(positions.size());
        for(BlockPos p:positions) {
            BlockState st=level.getBlockState(p);
            if(st.isAir())throw new IllegalStateException("missing sampled block at "+p.toShortString());
            boolean on;
            if(st.hasProperty(BlockStateProperties.LIT))
                on=st.getValue(BlockStateProperties.LIT); // Copper bulbs store Q in lit, not powered.
            else if(st.is(Blocks.COMPARATOR) && level.getBlockEntity(p) instanceof ComparatorBlockEntity b)
                on=b.getOutputSignal()!=0;
            else if(st.hasProperty(BlockStateProperties.POWERED))on=st.getValue(BlockStateProperties.POWERED);
            else if(st.hasProperty(BlockStateProperties.POWER))on=st.getValue(BlockStateProperties.POWER)>0;
            else on=level.getBestNeighborSignal(p)>0;
            out.append(on?'1':'0');
        }
        return out.toString();
    }

    private void finish() throws IOException {
        phase=Phase.READBACK;
        status("RUNNING","reading block states");
        if(plan.rom!=null) {
            if(romWrites!=plan.rom.writes.size())throw new IOException("missing ROM action");
            romSample("final",0);
        }
        plan.dump(level);
        if(errors>0)throw new IllegalStateException(errors+" failed vectors");
        if(osc!=null)osc.verify();
        event(t,"COMPLETE",plan.buildOnly?"initial state":"all vectors");
        for(var writer:List.of(samples,states,timing,initial,events))
            if(writer.checkError())throw new IOException("failed writing a lab CSV");
        plan.release(level,true);
        phase=Phase.FINISHED;
        status("PASS","complete");
        close();
    }

    private void abort(Throwable e) {
        try {
            if(osc!=null)osc.failed(e);
            if(assembling && level!=null)level.getServer().tickRateManager().setFrozen(false);
            if(Meter.active())Meter.finish(index);
            failure(e);
            event(t,"FAIL",phase+" "+e);
            if(level!=null)plan.release(level,false);
            phase=Phase.FAILED;
            status("FAIL",e.toString());
        } catch(Throwable logError) {
            failure(logError);
        } finally {
            close();
        }
    }

    private void close() {
        if(osc!=null)osc.close();
        samples.close();states.close();timing.close();initial.close();events.close();
        if(romLog!=null)romLog.close();
        Meter.close();
        done=true;
    }

    /** Live clock qualification. The only writes are pulls on the explicitly
     * declared external switches. Paired locks, pulse sources and locally
     * gated writes can all be observed on the same physical root cycle. */
    private final class AutoClock {
        enum Stage { RESET_SETUP, RESET_HIGH, RESET_LOW, DATA, RUN, DRAIN, HOLD }
        final LabPlan.Oscillator spec;
        final PrintWriter trace,phaseLog,pulseLog,gateLog,hold;
        final PrintWriter reads;
        final List<BlockPos> addressBus=new ArrayList<>(), dataBus=new ArrayList<>();
        final ArrayList<Wave> waves=new ArrayList<>();
        final HashMap<BlockPos,Integer> monitors=new HashMap<>();
        final List<BlockPos> taps=new ArrayList<>();
        final List<GateWatch> gates=new ArrayList<>();
        final int[] cursor,rawAt;
        final boolean[] locked,raw;
        Stage stage;
        String segment="run",glitch;
        int launched,completed,finishedWaves,finishedPulses,holdStart,holdLength,held,segmentStart;
        int periodMin=Integer.MAX_VALUE,periodMax,spreadMax,pairMax;
        int gatedWaves,gateSkew;
        long gatedOpenings,gatedChanges;
        boolean previousRoot,watch;
        Cycle cycle;
        PulseWave pulse;

        final class Cycle {
            final int id, rise, period, low;
            final String part;
            int fall=-1,sample=-1;
            String row;
            boolean emitted,gatesDone;
            Cycle(Cycle preceding) {
                id=launched++; rise=t; part=segment;
                period=preceding==null?-1:t-preceding.rise;
                low=preceding==null?-1:t-preceding.fall;
            }
        }

        final class Wave {
            final Cycle owner;
            final int origin=t;
            final boolean rise;
            final int[] arrival=new int[taps.size()];
            int seen;
            boolean emitted;
            Wave(Cycle c,boolean high) {owner=c;rise=high;Arrays.fill(arrival,-1);}
            void record(String result) {
                if(emitted)return;
                for(int k=0;k<spec.locks.size();k++) {
                    int m=arrival[2*k],s=arrival[2*k+1];
                    int delta=m>=0&&s>=0?s-m:0;
                    pairMax=Math.max(pairMax,Math.abs(delta));
                    String name=spec.locks.get(k).name().replace('"','_');
                    phaseLog.println(owner.id+","+owner.part+","+(rise?"rise":"fall")+","+origin+","+k+
                        ",\""+name+"\","+number(m)+","+number(s)+","+number(m-origin)+","+number(s-origin)+","+
                        (m<0||s<0?"":Integer.toString(delta))+","+(m<0?"":bit(rise))+","+(s<0?"":bit(!rise))+","+result);
                }
                phaseLog.flush();emitted=true;
            }
            void complete() {
                int min=Integer.MAX_VALUE,max=-1;
                for(int at:arrival){min=Math.min(at,min);max=Math.max(at,max);}
                spreadMax=Math.max(spreadMax,max-min);
                boolean ok=max-min<=spec.maxSkew&&(!spec.mixed||min==origin+spec.capture);
                record(ok?"PASS":"FAIL");
                if(!ok)throw new IllegalStateException("lock delays "+(min-origin)+".."+(max-origin)+" GT at edge "+owner.id);
                ++finishedWaves;
            }
        }

        /** The bank clock is a one-shot, so one root rise owns exactly one
         * rise and one fall at each source. No root fall starts a new pulse. */
        final class PulseWave {
            final Cycle owner;
            final int[] begins=new int[spec.pulses.size()],ends=new int[spec.pulses.size()];
            int count;
            boolean emitted;
            PulseWave(Cycle cycle) {
                owner=cycle;
                Arrays.fill(begins,-1);Arrays.fill(ends,-1);
            }
            void record(String result) {
                if(emitted)return;
                for(int i=0;i<spec.pulses.size();i++) {
                    var pin=spec.pulses.get(i);
                    int a=begins[i],b=ends[i];
                    String name=pin.name().replace("\"","\"\"");
                    pulseLog.println(owner.id+","+owner.part+","+owner.rise+","+i+",\""+name+"\","+
                        number(a)+","+number(b)+","+number(a-owner.rise)+","+
                        (a<0||b<0?"":Integer.toString(b-a))+","+pin.delay()+","+pin.width()+","+result);
                }
                pulseLog.flush();emitted=true;
            }
            void observe(int i,boolean high) {
                var pin=spec.pulses.get(i);
                if(ends[i]>=0) {
                    if(high)throw new IllegalStateException("extra pulse "+pin.name()+" on edge "+owner.id+" at GT "+t);
                    return;
                }
                boolean opening=begins[i]<0;
                int elapsed=t-owner.rise;
                int due=pin.delay()+(opening?0:pin.width());
                if(high==opening) {
                    if(opening)begins[i]=t;else ends[i]=t;
                    if(elapsed==due) {
                        if(!opening)++count;
                        return;
                    }
                } else if(elapsed<due)return;
                throw new IllegalStateException("pulse "+pin.name()+" at "+pin.pos().toShortString()+
                    " edge "+owner.id+" expected "+(opening?"rise":"fall")+" at GT "+
                    (owner.rise+due)+", observed lit="+high+" at GT "+t);
            }
        }

        /** A quiet word has no opening, even on a busy cycle. Capture the
         * LOCKED bit on the stored repeater, or POWERED on both the primary
         * bulb and its subtractor. Separately record the actual stored bit.
         * No expected-enable stream is supplied to the Java observer. */
        final class GateWatch {
            final LabPlan.GatePin pin;
            final String quoted;
            boolean active,signal,before,value;
            int opened,closed,changed,gateOn,gateOff;
            GateWatch(LabPlan.GatePin pin) {
                this.pin=pin;
                quoted="\""+pin.name().replace("\"","\"\"")+"\"";
            }
            boolean active(BlockState st) {
                return pin.copper()?st.getValue(BlockStateProperties.POWERED):!st.getValue(BlockStateProperties.LOCKED);
            }
            boolean stored(BlockState st) {
                return st.getValue(pin.copper()?BlockStateProperties.LIT:BlockStateProperties.POWERED);
            }
            boolean valid(BlockState st) {
                return st.is(pin.copper()?Blocks.COPPER_BULB.waxed().unaffected():Blocks.REPEATER);
            }
            void read(boolean initialize) {
                var st=level.getBlockState(pin.q());
                if(!valid(st))throw new IllegalStateException("missing gated storage "+pin.name());
                if(initialize)value=stored(st);
                if(active(st)!=active||stored(st)!=value)
                    throw new IllegalStateException("unobserved storage transition "+pin.name()+" at GT "+t);
                if(pin.copper()) {
                    var gate=level.getBlockState(pin.gate());
                    if(!gate.is(Blocks.COMPARATOR)||gate.getValue(BlockStateProperties.POWERED)!=signal||
                            signal!=active||!(level.getBlockEntity(pin.gate()) instanceof ComparatorBlockEntity cmp)||
                            cmp.getOutputSignal()!=(active?15:0))
                        throw new IllegalStateException("toggle driver differs from bulb power "+pin.name()+" at GT "+t);
                }
            }
            void begin() {
                read(false);
                if(active)throw new IllegalStateException("gate already open "+pin.name()+" at GT "+t);
                before=value;
                opened=closed=changed=gateOn=gateOff=-1;
            }
            void fault(int gt,String reason) {
                if(glitch==null)glitch=reason+" "+pin.name()+" at GT "+gt;
            }
            void observe(int gt,BlockPos pos,BlockState st) {
                boolean driver=pos.equals(pin.gate());
                if(!(driver?st.is(Blocks.COMPARATOR):valid(st))) {
                    fault(gt,"gated element replaced");return;
                }
                boolean on=driver?st.getValue(BlockStateProperties.POWERED):active(st);
                boolean level=driver?value:stored(st);
                boolean edge=on!=(driver?signal:active);
                if(!edge&&level==value)return;
                if(cycle==null||cycle.gatesDone) {
                    fault(gt,"gated transition outside a cycle");return;
                }
                int start=cycle.rise+spec.capture;
                if(edge) {
                    int first=driver?gateOn:opened,last=driver?gateOff:closed;
                    if(on)gateSkew=Math.max(gateSkew,Math.abs(gt-start));
                    if(gt!=start+(on?0:spec.width)||last>=0||on!=(first<0)) {
                        fault(gt,"missing, extra or displaced gate edge");return;
                    }
                    if(driver) {
                        signal=on;
                        if(on)gateOn=gt;else gateOff=gt;
                    } else {
                        active=on;
                        if(on)opened=gt;else closed=gt;
                    }
                }
                if(level!=value) {
                    if(changed>=0||gt!=start+(pin.copper()?0:2)) {
                        fault(gt,"repeated or displaced Q update");return;
                    }
                    value=level;
                    changed=gt;
                }
            }
            void finishWindow() {
                read(false);
                if(active||(opened<0)!=(closed<0)||(changed>=0&&opened<0)||
                        (pin.copper()&&(gateOn!=opened||gateOff!=closed||(opened>=0)!=(before!=value))))
                    throw new IllegalStateException("invalid or unclosed write "+pin.name()+" at GT "+t);
                if(opened>=0)++gatedOpenings;
                if(changed>=0)++gatedChanges;
            }
            void record(String result) {
                gateLog.println(cycle.id+","+cycle.part+","+cycle.rise+","+pin.bit()+","+quoted+","+
                    number(opened)+","+number(closed)+","+number(opened-cycle.rise)+","+
                    (closed<0||opened<0?"":Integer.toString(closed-opened))+","+
                    bit(before)+","+bit(value)+","+number(changed)+","+result);
            }
        }

        AutoClock(LabPlan.Oscillator config) throws IOException {
            spec=config;
            Path pins=Path.of("program-rom.json");
            if(Files.isRegularFile(pins)) {
                var rom=com.google.gson.JsonParser.parseString(Files.readString(pins)).getAsJsonObject();
                if(!rom.get("format").getAsString().equals("minechip/program-rom-1"))
                    throw new IOException("unsupported instruction tap manifest");
                loadBus(rom,"address_probes",rom.getAsJsonArray("address_z").size(),addressBus);
                loadBus(rom,"data_probes",rom.getAsJsonArray("data_z").size(),dataBus);
                reads=csv("rom-reads.csv","edge,sample_gt,address,word");
            } else reads=null;
            trace=csv("run-trace.csv","edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,inputs,expected_q,observed_q,expected,observed,status");
            phaseLog=spec.aperture?null:
                csv("clock-skew.csv","edge,segment,phase,root_gt,bit,name,master_gt,slave_gt,master_delay_gt,slave_delay_gt,skew_gt,master_locked,slave_locked,status");
            pulseLog=spec.pulses.isEmpty()?null:
                csv("bank-pulses.csv","edge,segment,root_gt,bank,name,rise_gt,fall_gt,delay_gt,width_gt,expected_delay_gt,expected_width_gt,status");
            gateLog=spec.mixed?
                csv("gated-windows.csv","edge,segment,root_gt,bit,name,open_gt,close_gt,delay_gt,width_gt,before,after,change_gt,status"):null;
            hold=csv("clock-hold.csv","tick,elapsed_gt,run,clock,root,observed_q,observed,status");
            names.put(spec.run,"RUN"); names.put(spec.root,"ROOT");
            for(var pair:spec.locks) {
                taps.add(pair.master());taps.add(pair.slave());
                names.put(pair.master(),pair.name()+".master");
                names.put(pair.slave(),pair.name()+".slave");
            }
            cursor=new int[taps.size()];locked=new boolean[taps.size()];
            rawAt=new int[taps.size()+spec.pulses.size()+1];raw=new boolean[rawAt.length];
            monitors.put(spec.root,0);
            for(int i=0;i<taps.size();i++)monitors.put(taps.get(i),i+1);
            for(int i=0;i<spec.pulses.size();i++) {
                var pin=spec.pulses.get(i);
                monitors.put(pin.pos(),taps.size()+1+i);
                names.put(pin.pos(),"PULSE."+pin.name());
            }
            for(var pin:spec.gated) {
                int channel=~gates.size();
                gates.add(new GateWatch(pin));
                monitors.put(pin.q(),channel);
                if(pin.copper()) {
                    monitors.put(pin.gate(),channel);
                    names.put(pin.gate(),"GATE."+pin.name());
                }
            }
        }

        void loadBus(JsonObject rom,String key,int width,List<BlockPos> bus) throws IOException {
            for(var item:rom.getAsJsonArray(key)){
                var xyz=item.getAsJsonArray();
                if(xyz.size()!=3)throw new IOException("invalid ROM probe coordinate");
                bus.add(new BlockPos(xyz.get(0).getAsInt(),xyz.get(1).getAsInt(),xyz.get(2).getAsInt()));
            }
            if(width<1 || new HashSet<>(bus).size()!=width || bus.size()!=width)throw new IOException("invalid "+key);
        }
        java.math.BigInteger busValue(List<BlockPos> bus) {
            var value=java.math.BigInteger.ZERO;
            for(int i=0;i<bus.size();i++)if(repeater(bus.get(i),false))value=value.setBit(i);
            return value;
        }
        String number(int value) {return value<0?"":Integer.toString(value);}
        String bit(boolean value){return value?"1":"0";}
        boolean repeater(BlockPos p,boolean senseLock) {
            var st=level.getBlockState(p);
            if(!st.is(Blocks.REPEATER))throw new IllegalStateException("expected a repeater at "+p.toShortString()+" got "+st);
            return st.getValue(senseLock?BlockStateProperties.LOCKED:BlockStateProperties.POWERED);
        }
        boolean torch(BlockPos p) {
            var st=level.getBlockState(p);
            if(!st.is(Blocks.REDSTONE_TORCH)&&!st.is(Blocks.REDSTONE_WALL_TORCH))
                throw new IllegalStateException("expected a redstone torch at "+p.toShortString()+" got "+st);
            return st.getValue(BlockStateProperties.LIT);
        }
        boolean lever(BlockPos p) {
            var st=level.getBlockState(p);
            if(!st.is(Blocks.LEVER))throw new IllegalStateException("expected an input lever at "+p.toShortString()+" got "+st);
            return st.getValue(BlockStateProperties.POWERED);
        }
        void pull(BlockPos p,boolean high) {
            if(!p.equals(spec.run)&&!plan.inputs.contains(p))
                throw new IllegalStateException("refusing to write non-input "+p);
            if(lever(p)==high)return;
            var st=level.getBlockState(p);
            ((LeverBlock)st.getBlock()).pull(st,level,p,level.getServer().getPlayerList().getPlayers().getFirst());
            if(lever(p)!=high)throw new IllegalStateException("switch did not move at "+p);
        }
        void changed(int tick,BlockPos p,BlockState st) {
            if(!watch)return;
            Integer channel=monitors.get(p);
            if(channel==null)return;
            if(channel<0) {
                gates.get(~channel).observe(tick,p,st);
                return;
            }
            boolean sensePulse=channel>taps.size();
            if(sensePulse?(!st.is(Blocks.REDSTONE_TORCH)&&!st.is(Blocks.REDSTONE_WALL_TORCH)):!st.is(Blocks.REPEATER)){
                glitch="clock element removed at "+p;return;
            }
            boolean next=st.getValue(channel==0?BlockStateProperties.POWERED:
                sensePulse?BlockStateProperties.LIT:BlockStateProperties.LOCKED);
            if(raw[channel]!=next) {
                if(rawAt[channel]==tick)glitch="two clock transitions in a single GT at "+p+" GT "+tick;
                raw[channel]=next;rawAt[channel]=tick;
            }
        }
        void summary(JsonObject out) {
            out.addProperty("osc",true);
            out.addProperty("osc_stage",stage==null?"LOADING":stage.name());
            out.addProperty("root_rises",launched);
            out.addProperty("qualified_edges",completed);
            out.addProperty("lock_waves",finishedWaves);
            if(spec.aperture||spec.mixed) {
                out.addProperty("mode",spec.mixed?"mixed":"aperture");
                out.addProperty("pulse_sources",spec.pulses.size());
                out.addProperty("pulse_waves",finishedPulses);
                out.addProperty("qualified_pulses",(long)finishedPulses*spec.pulses.size());
            }
            if(spec.mixed) {
                out.addProperty("gated_bits",gates.size());
                out.addProperty("gated_waves",gatedWaves);
                out.addProperty("gated_openings",gatedOpenings);
                out.addProperty("gated_changes",gatedChanges);
                out.addProperty("max_gate_skew_gt",gateSkew);
            }
            if(periodMax>0) {
                out.addProperty("min_period_gt",periodMin);
                out.addProperty("max_period_gt",periodMax);
            }
            out.addProperty("max_lock_spread_gt",spreadMax);
            out.addProperty("max_pair_skew_gt",pairMax);
            out.addProperty("paused_hold_gt",held);
        }
        void stage(Stage next) {
            stage=next;start=t;pending=-1;baseline=Meter.epoch();
            event(t,"AUTOCLOCK",next.toString());
        }
        void prepare() throws IOException {
            if(lever(spec.run)||lever(plan.clock)||repeater(spec.root,false))
                throw new IllegalStateException("automatic trial must start with RUN, manual CLK and clock root low");
            for(int i=0;i<plan.inputs.size();i++) {
                var p=plan.inputs.get(i);
                pull(p,p.equals(spec.reset)||spec.data.charAt(i)=='1');
            }
            stage(spec.reset==null?Stage.DATA:Stage.RESET_SETUP);
            status("RUNNING","manual setup");
        }
        void assertLocks(boolean high) {
            for(var pin:spec.pulses)if(torch(pin.pos()))
                throw new IllegalStateException("pulse source not idle at "+pin.pos().toShortString());
            for(var gate:gates)gate.read(!watch);
            for(int i=0;i<taps.size();i++) {
                boolean actual=repeater(taps.get(i),true),expected=(i%2==0)==high;
                if(actual!=expected)throw new IllegalStateException("bad "+(i%2==0?"master":"slave")+
                    " phase at "+taps.get(i).toShortString()+", locked="+actual+", expected="+expected);
            }
        }
        void setup() throws IOException {
            if(!ready(Math.max(plan.settleTicks,spec.maxPeriod),true))return;
            if(lever(spec.run))throw new IllegalStateException("RUN active during reset");
            switch(stage) {
                case RESET_SETUP -> {
                    assertLocks(false);
                    pull(plan.clock,true);
                    stage(Stage.RESET_HIGH);
                }
                case RESET_HIGH -> {
                    assertLocks(true);
                    if(!bits(plan.states).equals(spec.resetQ))
                        throw new IllegalStateException("synchronous reset Q="+bits(plan.states)+" wanted="+spec.resetQ);
                    pull(plan.clock,false);
                    stage(Stage.RESET_LOW);
                }
                case RESET_LOW -> {
                    assertLocks(false);
                    pull(spec.reset,false);
                    stage(Stage.DATA);
                }
                case DATA -> {
                    if(spec.reset!=null&&!bits(plan.states).equals(spec.resetQ))
                        throw new IllegalStateException("Q changed on reset release");
                    launch();
                }
                default -> throw new IllegalStateException("invalid setup stage "+stage);
            }
        }
        void launch() throws IOException {
            if(!inputs().equals(spec.data)||lever(spec.run)||repeater(spec.root,false))
                throw new IllegalStateException("unexpected control level before RUN");
            assertLocks(false);
            previousRoot=false;
            Arrays.fill(raw,false);
            pulse=null;
            for(int i=0;i<taps.size();i++)locked[i]=raw[i+1]=i%2==1;
            watch=true;segmentStart=t;
            stage(Stage.RUN);
            Meter.begin(level,t);
            pull(spec.run,true);
            Meter.endTick();
            status("RUNNING","oscillator "+segment);
        }
        void rise() {
            if(stage!=Stage.RUN||!lever(spec.run))throw new IllegalStateException("extra clock edge after RUN was disabled");
            if(cycle!=null&&!cycle.emitted)throw new IllegalStateException(
                "new root rise before a full previous sample, reduce sampleDelay or slow clock");
            if(launched>=spec.edges.size())throw new IllegalStateException("unexpected extra root rise");
            cycle=new Cycle(cycle);
            index=cycle.id;
            if(cycle.period>=0) {
                periodMin=Math.min(periodMin,cycle.period);periodMax=Math.max(periodMax,cycle.period);
                if(cycle.period<spec.minPeriod||cycle.period>spec.maxPeriod||cycle.low<spec.minLow)
                    throw new IllegalStateException("edge "+index+" period="+cycle.period+" low="+cycle.low+" GT outside bounds");
            }
            if(!spec.pulses.isEmpty())pulse=new PulseWave(cycle);
            if(!taps.isEmpty())waves.add(new Wave(cycle,true));
            for(var gate:gates)gate.begin();
            event(t,"ROOT_RISE",segment);
        }
        void fall() {
            if(stage!=Stage.RUN||cycle==null||cycle.fall>=0)
                throw new IllegalStateException("unexpected clock fall");
            cycle.fall=t;
            if(!taps.isEmpty())waves.add(new Wave(cycle,false));
            event(t,"ROOT_FALL",segment);
            if(t-cycle.rise<spec.minHigh)throw new IllegalStateException("high pulse too short at edge "+index);
            if(launched==spec.pauseAfter || launched==spec.edges.size()) {
                // Let the last high phase finish naturally. Only then inhibit the source.
                pull(spec.run,false);
                stage(Stage.DRAIN);
            }
        }
        void monitorPulses() {
            for(int i=0;i<spec.pulses.size();i++) {
                var p=spec.pulses.get(i).pos();
                boolean lit=torch(p);
                if(pulse!=null)pulse.observe(i,lit);
                else if(lit)throw new IllegalStateException("pulse before root rise at "+p+" GT "+t);
            }
            if(pulse!=null&&!pulse.emitted&&pulse.count==spec.pulses.size()) {
                pulse.record("PASS");
                ++finishedPulses;
            }
        }
        void monitorGates() {
            if(cycle==null||cycle.gatesDone)return;
            int age=t-cycle.rise-spec.capture;
            // The passive change listener covers every intervening GT, including
            // glitches shorter than an end-of-tick poll. Cross-check both ends
            // in the world so a missing callback cannot substitute for a write.
            if(age==0)for(var gate:gates)gate.read(false);
            if(age==spec.width) {
                for(var gate:gates)gate.finishWindow();
                for(var gate:gates)gate.record("PASS");
                gateLog.flush();
                cycle.gatesDone=true;
                ++gatedWaves;
            }
        }
        void monitorLocks() {
            for(int i=0;i<taps.size();i++) {
                boolean value=repeater(taps.get(i),true);
                if(value!=locked[i]) {
                    if(cursor[i]>=waves.size())throw new IllegalStateException("uncommanded lock change at "+taps.get(i));
                    Wave wave=waves.get(cursor[i]++);
                    if(value!=((i%2==0)==wave.rise)||t-wave.origin>spec.lockLimit)
                        throw new IllegalStateException("late or wrong lock polarity at "+taps.get(i)+" after root GT "+wave.origin);
                    locked[i]=value;
                    wave.arrival[i]=t;
                    if(++wave.seen==taps.size())wave.complete();
                }
                if(cursor[i]<waves.size() && t-waves.get(cursor[i]).origin>=spec.lockLimit)
                    throw new IllegalStateException("lock transition timed out for "+names.get(taps.get(i))+" at "+taps.get(i));
            }
        }
        void sample() {
            var expected=spec.edges.get(index);
            String q=bits(plan.states),out=bits(plan.outputs),data=inputs(),manual=clock();
            boolean ok=spec.data.equals(data)&&expected.q().equals(q)&&expected.out().equals(out);
            cycle.sample=t;
            if(reads!=null) {
                // Read physical repeaters. Neither program words nor expected data are loaded.
                reads.printf(Locale.ROOT,"%d,%d,%d,%0"+((dataBus.size()+3)/4)+"x%n",cycle.id,t,busValue(addressBus),busValue(dataBus));
                reads.flush();
            }
            cycle.row=t+","+bit(lever(spec.run))+","+manual+","+bit(previousRoot)+","+data+","+expected.q()+","+q+
                ","+expected.out()+","+out;
            String result=ok?"PASS":"FAIL";
            samples.println(t+","+data+","+expected.out()+","+out+","+Probe.read(level,plan.probes)+","+result);
            states.println(index+","+t+","+data+","+manual+","+expected.q()+","+q+","+result+",true");
            samples.flush();states.flush();
            if(!ok)throw new IllegalStateException("edge "+index+" from root GT "+cycle.rise+
                " sampled GT "+t+" Q="+q+" wanted="+expected.q()+" lamps="+out+" wanted="+expected.out());
        }
        void emit(String result) {
            if(cycle==null||cycle.emitted)return;
            String row=cycle.row;
            if(row==null)row=",,,,,,,,";
            trace.println(cycle.id+","+cycle.part+","+cycle.rise+","+number(cycle.fall)+","+number(cycle.period)+","+
                number(cycle.fall-cycle.rise)+","+number(cycle.low)+","+row+","+result);
            trace.flush();
            cycle.emitted=true;
            if(result.equals("PASS"))++completed;
        }
        void holdCheck() throws IOException {
            var expected=spec.edges.get(index);
            String q=bits(plan.states),out=bits(plan.outputs);
            boolean ok=!lever(spec.run)&&!lever(plan.clock)&&!previousRoot&&q.equals(expected.q())&&out.equals(expected.out());
            held=t-holdStart;
            hold.println(t+","+held+","+bit(lever(spec.run))+","+clock()+","+bit(previousRoot)+","+q+","+out+","+(ok?"PASS":"FAIL"));
            if(!ok)throw new IllegalStateException("clock or data changed during pause at GT "+t);
            if(held>=holdLength) {
                hold.flush();
                segment="resume";cycle=null;
                launch();
            }
        }
        void tick() throws IOException {
            if(stage==Stage.RESET_SETUP || stage==Stage.RESET_HIGH || stage==Stage.RESET_LOW || stage==Stage.DATA) {
                setup();return;
            }
            if(Meter.active())Meter.endTick();
            if(glitch!=null)throw new IllegalStateException(glitch);
            if(lever(plan.clock))throw new IllegalStateException("manual CLK active during automatic trial");
            if(lever(spec.run)!=(stage==Stage.RUN))throw new IllegalStateException("RUN changed unexpectedly");
            boolean root=repeater(spec.root,false);
            if(root!=previousRoot) {
                if(root)rise();else fall();
                previousRoot=root;
            }
            if(!spec.pulses.isEmpty())monitorPulses();
            if(!spec.aperture)monitorLocks();
            if(spec.mixed)monitorGates();
            if(stage==Stage.HOLD){holdCheck();return;}
            if(stage==Stage.RUN) {
                if(cycle==null && t-segmentStart>=spec.startupLimit)
                    throw new IllegalStateException("no rising edge after enabling RUN");
                if(cycle!=null && t-cycle.rise>=spec.maxPeriod)
                    throw new IllegalStateException("clock stalled or too slow after edge "+index);
            }
            if(cycle!=null && cycle.sample<0 && t-cycle.rise>=spec.sampleDelay)sample();
            if(cycle!=null && cycle.sample>=0 && cycle.fall>=0 && !cycle.emitted &&
                (spec.pulses.isEmpty() || finishedPulses==launched)&&(!spec.mixed||cycle.gatesDone)) {
                emit("PASS");
                if(!plan.loadStep(level))throw new IllegalStateException("lost active clock chunk "+plan.waiting);
                status("RUNNING","observed edge "+cycle.id);
            }
            if(stage==Stage.DRAIN) {
                int limit=Math.max(plan.settleTicks,Math.max(spec.sampleDelay,spec.lockLimit)+plan.minTicks+plan.quiet);
                if(!ready(limit,false))return;
                if(cycle==null||!cycle.emitted||finishedWaves!=waves.size()||
                        (!spec.pulses.isEmpty()&&finishedPulses!=launched)||
                        (spec.mixed&&gatedWaves!=launched)) {
                    if(t-start>=limit)throw new IllegalStateException("incomplete final clock wave");
                    return;
                }
                assertLocks(false);
                var last=spec.edges.get(index);
                if(!bits(plan.states).equals(last.q())||!bits(plan.outputs).equals(last.out()))
                    throw new IllegalStateException("Q or outputs changed after the last sample");
                Meter.finish(segment.equals("run")?0:1);
                if(launched==spec.pauseAfter) {
                    stage(Stage.HOLD);holdStart=t;
                    holdLength=Math.max(spec.pauseTicks,(periodMax+1)/2);
                    holdCheck();
                    status("RUNNING","checking pause");
                } else {
                    watch=false;
                    finish();
                }
            }
        }
        void verify() throws IOException {
            boolean complete=(spec.aperture||finishedWaves==2*completed)&&
                (spec.pulses.isEmpty()||finishedPulses==completed)&&(!spec.mixed||gatedWaves==completed);
            if(completed!=spec.edges.size()||!complete||held<holdLength||!segment.equals("resume"))
                throw new IllegalStateException("incomplete autonomous clock verification");
            if(trace.checkError()||hold.checkError()||(phaseLog!=null&&phaseLog.checkError())||
                    (pulseLog!=null&&pulseLog.checkError())||(gateLog!=null&&gateLog.checkError()))
                throw new IOException("clock CSV write failed");
        }
        void failed(Throwable e) {
            if(!watch && launched==0)return;
            ++errors;emit("FAIL");
            for(var wave:waves)if(!wave.emitted)wave.record("FAIL");
            if(pulse!=null&&!pulse.emitted)pulse.record("FAIL");
            if(cycle!=null&&!cycle.gatesDone)for(var gate:gates)gate.record("FAIL");
            event(t,"OSC_FAIL",e.toString());
        }
        void close(){
            trace.close();hold.close();
            if(phaseLog!=null)phaseLog.close();
            if(pulseLog!=null)pulseLog.close();
            if(gateLog!=null)gateLog.close();
            if(reads!=null)reads.close();
        }
    }
}
