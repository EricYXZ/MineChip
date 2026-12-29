// A stable request trunk. Change one source input at a time on the rail link.
module request(input a, input b, output req);
    assign req = a | b;
endmodule
