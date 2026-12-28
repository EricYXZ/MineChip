module window5(input [4:0] sample,input wide,output lo,hit,hi);
assign lo = sample < (wide ? 5'd5 : 5'd9);
assign hi = sample > (wide ? 5'd26 : 5'd19);
assign hit = ~lo & ~hi;
endmodule
