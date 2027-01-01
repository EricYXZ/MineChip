"""Independent RTL reference vectors from Icarus Verilog."""

import random
import subprocess


def reference(path, top, ports, out, limit):
    """Port bits are ordered by declaration, LSB first inside each port."""
    ins, outs, signals, bindings = [], [], [], []
    for name, (direction, bits) in ports.items():
        is_in = direction == "In"
        kind = "reg" if is_in else "wire"
        signals.append(f"{kind} [{len(bits) - 1}:0] p_{name};")
        bindings.append(f".{name}(p_{name})")
        (ins if is_in else outs).append("p_" + name)
    n = sum(len(b) for d, b in ports.values() if d == "In")
    m = sum(len(b) for d, b in ports.values() if d == "Out")
    if not m:
        raise ValueError("no output port")
    rng = random.Random(2604)
    words = list(range(min(limit, 1 << n)))
    if len(words) < 1 << n:
        words = [0, (1 << n) - 1] + [rng.getrandbits(n) for _ in range(limit - 2)]
        words = list(dict.fromkeys(words))
        while len(words) < limit:
            x = rng.getrandbits(n)
            if x not in words:
                words.append(x)
    labels = [format(v, f"0{n}b")[::-1] if n else "" for v in words]
    tb = [
        "module __rededa_test;",
        *signals,
        f"{top} dut({','.join(bindings)});",
        "initial begin",
    ]
    for a in labels:
        if n:
            tb.append(
                "{" + ",".join(ins[::-1]) + "} = " + str(n) + "'b" + a[::-1] + ";"
            )
        tb.append('#1 $display("EDA %b", {' + ",".join(outs[::-1]) + "});")
    tb += ["$finish;", "end", "endmodule"]
    (out / "tb.sv").write_text("\n".join(tb), encoding="utf8")
    (out / "input.sv").write_bytes(path.read_bytes())
    for cmd in [
        [
            "iverilog",
            "-g2012",
            "-s",
            "__rededa_test",
            "-o",
            "oracle.vvp",
            "input.sv",
            "tb.sv",
        ],
        ["vvp", "oracle.vvp"],
    ]:
        r = subprocess.run(
            cmd, cwd=out, capture_output=True, text=True, errors="replace", timeout=60
        )
        if r.returncode:
            raise ValueError(r.stderr or r.stdout)
    results = [x[4:][::-1] for x in r.stdout.splitlines() if x.startswith("EDA ")]
    if len(results) != len(labels) or any(
        len(a) != m or set(a) - set("01") for a in results
    ):
        raise ValueError("RTL simulation failed or returned X/Z")
    return list(zip(labels, results))
