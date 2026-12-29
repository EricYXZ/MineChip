// The same request can light either active-high or active-low panels.
module polarity(input req, input invert, output lamp);
    assign lamp = req ^ invert;
endmodule
