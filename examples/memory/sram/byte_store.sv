// Parameterized byte bank. Ports are intentionally declared out of order.
// The physical compiler finds control, address, data and row roles from behavior.
module byte_store #(parameter AW=4, parameter DW=8) (
    input  wire [DW-1:0] write_data,
    output wire [DW-1:0] read_data,
    input  wire          write_clock,
    input  wire [AW-1:0] location,
    input  wire          store
);
    reg [DW-1:0] bytes [0:(1<<AW)-1];
    always @(posedge write_clock)
        if (store) bytes[location] <= write_data;
    assign read_data = bytes[location];
endmodule
