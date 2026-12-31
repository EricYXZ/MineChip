"""Barrel sockets remain independent under arbitrary programs, including unselected words."""
from copy import deepcopy

import pytest

from tools.hybrid4 import flash_protocol as protocol, lab_io as io, rom, rom_proof as proof
from tools.hybrid4.rom_extract import Extracted
from tools.hybrid4.rom_verify import integer_check


@pytest.mark.parametrize("width",(8,32))
def test_unrestricted_socket_and_both_program_images(width):
    b=rom.build(16,width)
    e=Extracted(b)
    assert len(e.inputs)==5 and e.read_tracks==width//4
    assert len(e.barrels)==4*width and len(e.banks)==width//2
    assert integer_check(e)["assignments"]==512
    pins,expected=proof.probes(b)
    assert len(set(pins))==2*width
    for program in protocol.programs(width):
        assert integer_check(e,program)["assignments"]==32
        for address in (0,7,8,15):
            drive=protocol.bits(address,4)+"1"
            bits=protocol.bits(program[address],width)
            states,levels=e.image(program,drive,bits)
            assert states.keys()==b.blocks.keys()
            assert set(e.comparators)==levels.keys()
            assert all("open=false" in states[p] for p in e.barrels)
            assert "".join(format(levels[q],"x") for q in pins)==expected(program,drive,bits)
            with pytest.raises(ValueError,match="readback"):
                e.image(program,drive,("1" if bits[0]=="0" else "0")+bits[1:])


@pytest.mark.parametrize("fault",("alias","transposed","open","mask","row","missing"))
def test_bad_socket_or_misdirected_data_fails(fault):
    board=deepcopy(rom.build(16,8))
    if fault=="alias":
        board.cells=(board.cells[1],*board.cells[1:])
    elif fault=="transposed":
        board.cells=(board.cells[1],board.cells[0],*board.cells[2:])
    elif fault=="open":
        board.blocks[board.cells[0][0]]="barrel[facing=up,open=true]"
    elif fault=="mask":
        m=board.probes["read",0,0]
        board.blocks[m]=board.blocks[m].replace("mode=subtract","mode=compare")
    elif fault=="row":
        board.inputs[1],board.inputs[0]=board.inputs[0],board.inputs[1]
    else:
        del board.blocks[board.cells[0][0]]
    with pytest.raises(ValueError):
        integer_check(Extracted(board))


def test_closed_receipt_does_not_replace_open_content(tmp_path):
    board=rom.build(16,8)
    first,other=protocol.programs(8)
    record=proof.certify(board,tmp_path,words=first)
    assert record["free_socket_bits"]==128 and record["checked_bits"]==512
    assert record["closed"]["program_sha256"]==io.sha(first)
    recovered=proof.load(tmp_path)
    assert proof.certify(recovered,tmp_path,words=first,replay=True)==record
    with pytest.raises(ValueError,match="changed"):
        proof.verify_image(recovered,other,tmp_path/"closed",replay=True)
