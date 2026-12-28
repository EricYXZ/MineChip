// Eight-phase crossing display for a Minecraft model. One phase per edge.
// lamps[2:0] = north/south, lamps[5:3] = east/west. Each is {R,Y,G}.
module traffic_lights(input wire clk, reset, output logic [5:0] lamps);
    logic [2:0] phase;
    always_ff @(posedge clk) begin
        if (reset) begin
            phase <= 0;
            lamps <= 6'b100_100;
        end else begin
            phase <= phase + 1'b1;
            case (phase)
                0,1: lamps <= 6'b100_001;
                2:   lamps <= 6'b100_010;
                4,5: lamps <= 6'b001_100;
                6:   lamps <= 6'b010_100;
                default: lamps <= 6'b100_100;
            endcase
        end
    end
endmodule
