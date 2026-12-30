"""Black-box a real, clocked CPU board with a separate coordinate/queue game."""

from collections import deque
from copy import deepcopy
from functools import cache
import hashlib

import pytest

from examples.snake import build, cpu, machine
from rededa import rv32_assembler

RESET, PAUSE, UP, RIGHT, DOWN, LEFT, WRAP, SEED = (1 << bit for bit in range(8))
MOVES = {RIGHT: (1, 0), DOWN: (0, 1), LEFT: (-1, 0), UP: (0, -1)}


def index(point):
    x, y = point
    return 16 * y + x


def xy(address):
    return address % 16, address // 16 % 16


def neighbour(point, direction):
    x, y = point
    dx, dy = MOVES[direction]
    return (x + dx) % 16, (y + dy) % 16


class QueueGame:
    """Reference state keeps the full body, tail first. No RTL shift register."""

    def __init__(self, keys):
        self.cells = deque([(4, 7), (5, 7), (6, 7)])
        self.heading = RIGHT
        self.food = (6, 5) if keys & SEED else (8, 7)
        self.planting = self.lost = self.won = False
        self.rejected = 0

    def lamps(self):
        lit = set(self.cells)
        if not self.planting and not self.won:
            assert self.food not in lit
            lit.add(self.food)
        return sum(1 << index(point) for point in lit)

    def choose(self, keys):
        head = self.cells[-1]
        choice = next((key for key in MOVES if key & keys), self.heading)
        if neighbour(head, choice) == self.cells[-2]:
            choice = self.heading
        dest = neighbour(head, choice)
        across = any(abs(a - b) > 1 for a, b in zip(head, dest, strict=True))
        return dest, choice, across and not (keys & WRAP)

    def move(self, sample, keys):
        dest, direction, wall = sample
        # The old tail is vacated on this very move.
        if wall or (dest in self.cells and dest != self.cells[0]):
            self.lost = True
            return
        self.heading = direction
        self.cells.append(dest)
        if dest != self.food:
            self.cells.popleft()
        else:
            self.won = len(self.cells) == 32
            self.planting = not self.won
            self.food = xy(index(dest) + (53 if keys & SEED else 37))

    def plant(self):
        if self.food in self.cells:
            self.rejected += 1
            self.food = xy(index(self.food) + 17)
        else:
            self.planting = False


def route_to(game, target):
    """Plan from the independent queue alone, keeping the entire body off limits."""
    queue = deque([(game.cells[-1], [])])
    visited = {*game.cells, game.food}
    while queue:
        point, path = queue.popleft()
        for key in MOVES:
            dest = neighbour(point, key)
            if dest == target:
                return [*path, key]
            if dest not in visited:
                visited.add(dest)
                queue.append((dest, [*path, key]))
    raise AssertionError("reference player trapped")


@cache
def power_on():
    """Compile the signed gate evaluator once. Keep this instance unclocked."""
    return machine.Board()


class Player:
    """Drive only the eight pins. Observe the lamp word and CPU bus on every edge."""

    def __init__(self, words=None, *, cached=False):
        self.cached = cached
        if cached:
            assert words is None
            source = cpu.PROGRAM.with_name("cached.S").read_text(encoding="utf-8")
            words = rv32_assembler.assemble(source).words
        self.board = deepcopy(power_on())
        if words is not None:
            self.board.words = words
        self.game = None
        self.expect = 0x10C
        self.sample = None
        self.controls = []

    def tick(self, keys):
        self.controls.append(keys)
        board = self.board
        count = len(board.bus)
        lights = board.edge(keys)
        event = board.bus[-1] if len(board.bus) != count else None
        game = self.game
        if board.edges == 1 or keys & RESET:
            assert not event
            self.game, self.sample, self.expect = None, None, 0x10C
        elif game and game.planting:
            # Fruit placement drains before the next CPU bus transaction.
            assert not event
            game.plant()
        elif keys & PAUSE or (game and (game.lost or game.won)):
            assert not event
        elif event:
            edge, write, addr, value = event
            assert edge == board.edges and addr == self.expect
            assert write == (addr in (0x108, 0x10C))
            if addr == 0x10C:
                assert value == 0
                self.game = QueueGame(keys)
                self.expect = 0x100
            elif addr == 0x100:
                assert value == index(game.cells[-1])
                self.expect = 0x104
            elif addr == 0x104:
                self.sample = game.choose(keys)
                assert value == (index(self.sample[0]) - index(game.cells[-1])) % 256
                self.expect = 0x108
            else:
                assert value == index(self.sample[0])
                game.move(self.sample, keys)
                self.expect = 0x104 if self.cached else 0x100
        game = self.game
        assert lights == (game.lamps() if game else 0), f"lamp mismatch at edge {board.edges}"
        if game:
            assert board.read("head") == index(game.cells[-1])
            assert board.read("tail") == index(game.cells[0])
            assert board.read("span") + 2 == len(game.cells)
            assert board.read("food") == index(game.food)
            assert board.read("growing") == game.planting
            assert board.read("dead") == game.lost
            assert board.read("won") == game.won
            assert board.read("trail") == tuple(MOVES).index(game.heading)
        assert board.read("alive") == bool(game and not game.lost and not game.won)
        return event[2] if event else None

    def until(self, addr, keys=0):
        # Bound every wait, including the branch flush at the end of the ROM.
        for _ in range(32):
            if self.tick(keys) == addr:
                return
        pytest.fail(f"no MMIO 0x{addr:03x} by edge {self.board.edges}")

    def boot(self, keys=0):
        self.until(0x10C, keys)

    def step(self, keys=0):
        self.until(0x108, keys)
        for _ in range(33):
            if not self.game.planting:
                return
            self.tick(keys)
        pytest.fail("fruit allocation did not finish")

    def frozen(self, keys):
        old = self.board.read("led"), len(self.board.bus)
        for _ in range(22):
            self.tick(keys)
        assert old == (self.board.read("led"), len(self.board.bus))


def test_machine_matches_board_and_assembled_program():
    signed = machine.MACHINE.read_bytes()
    assert machine.encoded() == signed
    metadata = power_on().m
    assert (
        metadata["controls"]
        == list(build.CONTROLS)
        == ["reset", "pause", "up", "right", "down", "left", "wrap", "seed"]
    )
    assert (metadata["width"], metadata["height"], metadata["goal"]) == (16, 16, 32)
    image = cpu.image()
    assert metadata["program_sha256"] == hashlib.sha256(image.hex().encode("ascii")).hexdigest()
    assert tuple(int(x, 16) for x in metadata["words"]) == image.words


def test_pause_before_and_after_direction_read_and_no_uturn():
    p = Player()
    p.boot()
    p.until(0x100)
    p.frozen(PAUSE | DOWN)
    p.until(0x104, LEFT)
    p.frozen(PAUSE | UP)
    p.step(DOWN)  # Too late to alter this move. LEFT would have reversed the neck.
    assert p.game.cells[-1] == (7, 7)
    p.step()
    assert list(p.game.cells) == [(5, 7), (6, 7), (7, 7), (8, 7)]
    assert p.game.food == (13, 9)
    p.step(DOWN)
    p.step(UP)
    assert p.game.cells[-1] == (8, 9)


def test_restart_with_another_seed_then_change_it_before_eating():
    p = Player()
    p.boot()
    p.until(0x104, DOWN)
    p.tick(RESET | PAUSE | SEED)
    p.boot(SEED)
    assert p.game.food == (6, 5)
    p.step(SEED | UP)
    p.until(0x104, SEED)
    p.step()  # Release seed after sampling the direction but before the store.
    assert p.game.food == (11, 7)
    p.tick(RESET)
    p.boot(SEED)
    p.step(UP | SEED)
    p.step(SEED)
    assert p.game.food == (11, 8)
    p.tick(RESET)
    p.boot()
    assert p.game.food == (8, 7)


def test_moving_into_vacated_tail_is_legal_but_hitting_body_stops_until_reset():
    p = Player()
    p.boot()
    for key in (0, 0, DOWN, LEFT):
        p.step(key)
    old_tail = p.game.cells[0]
    p.step(UP)
    assert p.game.cells[-1] == old_tail and not p.game.lost
    p.tick(RESET)
    p.boot()
    for key in [RIGHT] * 7 + [DOWN, DOWN, RIGHT, DOWN, LEFT]:
        p.step(key)
    assert len(p.game.cells) == 5
    p.step(UP)
    assert p.game.lost
    p.frozen(WRAP | LEFT)
    p.tick(RESET)
    p.boot()
    p.step(DOWN)
    assert p.game.cells[-1] == (6, 8)


@pytest.mark.parametrize(
    "direction,approach,other_side",
    [(RIGHT, 9, (0, 7)), (DOWN, 8, (6, 0)), (UP, 7, (6, 15)), (LEFT, 6, (15, 8))],
)
def test_all_four_borders_latch_wrap_on_direction_read(direction, approach, other_side):
    p = Player()
    for option in (0, WRAP):
        p.boot()
        if direction == LEFT:
            p.step(DOWN)
        for _ in range(approach):
            p.step(direction)
        p.until(0x104, direction | option)
        p.step(option ^ WRAP)
        if option:
            assert p.game.cells[-1] == other_side and not p.game.lost
        else:
            assert p.game.lost
            p.frozen(WRAP)
            p.tick(RESET)


@pytest.mark.parametrize("cached,win,jump", [(False, 3172, 61), (True, 2719, 62)])
def test_cpu_driven_win_with_occupied_food_retry_across_repeated_rom_loops(cached, win, jump):
    p = Player(cached=cached)
    p.boot(WRAP)
    game = p.game

    def go(point):
        for direction in route_to(game, point):
            p.step(WRAP | direction)

    for fruit in range(29):
        if fruit == 14:
            # Cross the next fruit's proposed position just before eating.
            # It must be rejected while that segment is still on the board.
            go(xy(index(game.food) + 37))
        go(game.food)
        assert len(game.cells) == 4 + fruit
    assert game.won and game.rejected == 1
    assert p.board.read("led").bit_count() == 32
    writes = [edge for edge, _, addr, _ in p.board.bus if addr == 0x108]
    assert (len(writes), writes[-1]) == (223, win)
    assert sum(a == 0x100 for _, _, a, _ in p.board.bus) == (1 if cached else 223)
    p.frozen(UP)
    assert sum(addr == jump * 4 for _, addr, _ in p.board.fetches) > 10
    assert sum(addr == 0x10C for _, _, addr, _ in p.board.bus) == 1
    p.tick(RESET)
    p.boot()
    assert len(p.game.cells) == 3
    from examples.snake import victory
    from examples.snake.console import sequence

    if cached:
        recorded = [mask for n, mask in sequence(victory.cached_controls()) for _ in range(n)]
        assert p.controls[: win + 22] == recorded
    else:
        assert p.controls == [mask for n, mask in sequence(victory.controls()) for _ in range(n)]


def test_cached_head_wraps_as_a_byte_and_reloads_after_restart():
    p = Player(cached=True)
    p.boot(WRAP)
    for _ in range(9):
        p.step(WRAP | DOWN)
    assert p.game.cells[-1] == (6, 0)
    p.until(0x104, RIGHT)
    p.frozen(PAUSE | UP)
    p.step(LEFT)
    assert p.game.cells[-1] == (7, 0)
    p.tick(RESET)
    p.boot(SEED)
    p.step(UP)
    assert p.game.cells[-1] == (6, 6)
    assert [v for _, _, a, v in p.board.bus if a == 0x100] == [118, 118]


def test_every_lamp_turns_on_and_off_on_a_single_serpentine_walk():
    p = Player()
    p.boot(WRAP)
    visited = {p.game.cells[-1]}
    ever_on = always_on = p.board.read("led")
    for row in range(16):
        turns = ([DOWN] if row else []) + [LEFT if row % 2 else RIGHT] * 15
        for key in turns:
            p.step(WRAP | key)
            assert not (p.game.lost or p.game.won)
            visited.add(p.game.cells[-1])
            ever_on |= p.board.read("led")
            always_on &= p.board.read("led")
    assert len(visited) == ever_on.bit_count() == 256
    assert always_on == 0


def test_short_rom_executes_the_same_game_with_a_different_jump_cadence():
    source = cpu.PROGRAM.with_name("short.S").read_text(encoding="utf-8")
    image = rv32_assembler.assemble(source)
    a, b = Player(), Player(image.words)
    a.boot()
    b.boot()
    for key in (0, 0, UP, UP, LEFT, LEFT, DOWN, DOWN):
        a.step(key)
        b.step(key)
        assert a.board.read("led") == b.board.read("led")
    for player, interval in ((a, 14), (b, 17)):
        assert player.board.bus[0][0] == 7
        writes = [edge for edge, _, addr, _ in player.board.bus if addr == 0x108]
        assert writes == [21 + i * interval for i in range(8)]
    assert [event[1:] for event in b.board.bus] == [event[1:] for event in a.board.bus]


def test_no_motion_without_store_even_with_live_clock_fetch_and_controls():
    # Replace only the ROM input. Neither image can write a new head.
    idle = "hold: jal x0, hold\n.pad 64, addi x0, x0, 0\n"
    for boot in (False, True):
        source = ("sw x0, 0x10c(x0)\n" if boot else "") + idle
        p = Player(rv32_assembler.assemble(source).words)
        if boot:
            p.boot()
        for key in (RIGHT, UP, LEFT, DOWN):
            p.frozen(key | WRAP)
        assert len(p.board.fetches) > 10
        assert len(p.board.bus) == int(boot)
        assert p.board.read("led").bit_count() == (4 if boot else 0)


def test_pending_fruit_finishes_during_pause_but_reset_cancels_it():
    p = Player()
    for command in (PAUSE, RESET | PAUSE):
        p.boot()
        p.step()
        p.until(0x108)
        assert p.game.planting and p.board.read("led").bit_count() == 4
        p.tick(command)
        if command == PAUSE:
            assert not p.game.planting and p.board.read("led").bit_count() == 5
            p.frozen(PAUSE)
            p.tick(RESET)
        else:
            assert p.game is None and p.board.read("led") == 0
            p.boot()
