// Pixel arithmetic with a single shared adder per channel.
// op 00/01 saturates add/sub, 10/11 selects max/min.
module raster_lane #(parameter W=8)(
  input wire [W-1:0] a, b,
  input wire [1:0] op,
  output wire [W-1:0] pixel,
  output wire clipped
);
  wire sub = |op;
  wire [W-1:0] rhs = b ^ {W{sub}};
  wire [W:0] value = a + rhs + sub;
  wire choose_a = value[W] ^ op[0];
  assign clipped = !op[1] && choose_a;
  assign pixel = op[1] ? (choose_a ? a : b) :
                 clipped ? {W{!op[0]}} : value[W-1:0];
endmodule

module raster #(parameter LANES=4, W=8)(
  input wire [LANES*W-1:0] a,b,
  input wire [1:0] op,
  output wire [LANES*W-1:0] pixel,
  output wire [LANES-1:0] clipped
);
  for(genvar lane=0;lane<LANES;lane=lane+1) begin: channels
    raster_lane #(.W(W)) blend(
      .a(a[lane*W +: W]), .b(b[lane*W +: W]), .op(op),
      .pixel(pixel[lane*W +: W]), .clipped(clipped[lane])
    );
  end
endmodule
