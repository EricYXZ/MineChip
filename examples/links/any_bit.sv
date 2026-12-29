module any_bit #(parameter WIDTH=3)(input [WIDTH-1:0] value, output hit);
    assign hit = |value;
endmodule
