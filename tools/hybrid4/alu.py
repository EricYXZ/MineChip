"""Carry-propagating strength limbs. Independent gates observe both masked rails."""

from __future__ import annotations

from tools.weave3_micro.meter import require
from .geometry import BASE, E, N, S, W, Tiles

PITCH = 8


class Alu(Tiles):
    def __init__(self, width, variant=3):
        super().__init__()
        require(variant in (1,2,3), "unknown ALU variant")
        self.variant = variant
        require(width >= 4 and width % 4 == 0, "whole nibble required")
        self.width, self.count = width, width//4
        self.last = BASE+(self.count-1)*PITCH

    def carry_in(self):
        self.y = BASE-PITCH
        self.block(8, 0)
        self.pin("cin", 8, 0)
        self.block(18, 0)
        self.pin("sub", 18, 0, side=E)
        self.wire(18, 0, W, 6, bit=True)
        self.xor_pair(8, 0)
        self.rise(4, 0, 0, 4)
        self.rise(18, 0, 0, 4)

    def operand(self, j):
        if self.variant>=3:
            return self.short_operand(j)
        self.dac(0,0,E,"a",4*j)
        self.dac(28,0,W,"b",4*j)
        self.tap((j,"a"), self.point(-1,0))
        self.tap((j,"b"), self.point(29,0))
        # Subtraction uses B as the threshold. Addition uses the complement.
        self.wire(28,0,N,6)
        self.wire(28,-6,W,10,end=False)
        self.wire(28,0,S,5,end=False)
        self.ref(29,5)
        self.diode(28,5,W,sub=True)
        self.block(27,5)
        self.wire(27,5,W,4)
        self.wire(23,5,S,3)
        self.wire(23,8,W,5,end=False)
        self.wire(18,0,N,6,-4,bit=True)
        self.bend_up(18,-6,N,-4)
        self.bend_up(18,-7,N,-3)
        self.rise(18,-8,-2,2)
        self.wire(18,0,S,10,-4,bit=True)
        self.rise(18,10,-4,4)
        for z, toward, channel in ((-6,S,"raw"), (8,N,"complement")):
            self.diode(18,z-toward[1],toward,delay=1)
            self.tap((j,channel), self.diode(18,z,W,sub=True))
            self.block(17,z)
            self.line([(17,z),(12,z),(12,0)],end=(z<0))
        self.wire(12,0,W,4)
        self.tap((j,"threshold"), self.point(9,0))
        if j+1<self.count:
            self.rise(18,0,-4,PITCH)

    def short_operand(self, j):
        """Two straight arms sharing a four-site return to the diamond."""
        self.dac(0,0,E,"a",4*j)
        self.dac(22,0,W,"b",4*j)
        self.tap((j,"a"),self.point(-1,0))
        self.tap((j,"b"),self.point(23,0))
        self.line([(22,0),(22,-4),(15,-4)],end=False)
        self.wire(22,0,S,4,end=False)
        self.ref(23,4)
        self.diode(22,4,W,sub=True)
        self.block(21,4)
        self.wire(21,4,W,6,end=False)
        self.wire(18,0,W,3,-4,bit=True)
        self.wire(15,0,N,4,-4,bit=True)
        self.bend_up(15,-4,N,-4)
        self.bend_up(15,-5,N,-3)
        self.rise(15,-6,-2,2)
        self.wire(15,0,S,6,-4,bit=True)
        self.rise(15,6,-4,4)
        for z,toward,channel in ((-4,S,"raw"),(4,N,"complement")):
            self.diode(15,z-toward[1],toward,delay=1)
            self.tap((j,channel),self.diode(15,z,W,sub=True))
            self.block(14,z)
            self.line([(14,z),(10,z),(10,0)],end=z<0)
        self.wire(10,0,W,2)
        self.tap((j,"threshold"),self.point(9,0))
        if j+1 < self.count:
            self.rise(18,0,-4,PITCH)

    def controls(self, j):
        # A single incoming carry supplies the two unit-valued corrections,
        # the carry lookahead and the final high-arm mask.
        self.tap((j,"cin"),self.point(4,0,-4))
        self.wire(4,0,E,6,-4,bit=True)
        self.line([(10,0),(10,-10),(5,-10)],-4,bit=True)
        self.rise(5,-10,-4,4)
        self.line([(10,0),(10,10),(7,10)],-4,bit=True)
        self.bend_up(7,10,W,-4)
        self.bend_up(6,10,W,-3)
        self.rise(5,10,-2,2)
        self.line([(4,0),(-20,0),(-20,2)],-4,bit=True)
        self.rise(-20,2,-4,4)
        self.rise(4,0,-4,4)
        self.wire(4,0,S,2,bit=True)
        self.rise(4,2,0,4)

    def carry_out(self, j):
        # P and Q are exclusive. Generate on P>0, propagate iff Q==0.
        self.rise(4,-5,0,4)
        self.rise(4,5,0,4)
        self.wire(4,-5,S,5,4,bit=True)
        self.line([(4,5),(6,5),(6,1),(4,1)],4,bit=True,end=False)
        self.tap((j,"propagate"),self.diode(4,1,N,4,sub=True))
        self.tap((j,"cout"),self.point(4,0,4))

    def result(self, j):
        p,q = self.diamond(0,0,8,3)
        self.tap((j,"p"),p)
        self.tap((j,"q"),q)
        for v,label in ((-1,"low"),(1,"residue")):
            self.wire(4,5*v,(0,v),3,end=False)
            self.ref(6,8*v,1)
            self.diode(5,9*v,(0,-v),delay=1)
            self.tap((j,"unit"+str(v)),self.diode(5,8*v,W,sub=True))
            self.tap((j,label),self.diode(4,8*v,(0,v),sub=True))
            self.block(4,9*v)

        # Reconstruct the sign near the merge on the same plane, independently
        # of the upper carry wire that advances the next digit.
        self.line([(4,-5),(-20,-5),(-20,0)],bit=True)
        self.line([(4,5),(-18,5),(-18,1),(-20,1)],bit=True,end=False)
        self.tap((j,"local_prop"),self.diode(-20,1,N,sub=True))
        self.line([(-20,0),(-24,0),(-24,8)],bit=True,end=False)
        self.tap((j,"local_carry"),self.point(-24,7))
        self.wire(4,9,W,25,end=False)
        self.ref(-21,10)
        self.diode(-21,9,N,sub=True)
        self.block(-21,8)
        self.wire(-21,8,W,3,end=False)
        self.tap((j,"high"),self.diode(-24,8,W,sub=True))
        self.block(-25,8)
        self.line([(-25,8),(-28,8),(-28,0)])
        self.line([(4,-9),(-28,-9),(-28,0)],end=False)
        self.wire(-28,0,W,4)
        self.tap((j,"sum"),self.point(-31,0))
        self.wire(-30,0,N,2,bit=True,end=(j==0))
        self.tap((j,"nonzero"),self.point(-30,-2))
        if j+1<self.count:
            self.rise(-30,-2,0,PITCH)

    def slices(self):
        self.carry_in()
        for j in range(self.count):
            self.y = BASE+PITCH*j
            self.operand(j)
            self.controls(j)
            self.result(j)
            self.carry_out(j)
        return self

    def decode(self, limb):
        """Successive physical ADC residues. The data receivers sit above them."""
        for i, weight in enumerate((8,4,2)):
            x = -32 - 4*i
            self.diode(x,1,S)
            self.diode(x,2,S)
            self.ref(x+1,3,weight)
            self.diode(x,3,W,sub=True)
            self.diode(x-1,3,W,delay=1)
            self.ref(x-2,4,weight)
            self.diode(x-2,3,N,sub=True)
            self.block(x-2,2)
            self.diode(x-2,1,N)
            self.diode(x-1,0,W)
            self.tap((limb,"adc"+str(weight)),self.diode(x-2,0,W,sub=True))
            self.diode(x-3,0,W)
            self.block(x-4,0)
        self.diode(-45,0,W)
        self.block(-46,0)
        self.diode(-46,1,S)
        self.block(-46,2)
        for i in range(4):
            self.rise(-34-4*i,2,0,4)

    def parity(self, a, b, dest, height, z_out=0):
        """Real full-swing exclusive-or with unequal input coordinates."""
        x,z = a
        u,v = b
        mid=(x+u)//2
        for d, rear, side in ((-1,a,b),(1,b,a)):
            t = min(z,v)-2 if d < 0 else max(z,v)+2
            self.line([rear,(rear[0],t),(mid,t)],height,bit=True)
            self.line([side,(side[0],t+d),(mid,t+d)],height,bit=True,end=False)
            self.diode(mid,t+d,(0,d),height,sub=True)
            self.block(mid,t+2*d,height)
            self.line([(mid,t+2*d),(dest,t+2*d),(dest,z_out)],height,bit=True,end=d<0)
        return self.point(dest,z_out,height)

    def early_parity(self):
        """Precompute the sign correction while the ADC and carry chain settle."""
        self.y=self.last
        self.rise(4,0,4,4)
        self.rise(18,0,-4,12)
        sb = 27 if self.variant>=3 else 33
        for x in (-5,sb):
            self.wire(x,1,S,2,bit=True)
            self.rise(x,3,0,4)
            self.wire(x,3,S,7,4,bit=True)
            self.rise(x,10,4,4)
        self.rise(-34,2,4,16)
        self.rise(-30,-2,0,4)
        self.wire(-30,-2,W,12,4,bit=True)
        self.rise(-42,-2,4,14)
        self.bend_up(-42,-2,S,18)
        self.bend_up(-42,-1,S,19)
        self.wire(-42,0,S,2,20,bit=True)
        self.tap("a_xor_b",self.parity((-5,10),(sb,10),-22,8,10))
        self.wire(-22,10,W,2,8,bit=True)
        self.wire(-24,10,N,10,8,bit=True)
        self.rise(-24,0,8,4)
        self.tap("borrow_or_carry",self.parity((4,0),(18,0),0,8))
        self.wire(0,0,W,16,8,bit=True)
        self.rise(-16,0,8,4)
        self.line([(-16,0),(-16,-6),(-46,-6)],8,bit=True)
        self.rise(-46,-6,8,12)
        self.wire(-46,-6,S,8,20,bit=True)
        self.tap("sign_mask",self.parity((-24,0),(-16,0),-28,12,2))
        self.rise(-28,2,12,4)
        self.tap("overflow",self.parity((-34,2),(-28,2),-38,16))
        self.rise(-38,0,16,4)
        self.wire(-38,0,S,2,20,bit=True)

    def flags(self):
        """Borrow is active high. V = sign(A) xor sign(B) xor sign(S) xor C/B."""
        self.y=self.last
        self.rise(4,0,4,4)
        self.rise(18,0,-4,12)
        for x,height in ((-5,8),(33,12)):
            self.wire(x,1,S,2,bit=True)
            self.rise(x,3,0,height)
        self.rise(-34,2,4,8)
        self.rise(-30,-2,0,4)
        self.wire(-30,-2,N,12,4,bit=True)
        self.rise(-30,-14,4,8)
        self.tap("r_xor_a",self.parity((-34,2),(-5,3),-39,8))
        self.tap("borrow_or_carry",self.parity((4,0),(18,0),0,8))
        self.rise(-39,0,8,8)
        self.rise(0,0,8,8)
        self.tap("b_xor_c",self.parity((0,0),(33,3),-4,12))
        self.rise(-4,0,12,4)
        self.tap("overflow",self.parity((-39,0),(-4,0),-46,16))

        self.wire(-34,2,N,10,12,bit=True)
        self.rise(-34,-8,12,8)
        self.wire(-30,-14,W,12,12,bit=True)
        self.rise(-42,-14,12,6)
        self.bend_up(-42,-14,S,18)
        self.bend_up(-42,-13,S,19)
        self.line([(0,0),(0,-10),(-38,-10)],16,bit=True)
        self.rise(-38,-10,16,4)
        self.rise(-46,0,16,4)
        for x,z in ((-34,-8),(-38,-10),(-42,-12),(-46,0)):
            self.wire(x,z,S,2-z,20,bit=True)

    def capture(self):
        self.y=BASE
        # All banks have the same physical aperture. Additional delay in
        # lower taps absorbs the propagation time of the vertical spine.
        total = (self.count-1)*PITCH + 16
        length = max(6, 2*((total//2+2)//3))
        z = 3+length
        levels=[*(PITCH*i for i in range(self.count)),total]
        if self.variant==1:
            self.block(-38,z,2)
            self.pin("capture",-38,z,2,side=S)
            self.rise(-38,z,2,total)
        else:
            from .wallclock import install
            install(self,-38,10,[h+2 for h in levels])
        ends=[]
        for j,h in enumerate(levels):
            if self.variant==1:
                self.wire(-38,z,N,length,h+2,bit=True,extra=(total-h)//2)
            else:
                self.wire(-38,6,N,3,h+2,bit=True)
            self.wire(-38,3,W,6,h+2,bit=True)
            self.wire(-38,3,E,6,h+2,bit=True)
            row=[]
            for i in range(4):
                x=-32-4*i
                self.rise(x,3,h+2,2)
                self.diode(x-1,3,W,h+4,delay=4-abs(x+38)//2)
                self.diode(x-2,3,S,h+4,delay=1,late=True)
                row.append(self.put(x-2,4,"redstone_lamp",h+4))
            if j==self.count:
                ends.extend([row[1],row[2],row[0],row[3]] if self.variant==1
                            else [row[3],row[2],row[0],row[1]])
            else:
                ends.extend(reversed(row))
        self.outputs=ends

    def build(self):
        self.slices()
        for j in range(self.count):
            self.y=BASE+PITCH*j
            self.decode(j)
        if self.variant==1:
            self.flags()
        else:
            self.early_parity()
        self.capture()
        self.inputs=[self.pins[k,i] for k in "ab" for i in range(self.width)]
        self.inputs.extend(self.pins[k] for k in ("sub","cin","capture"))
        return self
