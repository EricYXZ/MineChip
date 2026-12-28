// Index of the lowest numbered request, plus a validity flag.
module priority6(input [5:0] req, output valid, output [2:0] index);
    assign valid = |req;
    assign index = req[0] ? 3'd0 :
                   req[1] ? 3'd1 :
                   req[2] ? 3'd2 :
                   req[3] ? 3'd3 :
                   req[4] ? 3'd4 :
                   req[5] ? 3'd5 : 3'd0;
endmodule
