package eda;

import java.io.*;
import java.nio.file.*;
import java.lang.management.*;
import java.util.*;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.server.level.ServerLevel;

/** Passive server-side counters. Never cancel, redirect or schedule a game update. */
public final class Meter {
    /** Optional V2 stabilization monitor, independent of per-vector metrics. */
    @FunctionalInterface public interface Change {
        void accept(int at,BlockPos p,BlockState state);
    }
    private static ServerLevel monitor;
    private static Change listener;
    private static int latest;
    private static long epoch;

    public static void observe(ServerLevel w,int at,Change onChange) {
        monitor=w;listener=onChange;latest=at;tick=at;epoch=0;
    }
    public static int lastChangeTick(){return latest;}
    public static long epoch(){return epoch;}
    public static boolean active(){return level!=null;}
    private static final ThreadMXBean cpu = ManagementFactory.getThreadMXBean();
    private static ServerLevel level;
    private static int x0=Integer.MAX_VALUE,y0=x0,z0=x0,x1=Integer.MIN_VALUE,y1=x1,z1=x1;
    private static int tick,begin,last,writes,dust,repeaters,comparators,torches,rails,observers,bulbs;
    private static long neighbors,wireNeighbors,totalCpu,started,peak,prev;
    private static PrintWriter csv;
    private static PrintWriter events;
    private static Sprint sprint;
    private static Levels levels;
    private static int entityChanges;
    private static int minX,maxX,minZ,maxZ;

    public static void init() throws IOException {
        if(Files.exists(Path.of("watch.txt"))){
            var bounds=Files.readString(Path.of("watch.txt")).trim().split(" ");
            minX=Integer.parseInt(bounds[0]); maxX=Integer.parseInt(bounds[1]);
            minZ=Integer.parseInt(bounds[2]); maxZ=Integer.parseInt(bounds[3]);
            events=new PrintWriter(Files.newBufferedWriter(Path.of("events.txt")),true);
        }
        csv = new PrintWriter(Files.newBufferedWriter(Path.of("activity.csv")),true);
        csv.println("vector,until_last_change_gt,changes,dust_changes,repeater_changes,comparator_changes,torch_changes,rail_changes,observer_changes,bulb_changes,neighbor_calls,dust_neighbor_calls,max_changes_per_gt,server_cpu_ns");
    }
    public static void include(BlockPos p) {
        x0=Math.min(x0,p.getX()-2); y0=Math.min(y0,p.getY()-2); z0=Math.min(z0,p.getZ()-2);
        x1=Math.max(x1,p.getX()+2); y1=Math.max(y1,p.getY()+2); z1=Math.max(z1,p.getZ()+2);
    }
    private static boolean inside(BlockPos p) {
        return p.getX()>=x0 && p.getX()<=x1 && p.getY()>=y0 && p.getY()<=y1 && p.getZ()>=z0 && p.getZ()<=z1;
    }
    /** Independent wall-clock trace. Keeping timestamps at START_SERVER_TICK
     * permits measuring real sustained throughput, including vanilla overhead,
     * separately from the in-tick work used to calibrate relative costs. */
    private static final class Sprint {
        final PrintWriter trace;
        final int chunks,entities,limit;
        final String mode;
        final long origin=System.nanoTime();
        long start,n0,wn0;
        int c0,r0,d0,b0,segment=-1,rows;
        Sprint(ServerLevel w,LabPlan plan) throws IOException {
            trace=new PrintWriter(new BufferedWriter(Files.newBufferedWriter(Path.of("wallclock.csv")),131072));
            trace.println("gt,segment,mode,start_ns,tick_ns,chunks,block_entities,changes,neighbor_calls,rail_changes,dust_changes,dust_neighbor_calls,block_entity_changes");
            chunks=plan.chunkCount();
            entities=(int)plan.readback.stream().filter(p->w.getBlockState(p).hasBlockEntity()).count();
            mode=plan.osc==null?"vectors":"oscillator";
            limit=plan.osc==null?plan.vectorSprintLimit:plan.osc.sprintLimit;
        }
        void snapshot() {
            c0=writes;r0=rails;d0=dust;b0=entityChanges;
            n0=neighbors;wn0=wireNeighbors;
        }
        void record() {
            // Limit this optional sidecar for very large signoff campaigns.
            if(rows++>=limit||start==0)return;
            long elapsed=System.nanoTime()-start;
            trace.println(tick+","+segment+","+mode+","+(start-origin)+","+elapsed+","+chunks+","+entities+","+
                (writes-c0)+","+(neighbors-n0)+","+(rails-r0)+","+(dust-d0)+","+(wireNeighbors-wn0)+","+(entityChanges-b0));
        }
    }
    /** Non-scoring trace. Comparators may change magnitude without changing
     * block state. Read the already installed entities at the end of each GT.
     * An unchanged frame still has its own row. Bit 4 denotes repeater LOCKED. */
    private static final class Levels {
        final ServerLevel world;
        final Map<BlockPos,Integer> groups=new HashMap<>();
        final long[] calls;
        final BlockPos[] points;
        final ComparatorBlockEntity[] sensors;
        final int[] previous;
        final PrintWriter log;
        final int limit;
        int rows;

        Levels(ServerLevel w,LabPlan plan) throws IOException {
            world=w;
            limit=plan.vectorSprintLimit;
            var spec=plan.config.getAsJsonObject("levelTrace");
            if(!spec.keySet().equals(Set.of("format","mode","sections","probeCount")) ||
                    !spec.get("format").getAsString().equals("minechip/level-trace-1") ||
                    !Set.of("cold","observe").contains(spec.get("mode").getAsString()) ||
                    (plan.reload && spec.get("mode").getAsString().equals("observe")))
                throw new IOException("unknown level trace contract");
            var installed=new HashSet<>(plan.readback);
            var areas=spec.getAsJsonArray("sections");
            if(areas.size()<1 || areas.size()>256)throw new IOException("invalid trace sections");
            calls=new long[areas.size()+1];
            for(int j=0;j<areas.size();j++)for(var element:areas.get(j).getAsJsonArray()) {
                var xyz=element.getAsJsonArray();
                if(xyz.size()!=3)throw new IOException("invalid section contact");
                int[] value=new int[3];
                for(int k=0;k<3;k++)value[k]=xyz.get(k).getAsBigDecimal().intValueExact();
                var p=new BlockPos(value[0],value[1],value[2]);
                if(!installed.contains(p) || groups.putIfAbsent(p,j+1)!=null)
                    throw new IOException("duplicate or nonphysical section contact");
            }
            points=plan.probes.toArray(BlockPos[]::new);
            if(points.length==0 || points.length!=spec.get("probeCount").getAsBigDecimal().intValueExact()
                    || new HashSet<>(plan.probes).size()!=points.length || !installed.containsAll(plan.probes)
                    || !new HashSet<>(plan.watches).containsAll(installed))
                throw new IOException("passive trace requires full physical coverage");
            sensors=new ComparatorBlockEntity[points.length];
            previous=new int[points.length];
            Arrays.fill(previous,-1);
            for(int i=0;i<points.length;i++) {
                var p=points[i];
                var state=w.getBlockState(p);
                if(state.is(Blocks.COMPARATOR) && w.getBlockEntity(p) instanceof ComparatorBlockEntity sensor)
                    sensors[i]=sensor;
                else if(!state.is(Blocks.REPEATER))throw new IOException("invalid level probe at "+p);
            }
            log=new PrintWriter(new BufferedWriter(Files.newBufferedWriter(Path.of("levels.csv")),131072));
            log.println("gt,vector,delta,calls");
            record(-1);
        }

        void record(int vector) {
            if(vector>=0 && ++rows>limit)throw new IllegalStateException("incomplete level trace");
            var delta=new StringBuilder();
            for(int i=0;i<points.length;i++) {
                int value;
                if(sensors[i]!=null) {
                    if(sensors[i].isRemoved())throw new IllegalStateException("replaced comparator");
                    value=sensors[i].getOutputSignal();
                    if(value<0 || value>15)throw new IllegalStateException("invalid comparator output");
                } else {
                    var state=world.getBlockState(points[i]);
                    if(!state.is(Blocks.REPEATER))throw new IllegalStateException("replaced repeater");
                    value=(state.getValue(BlockStateProperties.POWERED)?15:0)
                        | (state.getValue(BlockStateProperties.LOCKED)?16:0);
                }
                if(previous[i]!=value) {
                    if(!delta.isEmpty())delta.append(' ');
                    delta.append(i).append('=').append(Integer.toHexString(value));
                    previous[i]=value;
                }
            }
            var totals=new StringBuilder();
            for(int i=0;i<calls.length;i++) {
                if(i>0)totals.append(' ');
                totals.append(calls[i]);
                calls[i]=0;
            }
            log.println(tick+","+vector+","+delta+","+totals);
            if((rows&1023)==0 && log.checkError())throw new IllegalStateException("level trace I/O");
        }
    }

    public static void profile(ServerLevel w,LabPlan plan) {
        if(plan.buildOnly||sprint!=null)return;
        try {sprint=new Sprint(w,plan);}
        catch(IOException e){System.err.println("Optional wallclock trace unavailable: "+e.getMessage());}
        if(plan.levelTrace) {
            if(sprint==null)throw new IllegalStateException("missing GT counter");
            try {levels=new Levels(w,plan);}
            catch(IOException e){throw new UncheckedIOException(e);}
        }
    }

    public static void begin(ServerLevel w,int t) {
        tick=begin=t; last=-1;
        writes=dust=repeaters=comparators=torches=rails=observers=bulbs=0;
        neighbors=wireNeighbors=peak=prev=totalCpu=0;
        entityChanges=0;
        if(sprint!=null){++sprint.segment;sprint.snapshot();}
        level=w;
        started=cpu.getCurrentThreadCpuTime();
    }
    public static void serverTick(int t) {
        tick=t;
        if(sprint!=null){sprint.start=System.nanoTime();sprint.snapshot();}
        if(level!=null)started=cpu.getCurrentThreadCpuTime();
    }
    public static void endTick() {
        if(level==null)return;
        totalCpu+=cpu.getCurrentThreadCpuTime()-started;
        peak=Math.max(peak,writes-prev);prev=writes;
        if(sprint!=null&&sprint.mode.equals("vectors"))sprint.record();
        if(levels!=null)levels.record(sprint.segment);
    }
    // Automatic trials can pull RUN low after endTick() while processing
    // a falling root. Include that change without altering activity.csv.
    public static void oscillatorSample() {
        if(sprint!=null&&level!=null&&sprint.mode.equals("oscillator"))sprint.record();
    }
    public static void finish(int index) {
        if(level==null)return;
        oscillatorSample();
        level=null;
        csv.println(index+","+last+","+writes+","+dust+","+repeaters+","+comparators+","+torches+","+rails+","+observers+","+bulbs+","+neighbors+","+wireNeighbors+","+peak+","+totalCpu);
    }
    public static void close(){
        level=null;monitor=null;listener=null;
        if(levels!=null){levels.log.close();levels=null;}
        if(sprint!=null){sprint.trace.close();sprint=null;}
        if(csv!=null)csv.close();
        if(events!=null)events.close();
    }
    public static void changed(Object w,BlockPos p,BlockState s) {
        if(monitor!=null && w==monitor && inside(p)){
            latest=tick;
            ++epoch;
            if(listener!=null)listener.accept(tick,p,s);
        }
        if(w!=level || level==null || !inside(p))return;
        writes++;last=tick-begin;
        if(sprint!=null&&s.hasBlockEntity())++entityChanges;
        if(events!=null && p.getX()>=minX && p.getX()<=maxX && p.getZ()>=minZ && p.getZ()<=maxZ)
            events.println(tick+" "+last+" "+p.toShortString()+" "+s);
        if(s.is(Blocks.REDSTONE_WIRE))dust++;
        else if(s.is(Blocks.REPEATER))repeaters++;
        else if(s.is(Blocks.COMPARATOR))comparators++;
        else if(s.is(Blocks.REDSTONE_TORCH)||s.is(Blocks.REDSTONE_WALL_TORCH))torches++;
        else if(s.is(Blocks.POWERED_RAIL)||s.is(Blocks.ACTIVATOR_RAIL))rails++;
        else if(s.is(Blocks.OBSERVER))observers++;
        else if(s.getBlock() instanceof CopperBulbBlock)bulbs++;
    }
    public static void neighbor(Object w,BlockPos p,BlockState s) {
        if(w!=level || level==null || !inside(p))return;
        neighbors++;
        if(levels!=null)levels.calls[levels.groups.getOrDefault(p,0)]++;
        if(s.is(Blocks.REDSTONE_WIRE))wireNeighbors++;
    }
}
