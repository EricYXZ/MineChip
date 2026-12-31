"""Two-bank nibble memory with explicit level storage and independent word selectors.

Four bits travel on one physical comparator channel. In a two-read array
the first sense line is also the forward-only write bus during WE. The
enable is asserted before CLK and held across the complete write aperture.
"""

from __future__ import annotations

from tools.weave3_micro.meter import require
from .geometry import BASE, Tiles, E, W, N, S
from . import wallclock


def _transpose(b):
    """Exchange the X/Z axes to bring all capture drops to a common orientation."""
    def pos(p):
        return p[2],p[1],p[0]

    def turn(s):
        kind,sep,attrs = s.partition("[")
        if not sep:
            return s
        face={"east":"south","west":"north","south":"east","north":"west"}
        tokens = attrs[:-1].split(",")
        return kind + "[" + ",".join(("facing="+face[x[7:]] if x.startswith("facing=")
                                        else x) for x in tokens) + "]"

    b.blocks={pos(p):turn(s) for p,s in b.blocks.items()}
    b.late=list(map(pos,b.late))
    b.pins={key:pos(p) for key,p in b.pins.items()}
    b.probes={key:pos(p) for key,p in b.probes.items()}
    b.outputs=list(map(pos,b.outputs))


class Memory(Tiles):
    STRIDE = 8
    PITCH = 8
    OFFSET = 9

    def __init__(self, depth, width, reads):
        super().__init__()
        require(depth==16 and width in (4,8,16,32) and reads in (1,2),"unsupported memory frame")
        self.depth,self.width,self.reads=depth,width,reads
        self.aw=(depth-1).bit_length()
        self.lanes=width//4
        self.rows=depth//2
        self.tail=(self.rows-1)*self.STRIDE
        self.capture_levels=[j*self.PITCH+2 for j in range(self.lanes)]

    def decoder(self, bus, output_height, dz, off, *, write=False, share=False):
        """Collect low-bit mismatches once and add the high literal at each fork."""
        rail=output_height-6
        start=-8
        lines={}
        for i,x in enumerate((-6,-2,2)):
            self.block(x,start,rail-2)
            self.pin((bus,i),x,start,rail-2,side=N)
            self.rise(x,start,rail-2,2)
            self.bend_up(x,start,E,rail-2)
            self.bend_up(x+1,start,E,rail-1)
            for polarity in (0,1):
                a=x+2*polarity
                lines[i,polarity]=a
                last=max(k for k in range(self.rows) if k>>i&1==polarity)
                self.wire(a,start,S,last*self.STRIDE+dz-start,rail,bit=True)
        extras=[]
        if write:
            self.block(-8,start,rail)
            self.pin("clk",-8,start,rail,side=N)
            extras.append(-8)
        if write or share:
            self.wire(6,start,S,self.tail+dz-start,rail,bit=True)
            extras.append(6)
        if write:
            self.wire(-8,start,S,self.tail+dz-start,rail,bit=True)
        # The two high address literals feed opposite halves of the array.
        front=start-4
        h=rail+2
        self.block(0,front,h)
        self.pin((bus,3),0,front,h,side=N)
        self.wire(0,front,W,8,h,bit=True)
        self.rise(-8,front,h,2)
        self.wire(0,front,E,6,h,bit=True)
        self.bend_up(6,front,E,h)
        self.bend_up(7,front,E,h+1)
        for s in (-1,1):
            self.wire(s*8,front,S,self.tail+dz-front,h+2,bit=True)
        for row in range(self.rows):
            z=row*self.STRIDE+dz
            cols=[lines[i,row>>i&1] for i in range(3)]+extras
            for x in cols:
                self.put(x,z,"redstone_torch",rail+1)
            self.block(0,z,h)
            for x in (min(cols),max(cols)):
                self.block(x,z,h)
                self.wire(x,z,W if x>0 else E,abs(x),h,bit=True,end=False)
            self.rise(0,z,h,4)
            for s in (-1,1):
                self.put(8*s,z,"redstone_torch",h+3)
                self.wire(0,z,(s,0),self.OFFSET+off,output_height,bit=True)

    def controls(self):
        self.y=BASE
        if self.reads==2:
            self.block(6,-8,-36)
            self.pin("we",6,-8,-36,side=N)
            self.rise(6,-8,-36,20)
            self.decoder("r0",-28,4,1,share=True)
            # D is admitted on WE, not on the later word aperture.
            self.rise(6,-8,-16,12)
            self.line([(6,-8),(6,-12),(4,-12)],-4,bit=True)
            self.bend_up(4,-12,W,-4)
            self.bend_up(3,-12,W,-3)
            self.rise(2,-12,-2,2+(self.lanes-1)*self.PITCH)
        else:
            self.block(6,-8,-16)
            self.pin("we",6,-8,-16,side=N)
        self.decoder("r"+str(self.reads-1),-20,-2,5)
        self.decoder("wa",-10,2,3,write=True)
        highest=(self.lanes-1)*self.PITCH
        for row in range(self.rows):
            z=row*self.STRIDE
            for s in (-1,1):
                x=(self.OFFSET+1)*s
                # Both controls are descendants of the same word line.
                # Feedback reconnects before the slower data-side inhibit.
                self.wire(x,z+2,N,2,-10,bit=True)
                self.bend_up(x,z,N,-10)
                self.bend_up(x,z-1,N,-9)
                self.rise(x,z-2,-8,highest+8)
                self.rise(x+2*s,z+2,-10,highest+10)
                self.rise(x+4*s,z-2,-20,highest+20)
                if self.reads==2:
                    self.rise(x,z+4,-28,highest+28)

    def cell(self, row, j, s, z):
        """One strong junction and a four-comparator feedback loop."""
        def x(k):
            return s*(self.OFFSET+k)
        self.diode(x(1),z-1,S,delay=4)
        self.tap(("write",row,j),self.diode(x(1),z,(s,0),sub=True))
        self.tap(("q",row,j),self.block(x(2),z))
        self.diode(x(3),z+1,N,delay=1)
        self.tap(("feedback",row,j),self.diode(x(3),z,(-s,0),sub=True))
        self.line([(x(2),z),(x(2),z-2),(x(4),z-2),(x(4),z)])
        self.diode(x(5),z-1,S,delay=1)
        self.tap(("read",self.reads-1,row,j),self.diode(x(5),z,(s,0),sub=True))
        if self.reads==2:
            self.wire(x(2),z,S,2)
            self.diode(x(1),z+3,N,delay=1)
            self.tap(("read",0,row,j),self.diode(x(1),z+2,(-s,0),sub=True))

    def digit(self,j):
        self.y=BASE+j*self.PITCH
        self.dac(0,-16,E,"d",4*j)
        self.tap(("data",j),self.point(-1,-16))
        if self.reads==2:
            self.wire(0,-16,S,4,end=False)
            self.diode(1,-12,W,delay=1)
            self.tap(("inlet",j),self.diode(0,-12,S,sub=True))
            self.block(0,-11)
            self.wire(0,-11,S,3)
        else:
            self.wire(0,-16,S,8)
        for bank,s in enumerate((-1,1)):
            inner,outer=s*self.OFFSET,s*(self.OFFSET+6)
            self.wire(0,-8,(s,0),self.OFFSET)
            self.wire(inner,-8,S,8+self.tail+(6 if self.reads==2 else 0))
            if self.reads==2:
                self.wire(inner,self.tail+6,(-s,0),abs(inner),end=s<0)
            # The input for the return track is the first active sense gate.
            self.block(outer,0)
            length=self.tail+(14 if self.reads==2 else 6)
            self.wire(outer,0,S,length)
            self.wire(outer,length,(-s,0),abs(outer),end=s<0)
            for i in range(self.rows):
                self.cell(bank*self.rows+i,j,s,i*self.STRIDE)
        output=[]
        if self.reads==2:
            self.wire(0,self.tail+6,N,2)
            output.append(self.receiver(self.tail+4,-1,0,j))
        self.wire(0,length,S,2)
        output.append(self.receiver(length+2,1,self.reads-1,j))
        return output

    def receiver(self, start, d, port, lane):
        """Take four successive residues, then synchronously sample one word."""
        forward=(0,d)
        self.tap(("bus",port,lane),self.point(0,start-d))
        for idx,weight in enumerate((8,4,2)):
            z=start+d*4*idx
            self.diode(1,z,E)
            self.diode(2,z,E)
            self.ref(3,z-d,weight)
            self.diode(3,z,forward,sub=True)
            self.diode(3,z+d,forward,delay=1)
            self.ref(4,z+2*d,weight)
            self.diode(3,z+2*d,W,sub=True)
            self.block(2,z+2*d)
            self.diode(1,z+2*d,W)
            self.diode(0,z+d,forward)
            self.tap(("adc",port,lane,weight),self.diode(0,z+2*d,forward,sub=True))
            self.diode(0,z+3*d,forward)
            self.block(0,z+4*d)
        self.diode(0,start+13*d,forward)
        self.block(0,start+14*d)
        self.diode(1,start+14*d,E)
        self.block(2,start+14*d)
        center=start+6*d
        for side in (N,S):
            self.wire(3,center,side,6,2,bit=True)
        outputs=[]
        for k in range(4):
            z=start+4*k*d
            self.rise(2,z+2*d,0,4)
            self.rise(3,z,2,2)
            self.diode(3,z+d,forward,4,delay=4-abs(z-center)//2)
            self.diode(3,z+2*d,E,4,delay=1,late=True)
            outputs.append(self.put(4,z+2*d,"redstone_lamp",4))
        return list(reversed(outputs))

    def build(self):
        self.controls()
        outputs=[[] for _ in range(self.reads)]
        for j in range(self.lanes):
            for port,row in enumerate(self.digit(j)):
                outputs[port].extend(row)
            if self.reads==2:
                for s in (-1,1):
                    z=self.tail+10
                    self.line([(5,z),(5,z+s*12),(3,z+s*12)],2,bit=True)
        self.outputs=sum(outputs,[])
        _transpose(self)
        self.y=BASE
        if self.reads==1:
            wallclock.install(self,self.tail+14,7,self.capture_levels)
        else:
            wallclock.install(self,self.tail+10,9,self.capture_levels)
        keys=[("d",i) for i in range(self.width)]
        for port in ["wa",*("r"+str(i) for i in range(self.reads))]:
            keys.extend((port,i) for i in range(self.aw))
        self.inputs=[self.pins[k] for k in [*keys,"we","clk","capture"]]
        return self


def build(depth=16,width=8,reads=1):
    return Memory(depth,width,reads).build()
