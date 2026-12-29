`include "threshold.svh"
module wide_request #(parameter W=`DEFAULT_W)(input [W-1:0] flags, output req);
    any_bit #(.WIDTH(W)) combine(.value(flags), .hit(req));
endmodule
