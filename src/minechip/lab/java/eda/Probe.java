package eda;

import java.nio.file.*;
import java.util.*;
import java.io.*;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.block.*;
import net.minecraft.world.level.block.entity.ComparatorBlockEntity;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.server.level.ServerLevel;

public class Probe implements ClientModInitializer {
    private final List<BlockPos> inputs = new ArrayList<>(), outputs = new ArrayList<>(), probes = new ArrayList<>();
    private final List<String[]> cases = new ArrayList<>();
    private PrintWriter log;
    private int t, period;
    private int second=-1;
    private volatile boolean done;
    private volatile String shot;
    private final boolean gallery=Files.isRegularFile(Path.of("gallery.txt"));
    private List<String> commands;
    private static BlockPos pos(String[] p) {
        return new BlockPos(Integer.parseInt(p[1]),Integer.parseInt(p[2]),Integer.parseInt(p[3]));
    }
    static String read(ServerLevel w, List<BlockPos> list) {
        StringBuilder sb = new StringBuilder();
        for(var p:list) {
            var st = w.getBlockState(p);
            if(st.is(Blocks.REDSTONE_LAMP)) sb.append(st.getValue(BlockStateProperties.LIT)?'1':'0');
            else if(st.is(Blocks.REDSTONE_WIRE)) sb.append(Integer.toHexString(st.getValue(BlockStateProperties.POWER)));
            else if(st.is(Blocks.LEVER)) sb.append(st.getValue(BlockStateProperties.POWERED)?'1':'0');
            else if(st.is(Blocks.COMPARATOR) && w.getBlockEntity(p) instanceof ComparatorBlockEntity b)
                sb.append(Integer.toHexString(b.getOutputSignal()));
            else if(st.hasProperty(BlockStateProperties.LIT)) sb.append(st.getValue(BlockStateProperties.LIT)?'f':'0');
            else if(st.hasProperty(BlockStateProperties.POWERED)) sb.append(st.getValue(BlockStateProperties.POWERED)?'f':'0');
            else if(!st.isAir()) sb.append(Integer.toHexString(w.getBestNeighborSignal(p)));
            else sb.append('?');
        }
        return sb.toString();
    }
    public void onInitializeClient(){
        if(Files.isRegularFile(Path.of("shots.json"))) {
            Shots.start();
            return;
        }
        if(!gallery && Files.isRegularFile(Path.of("lab.json"))) {
            Harness.start();
            return;
        }
        try {
            commands=Files.readAllLines(Path.of("place.mcfunction"));
            second=commands.indexOf("# @settle");
            Meter.init();
            for(String cmd:Files.readAllLines(Path.of("inspect.mcfunction")))
                if(cmd.startsWith("setblock "))Meter.include(pos(cmd.split(" ")));
            for(String line: Files.readAllLines(Path.of("test.txt"))){
                String[] a=line.split(" ");
                switch(a[0]){
                    case "in" -> inputs.add(pos(a));
                    case "out" -> outputs.add(pos(a));
                    case "probe" -> probes.add(pos(a));
                    case "wait" -> period=Integer.parseInt(a[1]);
                    case "test" -> cases.add(a);
                }
            }
            log=new PrintWriter(Files.newBufferedWriter(Path.of("samples.csv")),true);
            log.println("tick,inputs,expected,observed,cell_power_hex,status");
        } catch(Exception e){ throw new RuntimeException(e); }
        ServerTickEvents.START_SERVER_TICK.register(s->Meter.serverTick(t+1));
        ServerTickEvents.END_SERVER_TICK.register(s->{
            if(done || s.getPlayerList().getPlayers().isEmpty())return;
            var w=s.overworld();
            var player=s.getPlayerList().getPlayers().getFirst();
            try{
                ++t;
                if(gallery){
                    if(t==50){
                        player.setGameMode(net.minecraft.world.level.GameType.SPECTATOR);
                        for(var p:inputs){
                            var st=w.getBlockState(p);
                            if(!st.getValue(BlockStateProperties.POWERED))
                                ((LeverBlock)st.getBlock()).pull(st,w,p,player);
                        }
                        player.teleportTo(w,23.6,59.8,-3.5,Set.of(),90f,-3f,false);
                    }
                    if(t==130)shot="panel";
                    if(t==160)player.teleportTo(w,13,84,21,Set.of(),143f,30f,false);
                    if(t==230)shot="stack";
                    if(t==265)done=true;
                    return;
                }
                if(t==50 || (second>=0 && t==50+period)){
                    var src=s.createCommandSourceStack().withSuppressedOutput();
                    var phase=second<0 ? commands : t==50 ? commands.subList(0,second)
                            : commands.subList(second+1,commands.size());
                    for(String cmd:phase) if(!cmd.isBlank()&&!cmd.startsWith("#"))
                        s.getCommands().performPrefixedCommand(src,cmd);
                    if(t==50)s.tickRateManager().requestGameToSprint((cases.size()+3)*period);
                }
                int dt=t-50-(second<0 ? period : 2*period);
                if(dt<0)return;
                int i=dt/period;
                if(i>=cases.size()){
                    if(dt%period==0){
                        try(var dump=new PrintWriter(Files.newBufferedWriter(Path.of("readback.txt")))){
                            for(String cmd:Files.readAllLines(Path.of("inspect.mcfunction")))if(cmd.startsWith("setblock ")){
                                BlockPos p=pos(cmd.split(" "));
                                dump.println(p.toShortString()+" "+w.getBlockState(p));
                            }
                        }
                        log.close();Meter.close();
                        done=true;
                    }
                    return;
                }
                var vec=cases.get(i);
                if(dt%period==0){
                    Meter.begin(w,t);
                    for(int j=0;j<inputs.size();j++){
                        var p=inputs.get(j);
                        var st=w.getBlockState(p);
                        if(st.getValue(BlockStateProperties.POWERED)!=(vec[1].charAt(j)=='1'))
                            ((LeverBlock)st.getBlock()).pull(st,w,p,player);
                    }
                } else if(dt%period==period-1){
                    Meter.endTick();Meter.finish(i);
                    var actual=read(w,outputs);
                    var drive=read(w,inputs);
                    log.println(t+","+drive+","+vec[2]+","+actual+","+read(w,probes)+","+
                        (vec[1].equals(drive)&&vec[2].equals(actual)?"PASS":"FAIL"));
                }
                Meter.endTick();
            }catch(Throwable e){e.printStackTrace();log.println("ERROR,"+e);log.close();done=true;}
        });
        ClientTickEvents.END_CLIENT_TICK.register(m->{
            if(done)m.stop();
            if(gallery && m.player!=null){
                if(!m.gui.hud.isHidden())m.gui.hud.toggle();
                if(shot!=null){
                    String name=shot;
                    shot=null;
                    net.minecraft.client.Screenshot.grab(m.gameDirectory,name+".png",
                        m.gameRenderer.mainRenderTarget(),1,txt->System.out.println("Saved "+name));
                }
            }
        });
    }
}
