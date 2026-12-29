// Two physical arms reconverge at the maximum selector.
module hex_join(
    input logic [3:0] level,
    output logic [3:0] floor_level, complement, result
);
    assign floor_level = level < 4'd3 ? 4'd0 : level - 4'd3;
    assign complement = ~level;
    assign result = floor_level > complement ? floor_level : complement;
endmodule
