module mute(input req, input disable_lamp, output lamp);
    assign lamp = req & ~disable_lamp;
endmodule
