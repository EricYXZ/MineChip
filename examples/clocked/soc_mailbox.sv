// Set load only after stopping both oscillators and waiting for the board
// to settle. Opposite grants protect the held word from asynchronous reads.
module soc_mailbox(
    input send_clk, receive_clk, load, data,
    output reg sent, received
);
    always_ff @(posedge send_clk)
        if (load) sent <= sent ^ data;
    always_ff @(posedge receive_clk)
        if (!load) received <= sent;
endmodule
