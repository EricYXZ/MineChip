package eda;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.mojang.brigadier.StringReader;
import java.io.*;
import java.nio.file.*;
import java.util.*;
import net.minecraft.commands.arguments.blocks.BlockInput;
import net.minecraft.commands.arguments.blocks.BlockStateParser;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.Registries;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.chunk.LevelChunk;
import net.minecraft.server.level.FullChunkStatus;

/** Parse the source once. Tickets cover real occupied chunks, including all
 * fill and pin locations. ChunkPos uses floor division for negative axes. */
final class LabPlan {
    static final Path inspect=Path.of("inspect.mcfunction");
    static final Path place=Path.of("place.mcfunction");
    record Vector(String drive, String expected, String state) {}
    record LockPair(String name,BlockPos master,BlockPos slave) {}
    record PulsePin(String name,BlockPos pos,int delay,int width) {}
    record GatePin(int bit,String name,BlockPos q,BlockPos gate) {
        boolean copper(){return gate!=null;}
    }
    record EdgeSpec(String q,String out) {}
    final Oscillator osc;
    final RomProbe rom;
    final boolean levelTrace;
    final String assembly;
    record Step(int line, BlockPos pos, Spec spec, String command) {}
    static final class Spec {
        final String name;
        BlockInput input;

        Spec(String name) { this.name=name; }

        // Use exactly the same neighbor-shape pass, explicit properties,
        // flags and notifications as 26.4 SetBlockCommand, replace mode.
        void install(ServerLevel w, BlockPos p) throws Exception {
            if(input==null) {
                var reader=new StringReader(name);
                var token=BlockStateParser.parseForBlock(
                    w.registryAccess().lookupOrThrow(Registries.BLOCK),reader,false);
                if(reader.canRead() || token.nbt()!=null)
                    throw new IllegalArgumentException("invalid simple block state "+name);
                input=new BlockInput(token.blockState(),Set.copyOf(token.properties().keySet()),null);
            }
            var old=w.getBlockState(p);
            int flags=Block.UPDATE_CLIENTS | Block.UPDATE_SKIP_BLOCK_ENTITY_SIDEEFFECTS;
            if(input.place(w,p,flags)) {
                w.updateNeighboursOnBlockSet(p,old);
            } else if(!old.is(input.getState().getBlock())) {
                throw new IllegalStateException("placement rejected "+name+" at "+p.toShortString()+" existing "+old);
            }
        }
    }
    final JsonObject config;
    final boolean reload,buildOnly,fast,force,keep,dynamic,failFast,requireZero;
    final int warmup,quiet,minTicks,maxTicks,settleTicks,period,maxChunks,loadTimeout;
    final int chunksPerTick,blocksPerTick,readyTicks,timeoutSeconds,vectorSprintLimit;
    final List<Step> commands=new ArrayList<>();
    final List<BlockPos> readback=new ArrayList<>(),inputs=new ArrayList<>(),
        outputs=new ArrayList<>(),probes=new ArrayList<>(),states=new ArrayList<>();
    final List<Vector> cases=new ArrayList<>();
    record Burst(int pin,int begin,int end) {}
    final Map<Integer,List<Burst>> bursts=new HashMap<>();
    // Explicit lab ports only. Ordinary binary fixtures retain their original
    // parser, lever operations and output format.
    final Set<BlockPos> barrels=new HashSet<>();
    final List<BlockPos> watches=new ArrayList<>();
    boolean hexOutputs;
    final Map<String,Spec> palette=new LinkedHashMap<>();
    private final Map<Long,ChunkPos> required=new LinkedHashMap<>();
    private final List<ChunkPos> acquired=new ArrayList<>();
    // Disk readback covers the entire bounding box plus a one-block halo.
    // A sparse corner can otherwise remain an unfinished lighting protochunk.
    private final List<ChunkPos> auditCover=new ArrayList<>(), temporary=new ArrayList<>();
    private int minX=Integer.MAX_VALUE,maxX=Integer.MIN_VALUE,minZ=Integer.MAX_VALUE,maxZ=Integer.MIN_VALUE;
    private int auditRequested;
    private final List<LevelChunk> active=new ArrayList<>();
    private List<ChunkPos> chunks;
    private int requested;
    final List<Integer> barriers=new ArrayList<>();
    String initialQ;
    BlockPos clock;
    int lowY=Integer.MAX_VALUE,highY=Integer.MIN_VALUE;
    String waiting="not requested";

    LabPlan() throws Exception {
        config=JsonParser.parseString(Files.readString(Path.of("lab.json"))).getAsJsonObject();
        reload=Files.exists(Path.of("reload.txt"));
        buildOnly=!reload && (Files.exists(Path.of("build-only.txt")) || flag("buildOnly",false));
        fast=flag("fast",true);
        force=flag("forceChunks",true);
        keep=flag("keepChunks",false);
        dynamic=flag("dynamic",true);
        failFast=flag("failFast",true);
        requireZero=flag("requireZero",buildOnly);
        maxChunks=number("maxChunks",4096,1,65536);
        chunksPerTick=number("chunksPerTick",32,1,65536);
        blocksPerTick=number("blocksPerTick",0,0,Integer.MAX_VALUE);
        warmup=number("warmupTicks",50,1,72000);
        loadTimeout=number("loadTimeoutTicks",4800,1,10_000_000);
        readyTicks=number("readyTicks",4,1,10000);
        timeoutSeconds=number("timeoutSeconds",1800,5,86400);
        // Only the passive CSV's length changes. This never changes how long
        // vectors run or how the server decides that a drive has settled.
        vectorSprintLimit=number("vectorSprintLimit",250_000,250_000,10_000_000);
        assembly=Files.isRegularFile(Path.of("assembly.txt")) ? parseAssembly() : null;
        if(assembly==null)parseSource();
        rom=config.has("romProbe") ? new RomProbe(config.getAsJsonObject("romProbe")) : null;
        levelTrace=config.has("levelTrace");
        if(levelTrace && (rom!=null || buildOnly || assembly!=null || !force || !fast ||
                !dynamic || !failFast || Files.exists(Path.of("osc.json")) || config.has("clockIndex")))
            throw new IOException("passive levels require an isolated vector trial");
        period=parseTests();
        quiet=number("quietTicks",14,12,10_000_000);
        minTicks=number("minTicks",Math.max(16,quiet),quiet,10_000_000);
        maxTicks=number("maxTicks",period,minTicks,10_000_000);
        settleTicks=number("settleTicks",period,minTicks,10_000_000);
        if(!dynamic && maxTicks<period-1)
            throw new IllegalArgumentException("maxTicks cannot be shorter than a fixed test period");
        if(clock==null && config.has("clockIndex")) {
            int i=number("clockIndex",-1,0,inputs.size()-1);
            clock=inputs.get(i);
        }
        osc=Files.exists(Path.of("osc.json")) ? new Oscillator() : null;
        if(rom!=null)rom.check();
        if(!buildOnly && cases.isEmpty() && osc==null)throw new IllegalArgumentException("no test vectors");
        if(clock!=null && !inputs.contains(clock))
            throw new IllegalArgumentException("clock pin must also appear in the input list");
        if(new HashSet<>(inputs).size()!=inputs.size())
            throw new IllegalArgumentException("multiple inputs refer to one lever");
        if(required.isEmpty())throw new IllegalArgumentException("no observed chunks");
        chunks=List.copyOf(required.values());
        if(buildOnly && force && minX<=maxX && minZ<=maxZ){
            int west=(minX-1)>>4,east=(maxX+1)>>4,north=(minZ-1)>>4,south=(maxZ+1)>>4;
            long footprint=(long)(east-west+1)*(south-north+1);
            if(footprint>maxChunks)throw new IllegalArgumentException(
                    "disk audit requires "+footprint+" chunks, above maxChunks="+maxChunks);
            for(int z=north;z<=south;z++)for(int x=west;x<=east;x++)
                if(!required.containsKey(ChunkPos.pack(x,z)))auditCover.add(new ChunkPos(x,z));
        }
    }

    private boolean flag(String key,boolean fallback) {
        if(!config.has(key))return fallback;
        var value=config.getAsJsonPrimitive(key);
        if(!value.isBoolean())throw new IllegalArgumentException(key+" must be a boolean");
        return value.getAsBoolean();
    }

    /** A sealed observation-only protocol. Configurable media are physically
     * disjoint from the address and capture levers. No output answers enter
     * the JVM. Only the initial installation may carry programming payloads. */
    final class RomProbe {
        final int cellBits, width;
        final boolean program, timed;
        final List<BlockPos> cells;
        final Map<Integer,String> writes=new LinkedHashMap<>();

        RomProbe(JsonObject spec) throws Exception {
            if(buildOnly || assembly!=null || !force || !fast || !dynamic || !failFast ||
                    Files.exists(Path.of("osc.json")) || config.has("clockIndex"))
                throw new IOException("blind ROM requires an isolated vector trial");
            if(!spec.keySet().equals(Set.of("format","mode","cellBits","width","cells",
                    "inspectionSha256","controlsSha256","certificateSha256")) ||
                    !spec.get("format").getAsString().equals("minechip/observed-rom-1"))
                throw new IOException("unknown ROM contract");
            String mode=spec.get("mode").getAsString();
            program=mode.equals("program");
            timed=mode.equals("read");
            if((!program && !timed && !mode.equals("verify")) || program==reload)
                throw new IOException("no configuration writes on a resumed world");
            cellBits=spec.get("cellBits").getAsBigDecimal().intValueExact();
            width=spec.get("width").getAsBigDecimal().intValueExact();
            if((cellBits!=1 && cellBits!=4) || (width!=8 && width!=16 && width!=32))
                throw new IOException("invalid program medium or output width");
            if(!hash(inspect).equals(spec.get("inspectionSha256").getAsString()) ||
                    !hash(Path.of("test.txt")).equals(spec.get("controlsSha256").getAsString()) ||
                    !spec.get("certificateSha256").getAsString().matches("[0-9a-f]{64}"))
                throw new IOException("unbound ROM trial");
            var positions=spec.getAsJsonArray("cells");
            if(positions.size()!=16*width/cellBits)
                throw new IOException("incomplete ROM contact table");
            var seen=new HashSet<>(readback);
            if(seen.size()!=readback.size())throw new IOException("non-unique ROM placement");
            var ordered=new ArrayList<BlockPos>();
            for(var point:positions) {
                var coordinates=point.getAsJsonArray();
                if(coordinates.size()!=3)throw new IOException("bad ROM point");
                int[] xyz=new int[3];
                for(int i=0;i<3;i++)xyz[i]=coordinates.get(i).getAsBigDecimal().intValueExact();
                var p=new BlockPos(xyz[0],xyz[1],xyz[2]);
                if(!seen.remove(p))throw new IOException("duplicate or nonphysical ROM point");
                ordered.add(p);
            }
            cells=List.copyOf(ordered);
        }

        private String hash(Path file) throws Exception {
            var md=java.security.MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(Files.readAllBytes(file)));
        }

        void addWrite(String payload) throws IOException {
            if(!program || reload || writes.size()>=2 || cases.isEmpty()
                    || !cases.getLast().drive().equals("00000")
                    || !(cellBits==1 ? binary(payload,cells.size()) : hex(payload,cells.size())))
                throw new IOException("invalid or unparked ROM write");
            writes.put(cases.size(),payload);
            cases.add(new Vector("00000","",""));
        }

        void check() throws IOException {
            if(inputs.size()!=5 || outputs.size()!=width || clock!=null || osc!=null ||
                    !barrels.isEmpty() || !states.isEmpty() || initialQ!=null ||
                    !bursts.isEmpty() || hexOutputs || writes.size()!=(program?2:0))
                throw new IOException("incomplete or mixed ROM protocol");
            var distinct=new HashSet<>(cells);
            for(var list:List.of(inputs,outputs))for(var p:list)
                if(!distinct.add(p) || !readback.contains(p))
                    throw new IOException("aliased or absent control/output");
        }
    }

    /** Explicit -Osc copies this file only for a separate, reloaded trial.
     * No oscillator internals are ever written by the harness. */
    final class Oscillator {
        final JsonObject spec;
        final BlockPos run,root,reset;
        final boolean aperture,mixed;
        final int capture,width;
        final String data,resetQ;
        final int minPeriod,maxPeriod,minHigh,minLow,sampleDelay,pauseAfter,pauseTicks,sprintLimit,
            startupLimit,lockLimit,maxSkew;
        final List<LockPair> locks=new ArrayList<>();
        final List<PulsePin> pulses=new ArrayList<>();
        final List<GatePin> gated=new ArrayList<>();
        final List<EdgeSpec> edges=new ArrayList<>();

        Oscillator() throws IOException {
            if(!reload||buildOnly)throw new IllegalArgumentException("osc.json requires -Reload");
            spec=JsonParser.parseString(Files.readString(Path.of("osc.json"))).getAsJsonObject();
            String mode=spec.has("mode")?spec.get("mode").getAsString():"locks";
            aperture=mode.equals("aperture");
            mixed=mode.equals("mixed");
            if(!aperture&&!mixed&&!mode.equals("locks"))throw new IllegalArgumentException("unknown osc.json mode "+mode);
            run=pin(spec,"run");root=pin(spec,"root");
            var manual=pin(spec,"clock");
            reset=spec.has("reset")&&!spec.get("reset").isJsonNull()?pin(spec,"reset"):null;
            if(clock!=null&&!clock.equals(manual))
                throw new IllegalArgumentException("osc.json clock conflicts with test.txt");
            clock=manual;
            if(!inputs.contains(clock) || inputs.contains(run) || inputs.contains(root) || run.equals(root))
                throw new IllegalArgumentException("clock must be an external input; run and root must be separate");
            if(reset!=null&&(!inputs.contains(reset)||reset.equals(clock)))
                throw new IllegalArgumentException("reset must be a non-clock external input");
            data=spec.has("inputs")?spec.get("inputs").getAsString():"0".repeat(inputs.size());
            if(!binary(data,inputs.size())||data.charAt(inputs.indexOf(clock))!='0'||
               (reset!=null&&data.charAt(inputs.indexOf(reset))!='0'))
                throw new IllegalArgumentException("inputs must match test.txt with reset and manual clock low");
            if(states.isEmpty()||outputs.isEmpty())
                throw new IllegalArgumentException("oscillator qualification needs state and output pins");
            resetQ=spec.has("resetQ")?spec.get("resetQ").getAsString():"0".repeat(states.size());
            if(!binary(resetQ,states.size()))throw new IllegalArgumentException("bad resetQ width");
            Set<BlockPos> pins=new HashSet<>(inputs);
            pins.add(run);pins.add(root);
            Set<String> labels=new HashSet<>();
            if(mixed) {
                for(var p:states)if(!pins.add(p))throw new IllegalArgumentException("duplicate mixed Q pin "+p);
                for(var p:outputs)if(!pins.add(p))throw new IllegalArgumentException("duplicate mixed output "+p);
            }
            if(aperture||mixed) {
                if(aperture&&(reset!=null||!clock.equals(inputs.getLast())))
                    throw new IllegalArgumentException("aperture requires no manual reset and CLK as the last input");
                if(!spec.has("pulses")||spec.getAsJsonArray("pulses").isEmpty())
                    throw new IllegalArgumentException("aperture requires at least one pulse source");
                pins.addAll(states);pins.addAll(outputs);
                for(var e:spec.getAsJsonArray("pulses")) {
                    var row=e.getAsJsonObject();
                    var pos=pin(row,"pos");
                    String name=row.has("name")?row.get("name").getAsString():"";
                    if(name.isBlank()||name.contains("\n")||name.contains("\r")||!labels.add(name)||!pins.add(pos))
                        throw new IllegalArgumentException("invalid or duplicate pulse name or position "+name+" at "+pos);
                    int delay=pulseSetting(row,"delay_gt",0);
                    int width=pulseSetting(row,"width_gt",1);
                    pulses.add(new PulsePin(name,pos,delay,width));
                }
            }
            if(!aperture) {
                for(var e:spec.getAsJsonArray("registers")) {
                    var row=e.getAsJsonObject();
                    int bit=locks.size()+gated.size();
                    String name=row.has("name")?row.get("name").getAsString():"q["+bit+"]";
                    if(name.isBlank()||name.contains("\n")||name.contains("\r")||!labels.add(name))
                        throw new IllegalArgumentException("invalid or duplicate register name "+name);
                    if(mixed&&row.has("storage")) {
                        String kind=row.get("storage").getAsString();
                        boolean copper=kind.equals("copper_bulb");
                        var q=pin(row,"q");
                        if((!copper&&!kind.equals("locked_repeater"))||bit>=states.size()||
                                !q.equals(states.get(bit))||row.has("master")||row.has("slave")||
                                row.has("gate")!=copper)
                            throw new IllegalArgumentException("inconsistent mixed state binding "+name);
                        BlockPos gate=copper?pin(row,"gate"):null;
                        if(copper&&!pins.add(gate))throw new IllegalArgumentException("duplicate toggle gate "+name);
                        gated.add(new GatePin(bit,name,q,gate));
                        continue;
                    }
                    var m=pin(row,"master");var s=pin(row,"slave");
                    if(!pins.add(m)||!pins.add(s))
                        throw new IllegalArgumentException("duplicate register name or lock position "+name);
                    locks.add(new LockPair(name,m,s));
                }
                if(locks.size()+gated.size()!=states.size()||(mixed?gated.isEmpty():locks.isEmpty()))
                    throw new IllegalArgumentException("expected one physical capture per state line");
            }
            for(var e:spec.getAsJsonArray("expected")) {
                var row=e.getAsJsonObject();
                String q=row.get("q").getAsString(),o=row.get("out").getAsString();
                if(!binary(q,states.size())||!binary(o,outputs.size()))
                    throw new IllegalArgumentException("bad oscillator expectations at edge "+edges.size());
                edges.add(new EdgeSpec(q,o));
            }
            int nominal=aperture?setting("period_gt",period,2,10_000_000):period;
            minPeriod=setting("minPeriod",aperture?nominal:2,2,10_000_000);
            maxPeriod=setting("maxPeriod",nominal,minPeriod,10_000_000);
            for(var pulse:pulses)if(pulse.delay()+pulse.width()>=maxPeriod)
                throw new IllegalArgumentException("pulse must finish before the next root rise: "+pulse.name());
            minHigh=setting("minHigh",1,1,maxPeriod-1);
            minLow=setting("minLow",1,1,maxPeriod-1);
            sampleDelay=setting("sampleDelay",Math.max(1,minPeriod/2),1,maxPeriod-1);
            pauseAfter=setting("pauseAfter",edges.size()/2,2,edges.size()-2);
            pauseTicks=setting("pauseTicks",maxPeriod,1,20_000_000);
            // Optional telemetry only. Large processor trials can exceed
            // the normal sidecar cap even at a few hundred clock edges.
            sprintLimit=setting("sprintLimit",250_000,250_000,1_000_000);
            startupLimit=setting("startupLimit",2*maxPeriod,1,20_000_000);
            lockLimit=setting("lockLimit",maxPeriod,1,20_000_000);
            maxSkew=setting("maxSkew",lockLimit,0,lockLimit);
            capture=mixed?pulseSetting(spec,"capture_gt",1):0;
            width=mixed?pulseSetting(spec,"width_gt",1):0;
            if(mixed) {
                if(width!=8||maxSkew!=0||capture>lockLimit||capture+width>sampleDelay||
                        capture+width>=minPeriod/2)
                    throw new IllegalArgumentException("invalid balanced capture or gate window");
                for(var pulse:pulses)if(pulse.width()!=width||pulse.delay()>=capture)
                    throw new IllegalArgumentException("invalid mixed one-shot "+pulse.name());
            }
        }
        private int pulseSetting(JsonObject row,String key,int lower) {
            if(!row.has(key)||!row.getAsJsonPrimitive(key).isNumber())
                throw new IllegalArgumentException("pulse source requires numeric "+key);
            int n=row.get(key).getAsBigDecimal().intValueExact();
            if(n<lower||n>10_000_000)throw new IllegalArgumentException("invalid pulse "+key+"="+n);
            return n;
        }
        private int setting(String key,int fallback,int lower,int upper) {
            int n=spec.has(key)?spec.get(key).getAsBigDecimal().intValueExact():fallback;
            if(n<lower || n>upper)throw new IllegalArgumentException(
                "osc.json "+key+"="+n+" must be "+lower+".."+upper);
            return n;
        }
        private BlockPos pin(JsonObject row,String key) {
            var xyz=row.getAsJsonArray(key);
            if(xyz==null||xyz.size()!=3)throw new IllegalArgumentException("missing xyz for "+key);
            String[] tokens=new String[3];
            for(int i=0;i<3;i++)tokens[i]=xyz.get(i).getAsString();
            return include(tokens,0);
        }
        long budget() {
            return (long)maxPeriod*(edges.size()+5L)+2L*startupLimit+pauseTicks+
                7L*settleTicks+3L*lockLimit;
        }
    }
    private int number(String key,int fallback,int low,int high) {
        int n=fallback;
        if(config.has(key)) {
            var value=config.getAsJsonPrimitive(key);
            if(!value.isNumber())throw new IllegalArgumentException(key+" must be an integer");
            n=value.getAsBigDecimal().intValueExact();
        }
        if(n<low || n>high)throw new IllegalArgumentException(key+"="+n+" must be "+low+".."+high);
        return n;
    }
    private void includeChunk(int x,int z) {
        long key=ChunkPos.pack(x,z);
        if(!required.containsKey(key)) {
            if(required.size()>=maxChunks)
                throw new IllegalArgumentException("maxChunks="+maxChunks+" exceeded at chunk ("+x+","+z+")");
            required.put(key,new ChunkPos(x,z));
        }
    }
    private BlockPos include(String[] tokens,int start) {
        int x=Integer.parseInt(tokens[start]),y=Integer.parseInt(tokens[start+1]),z=Integer.parseInt(tokens[start+2]);
        if(x < -30_000_000 || z < -30_000_000 || x>=30_000_000 || z>=30_000_000)
            throw new IllegalArgumentException("coordinates outside world: "+x+","+y+","+z);
        minX=Math.min(minX,x);maxX=Math.max(maxX,x);
        minZ=Math.min(minZ,z);maxZ=Math.max(maxZ,z);
        lowY=Math.min(lowY,y);
        highY=Math.max(highY,y);
        includeChunk(x>>4,z>>4);
        var p=new BlockPos(x,y,z);
        Meter.include(p);
        return p;
    }
    /** A data-pack take receives coordinates, never setblock commands. */
    private String parseAssembly() throws IOException {
        if(!buildOnly || !force || Files.exists(inspect) || Files.exists(place))
            throw new IOException("assembly requires an empty build-only trial");
        try(var file=Files.newBufferedReader(Path.of("assembly.txt"))) {
            String top=file.readLine();
            if(top==null || !top.matches("[a-z_][a-z0-9_]*"))
                throw new IOException("invalid assembly function");
            for(String line;(line=file.readLine())!=null;) {
                String[] words=line.split(" ");
                if(words.length!=3)throw new IOException("expected an inspection coordinate");
                readback.add(include(words,0));
            }
            if(readback.isEmpty())throw new IOException("missing inspection positions");
            // Vanilla also checks origin+size, including at a chunk boundary.
            for(int z=minZ>>4;z<=(maxZ+1)>>4;z++)
                for(int x=minX>>4;x<=(maxX+1)>>4;x++)includeChunk(x,z);
            return "execute positioned "+minX+" "+lowY+" "+minZ+
                    " run function minechip:"+top+"/assemble";
        }
    }

    void assemble(MinecraftServer s,ServerLevel w) {
        if(assembly==null || !commands.isEmpty())throw new IllegalStateException("unexpected install path");
        for(var p:readback)if(!w.getBlockState(p).isAir())
            throw new IllegalStateException("occupied assembly site at "+p.toShortString());
        s.getCommands().performPrefixedCommand(s.createCommandSourceStack(),assembly);
        for(var p:readback)if(w.getBlockState(p).isAir())
            throw new IllegalStateException("function left a missing block at "+p.toShortString());
    }

    private void parseSource() throws IOException {
        if(!reload && Files.mismatch(inspect,place)!=-1)
            throw new IOException("placement and inspection sources differ");
        try(var stream=Files.newBufferedReader(inspect)) {
            int lineNo=0;
            for(String line;(line=stream.readLine())!=null;) {
                ++lineNo;
                String cmd=line.strip();
                if(cmd.isEmpty())continue;
                if(cmd.equals("# @settle")) {
                    if(!reload) {
                        if(barriers.size()>=2 || commands.isEmpty() || barriers.contains(commands.size()))
                            throw new IOException("invalid # @settle order");
                        barriers.add(commands.size());
                    }
                    continue;
                }
                if(cmd.startsWith("#"))continue;
                try {
                    if(cmd.startsWith("setblock ")) {
                        String[] words=cmd.split(" ",5);
                        BlockPos p=include(words,1);
                        readback.add(p);
                        if(!reload) {
                            String state=words[4];
                            boolean simple=fast && state.indexOf('{')<0 && state.indexOf(' ')<0;
                            Spec spec=simple ? palette.computeIfAbsent(state,Spec::new) : null;
                            commands.add(new Step(lineNo,p,spec,simple ? null : cmd));
                        }
                    } else if(cmd.startsWith("fill ")) {
                        String[] words=cmd.split(" ",8);
                        BlockPos p=include(words,1),q=include(words,4);
                        for(int x=Math.min(p.getX(),q.getX())>>4;x<=(Math.max(p.getX(),q.getX())>>4);x++)
                            for(int z=Math.min(p.getZ(),q.getZ())>>4;z<=(Math.max(p.getZ(),q.getZ())>>4);z++)
                                includeChunk(x,z);
                        if(!reload)commands.add(new Step(lineNo,p,null,cmd));
                    } else throw new IllegalArgumentException("unknown generated command "+cmd);
                } catch(RuntimeException ex) {
                    throw new IOException("inspect.mcfunction line "+lineNo+": "+ex.getMessage(),ex);
                }
            }
        }
    }

    private int parseTests() throws IOException {
        int wait=0,line=0;
        for(String text:Files.readAllLines(Path.of("test.txt"))) {
            ++line;
            text=text.strip();
            if(text.isEmpty()||text.startsWith("#"))continue;
            String[] a=text.split("\\s+");
            try {
                if(rom!=null || levelTrace) {
                    int fields=switch(a[0]) {
                        case "in","out","probe","watch" -> 4;
                        case "wait","observe","program" -> 2;
                        default -> throw new IllegalArgumentException(
                            "no expectations, pulses or alternate drives in observation mode");
                    };
                    if(a.length!=fields)throw new IllegalArgumentException("extra ROM test operands");
                }
                switch(a[0]) {
                    case "in" -> inputs.add(include(a,1));
                    case "out", "hexout" -> {
                        boolean analog=a[0].equals("hexout");
                        if(!outputs.isEmpty() && analog!=hexOutputs)
                            throw new IllegalArgumentException("cannot mix lamp and strength outputs");
                        hexOutputs=analog;
                        outputs.add(include(a,1));
                    }
                    case "barrel" -> {
                        BlockPos pos=include(a,1);
                        barrels.add(pos);
                        inputs.add(pos);
                    }
                    case "watch" -> watches.add(include(a,1));
                    case "probe" -> probes.add(include(a,1));
                    case "state" -> states.add(include(a,1));
                    case "init" -> {
                        if(a.length!=2 || initialQ!=null)
                            throw new IllegalArgumentException("expected a single initial register image");
                        initialQ=a[1];
                    }
                    case "clock" -> {
                        if(clock!=null)throw new IllegalArgumentException("multiple clock entries");
                        clock=include(a,1);
                    }
                    case "wait" -> wait=Integer.parseInt(a[1]);
                    case "pulse" -> {
                        if(a.length!=4||cases.isEmpty()||dynamic)
                            throw new IllegalArgumentException("pulse needs a fixed test, input index, start and end GT");
                        int pin=Integer.parseInt(a[1]),begin=Integer.parseInt(a[2]),end=Integer.parseInt(a[3]);
                        var row=bursts.computeIfAbsent(cases.size()-1,n->new ArrayList<>());
                        if(pin<0||pin>=inputs.size()||barrels.contains(inputs.get(pin))
                           ||begin<1||end<=begin||end>=wait-14||row.size()>=1024
                           ||row.stream().anyMatch(b->b.pin()==pin&&begin<=b.end()))
                            throw new IllegalArgumentException("invalid or overlapping input pulse");
                        row.add(new Burst(pin,begin,end));
                    }
                    case "test" -> {
                        if(a.length<3 || a.length>4)
                            throw new IllegalArgumentException("test requires input, output and optional state bits");
                        cases.add(new Vector(a[1].equals("-")?"":a[1],a[2].equals("-")?"":a[2],a.length==4?a[3]:""));
                    }
                    case "observe" -> {
                        if((rom==null && !levelTrace) || a.length!=2)
                            throw new IllegalArgumentException("observe requires a passive trial");
                        cases.add(new Vector(a[1],"",""));
                    }
                    case "program" -> {
                        if(rom==null || a.length!=2)
                            throw new IllegalArgumentException("program requires a sealed ROM trial");
                        rom.addWrite(a[1]);
                    }
                    default -> throw new IllegalArgumentException("unknown test keyword "+a[0]);
                }
            } catch(RuntimeException ex) {
                throw new IOException("test.txt line "+line+": "+ex.getMessage(),ex);
            }
        }
        if(initialQ!=null && (states.isEmpty() || !binary(initialQ,states.size())))
            throw new IOException("invalid initial register bits");
        if(wait<2||wait>10_000_000)throw new IOException("invalid test.txt wait "+wait);
        if(outputs.isEmpty() && states.isEmpty())throw new IOException("no output or state pins");
        for(int i=0;i<cases.size();i++) {
            var v=cases.get(i);
            if(!validDrive(v.drive) ||
               !(rom!=null || levelTrace ? v.expected.isEmpty() :
                   (hexOutputs ? hex(v.expected,outputs.size()) : binary(v.expected,outputs.size()))) ||
               (!v.state.isEmpty() && !binary(v.state,states.size())))
                throw new IOException("bad vector widths or nonbinary payload at test "+i+
                    " (expected "+inputs.size()+" inputs, "+outputs.size()+" outputs, "+states.size()+" Q bits)");
            for(var burst:bursts.getOrDefault(i,List.of()))
                if(burst.end()>=wait-14)
                    throw new IOException("pulse needs time to settle");
            if(outputs.isEmpty() && v.state.isEmpty())
                throw new IOException("no expectations at test "+i);
        }
        return wait;
    }
    private static boolean hex(String v,int width) {
        return v.length()==width && v.chars().allMatch(c->(c>='0'&&c<='9')||(c>='a'&&c<='f'));
    }
    private boolean validDrive(String data) {
        if(barrels.isEmpty())return binary(data,inputs.size());
        if(!hex(data,inputs.size()))return false;
        for(int i=0;i<inputs.size();++i)
            if(!barrels.contains(inputs.get(i)) && data.charAt(i)>'1')return false;
        return true;
    }
    private static boolean binary(String v,int width) {
        return v.length()==width && v.chars().allMatch(c->c=='0'||c=='1');
    }

    int chunkCount() {return chunks.size();}
    int acquiredCount() {return acquired.size();}

    /** Add vanilla force tickets through ServerChunkCache. Unlike
     * ServerLevel.setChunkForced, this avoids a synchronous getChunk per
     * ticket. The harness waits for BLOCK_TICKING before doing any work. */
    boolean loadStep(ServerLevel w) {
        if(lowY<w.getMinY() || highY>w.getMaxY())throw new IllegalArgumentException(
                "Y="+lowY+".."+highY+" exceeds world "+w.getMinY()+".."+w.getMaxY());
        var source=w.getChunkSource();
        if(force) {
            int stop=Math.min(requested+chunksPerTick,chunks.size());
            while(requested<stop) {
                ChunkPos chunk=chunks.get(requested++);
                if(!source.getForceLoadedChunks().contains(chunk.pack())) {
                    if(!source.updateChunkForced(chunk,true))
                        throw new IllegalStateException("could not add force ticket at "+chunk);
                    acquired.add(chunk);
                }
            }
            if(requested<chunks.size()) {
                waiting="tickets "+requested+"/"+chunks.size();
                return false;
            }
        }
        if(auditRequested<auditCover.size()){
            int stop=Math.min(auditRequested+chunksPerTick,auditCover.size());
            while(auditRequested<stop){
                var pos=auditCover.get(auditRequested++);
                if(!source.getForceLoadedChunks().contains(pos.pack())){
                    if(!source.updateChunkForced(pos,true))
                        throw new IllegalStateException("could not complete audit corner at "+pos);
                    temporary.add(pos);
                }
            }
            waiting="audit cover "+auditRequested+"/"+auditCover.size();
            return false;
        }
        for(var p:auditCover){
            if(source.getChunkNow(p.x(),p.z())==null){
                waiting="generating inspection chunk "+p;
                return false;
            }
        }
        active.clear();
        for(var p:chunks) {
            var c=source.getChunkNow(p.x(),p.z());
            if(c==null || !c.getFullStatus().isOrAfter(FullChunkStatus.BLOCK_TICKING) ||
               !source.isPositionTicking(p.pack())) {
                waiting="chunk "+p+" "+(c==null?"missing":c.getFullStatus().toString())+
                        ", confirmed "+active.size()+"/"+chunks.size();
                return false;
            }
            active.add(c);
        }
        waiting="ready";
        return true;
    }

    int pending() {
        int n=0;
        for(var chunk:active) {
            if(!chunk.getFullStatus().isOrAfter(FullChunkStatus.BLOCK_TICKING))
                throw new IllegalStateException("lost ticking chunk "+chunk.getPos());
            n=Math.addExact(n,chunk.getBlockTicks().count());
        }
        return n;
    }

    void release(ServerLevel w,boolean success) {
        var source=w.getChunkSource();
        for(ChunkPos p:temporary)
            if(!source.updateChunkForced(p,false) && success)
                throw new IllegalStateException("lost temporary inspection ticket at "+p);
        temporary.clear();
        if(success && keep)return;
        for(ChunkPos p:acquired)source.updateChunkForced(p,false);
    }

    void install(MinecraftServer s,ServerLevel w,int start,int stop) throws Exception {
        var src=s.createCommandSourceStack().withSuppressedOutput();
        for(int i=start;i<stop;i++) {
            var step=commands.get(i);
            try {
                if(step.spec!=null)step.spec.install(w,step.pos);
                else {
                    // Commands with NBT, signs and fill keep full command semantics.
                    var result=new boolean[1];
                    s.getCommands().performPrefixedCommand(src.withCallback((ok,n)->result[0]=ok),step.command);
                    if(!result[0]) {
                        // A fill can be a no-op over an already matching surface.
                        // The release gate independently verifies the final states.
                        if(step.command.startsWith("fill ") || !fast)
                            System.out.println("EDA command unchanged or rejected at line "+step.line+" "+step.command);
                        else throw new IllegalStateException("command failed: "+step.command);
                    }
                }
            } catch(Exception e) {
                throw new IllegalStateException("placement failed at line "+step.line+" "+step.pos.toShortString()+
                        ": "+e.getMessage(),e);
            }
        }
    }

    void dump(ServerLevel w) throws IOException {
        try(var output=Files.newBufferedWriter(Path.of("readback.txt"))) {
            for(var p:readback) {
                output.write(p.toShortString());
                output.write(' ');
                output.write(w.getBlockState(p).toString());
                output.newLine();
            }
        }
    }
}
