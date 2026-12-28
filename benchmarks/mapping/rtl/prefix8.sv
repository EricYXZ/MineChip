// Three selected carry endpoints of an 8-bit parallel prefix graph.
// The logic is explicit in the common source, independent of adder inference.
module prefix8(input [7:0] a, b, input cin, output c2, c4, c8);
    wire [7:0] g = a & b;
    wire [7:0] p = a ^ b;
    wire [3:0] g2, p2;
    genvar i;
    for (i = 0; i < 4; i = i + 1) begin : pair
        assign g2[i] = g[2*i+1] | (p[2*i+1] & g[2*i]);
        assign p2[i] = p[2*i+1] & p[2*i];
    end
    wire [1:0] g4 = {g2[3] | (p2[3] & g2[2]), g2[1] | (p2[1] & g2[0])};
    wire [1:0] p4 = {p2[3] & p2[2], p2[1] & p2[0]};
    wire g8 = g4[1] | (p4[1] & g4[0]);
    wire p8 = p4[1] & p4[0];
    assign c2 = g2[0] | (p2[0] & cin);
    assign c4 = g4[0] | (p4[0] & cin);
    assign c8 = g8 | (p8 & cin);
endmodule
