module negabs5(input [4:0] sample,output [4:0] magnitude,output overflow);
assign magnitude=sample[4] ? (~sample + 5'd1):sample;
assign overflow=sample==5'b10000;
endmodule
