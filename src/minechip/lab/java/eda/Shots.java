package eda;

import com.google.gson.*;
import java.io.*;
import java.nio.channels.FileChannel;
import java.nio.file.*;
import java.util.*;
import javax.imageio.ImageIO;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.Registries;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.clock.WorldClocks;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.LeverBlock;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.gamerules.GameRules;

/** A serial, copy-only spectator shoot. Read the actual game framebuffer,
 * acknowledge a PNG only after it is closed, synced and decoded from disk. */
final class Shots {
    private record View(String name,double x,double y,double z,float yaw,float pitch,
                        int width,int height,int delay,boolean hud,int time,
                        boolean nightVision,double gamma,int fov,String inputs) {}
    private final JsonObject config;
    private final BoardCamera board;
    private int boardWait;
    private final List<View> views=new ArrayList<>();
    private final JsonArray files=new JsonArray();
    private final List<BlockPos> switches=new ArrayList<>();
    private final Path folder=Path.of("screenshots");
    private final int maxRender,renderReady;
    private volatile int t,begin;
    private int index,clientTicks,rendered;
    private volatile View current;
    private View prepared;
    private volatile boolean capture,writing,saved,done;
    private volatile Throwable failed;
    private final Set<String> names=new HashSet<>();

    static void start() {
        try {
            new Shots().attach();
        } catch(Exception e) {
            recordFailure(e);
            throw new IllegalStateException("invalid spectator shoot",e);
        }
    }

    private Shots() throws IOException {
        if(!Files.isRegularFile(Path.of("reload.txt")))
            throw new IllegalArgumentException("shots require a separate -Reload copy");
        config=JsonParser.parseString(Files.readString(Path.of("shots.json"))).getAsJsonObject();
        board=config.has("clocked") && config.get("clocked").getAsBoolean()?new BoardCamera():null;
        Files.createDirectories(folder);
        maxRender=integer(config,"maxRenderTicks",900,30,72000);
        renderReady=integer(config,"renderReadyTicks",4,0,1200);
        if(Files.exists(Path.of("test.txt"))) {
            for(String line:Files.readAllLines(Path.of("test.txt"))) {
                var a=line.strip().split("\\s+");
                if(a[0].equals("in"))
                    switches.add(new BlockPos(Integer.parseInt(a[1]),Integer.parseInt(a[2]),Integer.parseInt(a[3])));
            }
        }
        for(var entry:config.getAsJsonArray("views")) {
            var v=entry.getAsJsonObject();
            var pose=v.getAsJsonArray("pose");
            if(pose==null || pose.size()!=5)throw new IllegalArgumentException("pose must be [x,y,z,yaw,pitch]");
            double[] point=new double[5];
            for(int i=0;i<5;i++) {
                point[i]=pose.get(i).getAsDouble();
                if(!Double.isFinite(point[i]))throw new IllegalArgumentException("non-finite pose");
            }
            if(Math.abs(point[0])>=30000000 || Math.abs(point[2])>=30000000 || Math.abs(point[4])>90)
                throw new IllegalArgumentException("camera outside valid world or pitch");
            String name=v.get("name").getAsString();
            if(name.toLowerCase(Locale.ROOT).endsWith(".png"))name=name.substring(0,name.length()-4);
            if(!name.matches("[\\p{L}\\p{N}_-][\\p{L}\\p{N}_. -]{0,126}") ||
                   !names.add(name.toLowerCase(Locale.ROOT)))
                throw new IllegalArgumentException("unsafe or duplicate shot name "+name);
            String drive=option(v,"inputs",new JsonPrimitive("")).getAsString();
            if(!drive.isEmpty()) {
                if(board!=null)throw new IOException("clocked shots cannot override input levers");
                if(switches.isEmpty())throw new IllegalArgumentException("lever input requires matching -Build/test.txt");
                if(drive.equals("all"))drive="1".repeat(switches.size());
                if(drive.equals("none"))drive="0".repeat(switches.size());
                if(drive.length()!=switches.size()||!drive.matches("[01-]+"))
                    throw new IllegalArgumentException("inputs must be all, none or a 01- string of length "+switches.size());
            }
            double gamma=option(v,"gamma",new JsonPrimitive(.5)).getAsDouble();
            if(!Double.isFinite(gamma)||gamma<0||gamma>1)throw new IllegalArgumentException("gamma must be in 0..1");
            views.add(new View(name,point[0],point[1],point[2],(float)point[3],(float)point[4],
                integer(v,"width",1920,320,8192),integer(v,"height",1200,240,8192),
                integer(v,"settleTicks",100,1,1000000),bool(v,"hud",false),integer(v,"time",5000,0,23999),
                bool(v,"nightVision",true),gamma,integer(v,"fov",70,30,110),drive));
        }
        if(views.isEmpty())throw new IllegalArgumentException("views list is empty");
        status("RUNNING","loading copy");
    }

    private JsonElement option(JsonObject v,String key,JsonElement fallback) {
        return v.has(key)?v.get(key):config.has(key)?config.get(key):fallback;
    }

    private boolean bool(JsonObject v,String key,boolean fallback) {
        return option(v,key,new JsonPrimitive(fallback)).getAsBoolean();
    }

    private int integer(JsonObject v,String key,int fallback,int low,int high) {
        int n=option(v,key,new JsonPrimitive(fallback)).getAsBigDecimal().intValueExact();
        if(n<low||n>high)throw new IllegalArgumentException("invalid "+key+"="+n);
        return n;
    }

    private void attach() {
        ServerTickEvents.END_SERVER_TICK.register(server->{
            if(done||server.getPlayerList().getPlayers().isEmpty())return;
            try {
                if(failed!=null)throw new IOException("framebuffer capture failed",failed);
                if(++t<50)return;
                if(saved) {
                    saved=false;
                    current=null;
                    capture=false;
                    writing=false;
                    index++;
                    if(index==views.size()) {
                        status("PASS","saved and decoded all PNG files");
                        done=true;
                        return;
                    }
                }
                if(current==null) {
                    View v=views.get(index);
                    configure(server.overworld(),server.getPlayerList().getPlayers().getFirst(),v);
                    if(board!=null){
                        var view=config.getAsJsonArray("views").get(index).getAsJsonObject();
                        boardWait=board.begin(server.overworld(),integer(view,"edge",0,0,65536));
                    }
                    begin=t;
                    current=v;
                    status("RUNNING",v.name);
                    return;
                }
                if((board==null||board.observe(server.overworld()))&&t-begin>=current.delay)capture=true;
                if((long)t-begin>current.delay+maxRender+boardWait)
                    throw new IOException("view "+current.name+" timed out after "+(t-begin)+" GT; "+
                        "check framebuffer size, camera position and terrain loading");
            } catch(Throwable e) { abort(e); }
        });
        ClientTickEvents.END_CLIENT_TICK.register(m->{
            if(done){m.stop();return;}
            try { client(m); } catch(Throwable e){failed=e;}
        });
    }

    private void configure(ServerLevel w,ServerPlayer player,View v) {
        player.setGameMode(GameType.SPECTATOR);
        var manager=w.clockManager();
        var sun=w.registryAccess().lookupOrThrow(Registries.WORLD_CLOCK).getOrThrow(WorldClocks.OVERWORLD);
        w.getGameRules().set(GameRules.ADVANCE_TIME,false,w.getServer());
        w.getGameRules().set(GameRules.ADVANCE_WEATHER,false,w.getServer());
        manager.setTotalTicks(sun,v.time);
        manager.setPaused(sun,true);
        w.resetWeatherCycle();
        player.connection.send(manager.createFullSyncPacket());
        if(v.nightVision)player.addEffect(new MobEffectInstance(MobEffects.NIGHT_VISION,1_000_000,0,false,false,false));
        else player.removeEffect(MobEffects.NIGHT_VISION);
        for(int j=0;j<v.inputs.length();j++) {
            char b=v.inputs.charAt(j);
            if(b=='-')continue;
            BlockPos p=switches.get(j);
            var st=w.getBlockState(p);
            if(!st.is(Blocks.LEVER))throw new IllegalStateException("no input lever at "+p.toShortString());
            if(st.getValue(BlockStateProperties.POWERED)!=(b=='1'))
                ((LeverBlock)st.getBlock()).pull(st,w,p,player);
        }
        if(!player.teleportTo(w,v.x,v.y,v.z,Set.of(),v.yaw,v.pitch,false))
            throw new IllegalStateException("teleport failed for "+v.name);
    }

    private void client(Minecraft m) {
        View v=current;
        if(v==null || writing || failed!=null || m.player==null || m.level==null)return;
        if(v!=prepared) {
            prepared=v;clientTicks=rendered=0;
            m.options.cloudStatus().set(net.minecraft.client.CloudStatus.OFF);
            m.options.gamma().set(v.gamma);
            m.options.fov().set(v.fov);
            var target=m.gameRenderer.mainRenderTarget();
            if(target.width!=v.width || target.height!=v.height)
                m.getWindow().setWindowed(v.width,v.height);
            System.out.println("EDA SHOT "+v.name+" targeting "+v.width+"x"+v.height);
            return;
        }
        if(m.gui.hud.isHidden()==v.hud)m.gui.hud.toggle();
        if(!capture || (board!=null && !board.ready(m.level)))return;
        ++clientTicks;
        var target=m.gameRenderer.mainRenderTarget();
        if(target.width!=v.width || target.height!=v.height) {
            if(clientTicks>100)
                throw new IllegalStateException("wanted "+v.width+"x"+v.height+", got "+target.width+"x"+target.height);
            return;
        }
        if(m.player.distanceToSqr(v.x,v.y,v.z)>.05 || !m.player.isSpectator())return;
        if(m.levelRenderer.hasRenderedAllSections())rendered++;else rendered=0;
        if(clientTicks<5 || rendered<renderReady)return;
        writing=true;
        Screenshot.takeScreenshot(target,image->{
            try(image) {
                if(image.getWidth()!=v.width||image.getHeight()!=v.height)
                    throw new IOException("unexpected image dimensions");
                Path file=folder.resolve(v.name+".png"),temp=folder.resolve(v.name+".partial.png");
                image.writeToFile(temp);
                try(var channel=FileChannel.open(temp,StandardOpenOption.WRITE)){channel.force(true);}
                var verify=ImageIO.read(temp.toFile());
                if(verify==null||verify.getWidth()!=v.width||verify.getHeight()!=v.height)
                    throw new IOException("PNG did not decode cleanly "+temp);
                verify.flush();
                Files.move(temp,file);
                JsonObject record=new JsonObject();
                record.addProperty("file",file.toString());
                record.addProperty("width",v.width);
                record.addProperty("height",v.height);
                record.addProperty("bytes",Files.size(file));
                record.addProperty("elapsed_gt",t-begin);
                if(board!=null)board.record(record);
                files.add(record);
                System.out.println("EDA SAVED "+file);
                saved=true;
            } catch(Throwable e) {failed=e;}
        });
    }

    private synchronized void status(String result,String message) throws IOException {
        var j=new JsonObject();
        j.addProperty("status",result);
        j.addProperty("detail",message);
        j.addProperty("tick",t);
        j.addProperty("total_views",views.size());
        j.add("saved",files);
        Files.writeString(Path.of("shot-status.json"),j+"\n");
    }

    private static void recordFailure(Throwable e) {
        e.printStackTrace();
        try(var writer=new PrintWriter(Files.newBufferedWriter(Path.of("failure.txt")))) {
            e.printStackTrace(writer);
        }catch(IOException ignored){}
    }

    private void abort(Throwable e) {
        recordFailure(e);
        try {status("FAIL",e.toString());}catch(IOException ignored){}
        done=true;
    }
}
