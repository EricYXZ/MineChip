module mux_pair(input [3:0] data,input [1:0] index,output chosen,output opposite);
wire [3:0] rotated={data[1:0],data[3:2]};
assign chosen=data[index]; assign opposite=rotated[index];
endmodule
