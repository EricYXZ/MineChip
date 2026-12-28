// Population count of eight bits using a balanced sum of pair counts.
module popcount8(input [7:0] mask, output [3:0] count);
    wire [1:0] a = {1'b0, mask[0]} + {1'b0, mask[1]};
    wire [1:0] b = {1'b0, mask[2]} + {1'b0, mask[3]};
    wire [1:0] c = {1'b0, mask[4]} + {1'b0, mask[5]};
    wire [1:0] d = {1'b0, mask[6]} + {1'b0, mask[7]};
    wire [2:0] lo = {1'b0, a} + {1'b0, b};
    wire [2:0] hi = {1'b0, c} + {1'b0, d};
    assign count = {1'b0, lo} + {1'b0, hi};
endmodule
