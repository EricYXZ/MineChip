// Flip all lanes together. Each bit is also available as a separate hard-macro pin.
module bus12(input [11:0] payload, input invert, output [11:0] result);
    assign result = payload ^ {12{invert}};
endmodule
