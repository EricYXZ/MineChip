module mixed_word (
    input wire clk, take, push, seed, step,
    output wire [7:0] y
);
    reg [7:0] first [0:7];
    reg [7:0] second [0:7];
    reg [15:0] left, right;
    reg [7:0] result;
    wire [7:0] a = first[right[2:0]];
    wire [7:0] b = second[left[2:0]];

    assign y = result;
    always @(posedge clk) begin
        if (push) first[left[5:3]] <= right[15:8];
        if (step) second[right[5:3]] <= left[15:8];
        if (take) left <= {a ^ right[7:0], left[6:0], seed};
        if (take) right <= {b ^ left[7:0], right[6:0], seed};
        result <= a ^ b;
    end
endmodule
