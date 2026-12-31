package eda;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;

/** Standalone synthetic admission fixture. No Minecraft or game classes. */
public final class VoltageMonitorSelfTest {
    private static final int[][] INPUT = {
        {1,0,15}, {2,0,15}, {2,15,15}, {2,15,0}, {10,15,0}
    };
    private static final String[] Q = {"001001","100001","100101","100100","110100"};

    private static void check(boolean ok) {
        if (!ok) throw new AssertionError("passive monitor invariant violated");
    }

    private static final class Sensor implements VoltageMonitor.Source {
        int frame;
        int reads;

        @Override public int read(int index, VoltageMonitor.Point p, char kind) {
            check(index==reads++ && "ARB".charAt(index)==kind);
            return INPUT[frame][index];
        }
    }

    public static void main(String[] args) throws Exception {
        Path base = Files.createDirectory(Path.of(args[0]));
        Path plan = base.resolve("contacts.txt");
        Files.writeString(plan,VoltageMonitor.FORMAT+" 6 3 "+"0".repeat(64)+"\n"+
                "A 1 2 3 2 0 4 1\nR 3 -1 0 3\nB -7 99 6 5\n",
                StandardCharsets.US_ASCII,StandardOpenOption.CREATE_NEW);
        Sensor source = new Sensor();
        try (var v=new VoltageMonitor(plan,base.resolve("synthetic.csv"),source)) {
            for (int i=0; i<INPUT.length; i++) {
                source.frame=i;
                source.reads=0;
                v.capture(10+i,i==0 ? -1 : (i-1)/2,(i&1)==0);
                check(v.stateBits(10+i).equals(Q[i]) && v.stateBits(10+i).equals(Q[i]));
                check(v.level(10+i,new VoltageMonitor.Point(1,2,3))==INPUT[i][0]);
                check(source.reads==3);
                try {
                    v.stateBits(9+i);
                    throw new AssertionError("stale read accepted");
                } catch (IllegalStateException expected) {
                    check(source.reads==3);
                }
            }
        }
        source.frame=0;
        source.reads=0;
        boolean poisoned=false;
        try (var v=new VoltageMonitor(plan,base.resolve("duplicate.csv"),source)) {
            v.capture(10,-1,true);
            try {
                v.capture(10,0,true);
                throw new AssertionError("duplicate GT accepted");
            } catch (IllegalStateException expected) {
                check(source.reads==3);
                poisoned=true;
            }
        } catch (IOException expected) {
            check(poisoned);
        }
        check(poisoned);
    }
}
