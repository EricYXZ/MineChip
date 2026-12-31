package eda;

import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.zip.CRC32;

/**
 * Standalone opt-in reader for the server thread. No actuator or answer API.
 * Call capture once after installation settles and once after every active GT.
 * All state and overlapping legacy probes in that GT must use the cached view.
 * No background thread, scheduling, control mutation or timing compensation.
 */
public final class VoltageMonitor implements AutoCloseable {
    public static final String FORMAT = "minechip/voltage-monitor-1";
    private static final String COLUMNS = "gt,vector,mark,analog_reads,binary_reads,delta,q_crc32,observed_q";
    private static final char[] HEX = "0123456789abcdef".toCharArray();

    public record Point(int x, int y, int z) {}

    @FunctionalInterface
    public interface Source {
        int read(int index, Point point, char kind);
    }

    private record Entry(char kind, Point point, int[] slots) {}

    private final BufferedWriter out;
    private final Thread owner = Thread.currentThread();
    private final Source source;
    private final List<Entry> entries = new ArrayList<>();
    private final Map<Point,Integer> index = new HashMap<>();
    private final CRC32 crc = new CRC32();
    private final byte[] bits;
    private final int[] levels;
    private boolean failed;
    private boolean closed;
    private long lastGT = -1;
    private int lastVector = -1;
    private boolean previousSample;
    private String snapshot;

    private static int integer(String text) {
        int v = Integer.parseInt(text);
        if (!Integer.toString(v).equals(text)) throw new IllegalArgumentException("noncanonical integer");
        return v;
    }

    private static String sha256(byte[] input) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(input));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    public VoltageMonitor(Path manifest, Path trace, Source source) throws IOException {
        this(manifest,trace,source,null);
    }

    public VoltageMonitor(Path manifest, Path trace, Source source, String approvedDigest) throws IOException {
        this.source = Objects.requireNonNull(source);
        byte[] data = Files.readAllBytes(manifest);
        String digest = sha256(data);
        if (approvedDigest!=null && !approvedDigest.equals(digest))
            throw new IOException("unapproved voltage contact map");
        String text = new String(data, StandardCharsets.US_ASCII);
        if (!text.endsWith("\n") || text.indexOf('\r') >= 0)
            throw new IOException("voltage plan must have canonical LF lines");
        String[] lines = text.substring(0,text.length()-1).split("\n",-1);
        String[] h = lines[0].split(" ",-1);
        if (h.length!=4 || !h[0].equals(FORMAT) || !h[3].matches("[0-9a-f]{64}"))
            throw new IOException("wrong voltage manifest");
        int width = integer(h[1]), count = integer(h[2]);
        if (count<=0 || count!=lines.length-1 || width<count || width>4L*count)
            throw new IOException("incomplete voltage manifest");
        boolean[] used = new boolean[width];
        for (int i=0; i<count; i++) {
            String[] row = lines[i+1].split(" ",-1);
            if (row[0].length()!=1 || "ARB".indexOf(row[0].charAt(0))<0)
                throw new IOException("unknown contact type");
            char kind = row[0].charAt(0);
            int size = kind=='A' ? 4 : 1;
            if (row.length!=size+4) throw new IOException("wrong slot width");
            Point point = new Point(integer(row[1]),integer(row[2]),integer(row[3]));
            if (index.putIfAbsent(point,i)!=null) throw new IOException("duplicate physical Q entity");
            int[] slots = new int[size];
            for (int j=0; j<size; j++) {
                int slot = integer(row[4+j]);
                if (slot<0 || slot>=width || used[slot]) throw new IOException("invalid or shared Q slot");
                used[slot] = true;
                slots[j] = slot;
            }
            entries.add(new Entry(kind,point,slots));
        }
        for (boolean bit : used) if (!bit) throw new IOException("missing Q slot");
        bits = new byte[width];
        levels = new int[count];
        Arrays.fill(levels,-1);
        out = Files.newBufferedWriter(trace,StandardCharsets.US_ASCII,
                                     StandardOpenOption.CREATE_NEW,StandardOpenOption.WRITE);
        try {
            out.write(FORMAT+" "+digest+"\n"+COLUMNS+"\n");
            out.flush();
        } catch (IOException e) {
            out.close();
            throw e;
        }
    }

    /**
     * Start with vector -1 and sample=true. Each following phase consists of
     * zero or more ordinary ticks and its final sample, with no GT omitted.
     * A failing or partial read poisons this attempt. Retrying is forbidden.
     */
    public void capture(long gt, int vector, boolean sample) throws IOException {
        if (Thread.currentThread()!=owner) throw new IllegalStateException("not the owning server thread");
        if (closed || failed) throw new IllegalStateException("reader no longer active");
        failed = true;
        boolean start = lastGT<0;
        if (gt<0 || (start ? (vector!=-1 || !sample) :
                        (gt!=lastGT+1 || vector<0 || vector!=(previousSample ? lastVector+1 : lastVector))))
            throw new IllegalStateException("missing, repeated or reordered frame");
        StringBuilder delta = new StringBuilder();
        int analog = 0, binary = 0;
        for (int i=0; i<entries.size(); i++) {
            Entry entry = entries.get(i);
            int value = source.read(i,entry.point(),entry.kind());
            if (value<0 || value>15 || (entry.kind()!='A' && value!=0 && value!=15))
                throw new IllegalStateException("invalid physical Q amplitude");
            if (entry.kind()=='A') analog++; else binary++;
            if (value==levels[i]) continue;
            if (delta.length()>0) delta.append(' ');
            delta.append(i).append('=').append(HEX[value]);
            levels[i] = value;
            for (int j=0; j<entry.slots().length; j++)
                bits[entry.slots()[j]] = (byte)('0'+((value>>>j)&1));
        }
        if (delta.length()>0) snapshot = null;
        if (snapshot==null && sample) snapshot = new String(bits,StandardCharsets.US_ASCII);
        crc.reset();
        crc.update(bits);
        String check = HexFormat.of().toHexDigits((int)crc.getValue());
        String mark = start ? "start" : sample ? "sample" : "tick";
        out.write(gt+","+vector+","+mark+","+analog+","+binary+","+delta+","+check+","+
                  (sample ? snapshot : "")+"\n");
        if (sample) out.flush();
        lastGT = gt;
        lastVector = vector;
        previousSample = sample;
        failed = false;
    }

    private void requireFrame(long gt) {
        if (Thread.currentThread()!=owner || failed || closed || gt<0 || gt!=lastGT)
            throw new IllegalStateException("uncaptured, stale or invalid Q frame");
    }

    public String stateBits(long gt) {
        requireFrame(gt);
        if (snapshot==null) snapshot = new String(bits,StandardCharsets.US_ASCII);
        return snapshot;
    }

    public boolean covers(Point p) {
        return index.containsKey(p);
    }

    public int physicalCount() {
        return entries.size();
    }

    public int logicalWidth() {
        return bits.length;
    }

    public int level(long gt, Point p) {
        requireFrame(gt);
        Integer i = index.get(p);
        if (i==null) throw new IllegalArgumentException("unregistered state probe");
        return levels[i];
    }

    @Override public void close() throws IOException {
        if (closed) return;
        closed = true;
        out.close();
        if (failed || !previousSample || lastVector<0)
            throw new IOException("incomplete voltage trace");
    }
}
