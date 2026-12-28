using System.Numerics;

namespace MineChip.Desktop.Views;

public enum SnakeDirection { Right = 0, Down = 1, Left = 2, Up = 3 }

/// <summary>One physical VexRiscv bus acknowledgement. PC and address are byte addresses.</summary>
public sealed record SnakeBus(long Edge, int Pc, bool Write, int Address, uint Data);

/// <summary>Cell id is row*16+column, top left is bit 0. Food=-1 means the fruit locator is busy.</summary>
public sealed record SnakeFrame(
    BigInteger Lamps, int Head, int Food, int Length, int Score, SnakeDirection Direction,
    bool Dead, bool Won, long Move, long Edges, int Pc, uint Instruction, IReadOnlyList<SnakeBus> Transactions);

/// <summary>The UI may only drive inputs. The actual CPU and display controller supply all game state.</summary>
public interface ISnakeMachine
{
    SnakeFrame Current { get; }
    string FirmwareName { get; }
    int Goal { get; }
    SnakeFrame Restart(bool wrap, bool alternateSeed);
    SnakeFrame Advance(SnakeDirection direction);
}
