module led_invert(input [3:0] data, input blank, output [3:0] lights);
    assign lights = ~data & {4{~blank}};
endmodule
