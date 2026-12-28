// A 13-entry ROM supplies the write data of a single-port 13x7 memory.
// External pins can choose distinct source and destination rows.
module rom_to_ram(
    input wire sysclk, load,
    input wire [3:0] index, addr,
    input wire [6:0] mask,
    output wire [6:0] value
);
    wire [6:0] pattern, saved;
    glyph13x7 lut(.addr(index), .data(pattern));
    store13x7 scratch(
        .clk(sysclk), .we(load), .addr(addr),
        .din(pattern ^ mask), .dout(saved)
    );
    assign value = saved ^ mask;
endmodule
