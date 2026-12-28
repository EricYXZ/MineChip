module decode3x8(input [2:0] bank, input enable, output [7:0] select);
    assign select = enable ? (8'h01 << bank) : 8'h00;
endmodule
