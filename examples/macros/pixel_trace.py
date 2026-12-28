"""Reference model for the 8-bin, modulo-16 read-modify-write example."""
from pathlib import Path
import csv


def bits(n, width):
    return f"{n:0{width}b}"[::-1]


def make(out):
    out.mkdir(exist_ok=True, parents=True)
    q = [0] * 8
    rows = []
    def act(i, add=1, clear=0):
        if clear:
            q[i] = 0
        elif add:
            q[i] = (q[i]+1) % 16
        rows.append((f"{add}{clear}"+bits(i,3),bits(q[i],4)))
    # Interleave full carry propagation and wraparound in every row.
    for j in range(16):
        for k in range(8):
            act((5*k+3*j)%8)
    for i in range(8):
        for _ in range(i+1):
            act(i)
    act(0,1,1)
    act(2,0,1)
    for i in reversed(range(8)):
        act(i,0,0)
    with (out/"pixel_count.csv").open("w",encoding="ascii",newline="") as f:
        w=csv.writer(f)
        w.writerow(("inputs","expected"))
        w.writerows(rows)
    with (out/"pixel_count.readback.csv").open("w",encoding="ascii",newline="") as f:
        w=csv.writer(f)
        w.writerow(("drive","expected","expected_q"))
        for i in [*range(8),0]:
            w.writerow(("00"+bits(i,3)+"0",bits(q[i],4),"".join(bits(j,4) for j in q)))
    return q


if __name__=="__main__":
    print(make(Path(__file__).parent/"traces"))
