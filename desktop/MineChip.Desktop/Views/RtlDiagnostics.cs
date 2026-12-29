using System.Text.RegularExpressions;

namespace MineChip.Desktop.Views;

/// <summary>Fast, advisory checks on the current buffer. Elaboration is authoritative.</summary>
internal static class RtlDiagnostics
{
    internal sealed record Issue(int Line,string Message);
    private static Regex Pattern(string pattern)=>new(pattern,
        RegexOptions.CultureInvariant|RegexOptions.NonBacktracking,TimeSpan.FromMilliseconds(150));
    private static readonly Regex Tokens=Pattern(
        @"//[^\r\n]*|/\*[\s\S]*?\*/|""(?:\\.|[^""\\\r\n])*""|[\(\)\[\]\{\}]|\b(?:begin|end|case|casex|casez|endcase|module|endmodule)\b");
    private static readonly Regex Declarations=Pattern(
        @"\b(?:input|output|wire|logic|reg)\s+(?:(?:wire|reg|logic|signed|unsigned)\s+)*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*(\w+)");
    private static readonly Regex Literals=Pattern(@"\b(\w+)\s*(?:<=|=)\s*(\d+)'[sS]?[bBoOhHdD][0-9a-fA-F_xXzZ?]+\s*;");
    private static readonly Regex Condition=Pattern(
        @"\b(?:always_comb|always\s*@\s*(?:\*|\(\s*\*\s*\)))\s*(?:begin\s+)?if\s*\([^;]*\)\s*\w+(?:\s*\[[^\]]+\])?\s*=\s*[^;]*;");
    private static readonly Regex Else=Pattern(@"^\s*else\b");
    private static readonly Dictionary<string,string> Pairs=new(){
        ["("]=")",["["]="]",["{"]="}",["begin"]="end",["module"]="endmodule",
        ["case"]="endcase",["casex"]="endcase",["casez"]="endcase"};

    internal static List<Issue> Analyze(string text,CancellationToken token)
    {
        var issues=new List<Issue>();
        if(text.Length==0||text.Length>1_048_576)return issues;
        var starts=new List<int>{0};
        for(int i=0;i<text.Length;i++)if(text[i]=='\n')starts.Add(i+1);
        void Mark(int index,string note)
        {
            int pos=starts.BinarySearch(index);
            if(issues.Count<64)issues.Add(new Issue(pos<0?~pos:pos+1,note));
        }
        try
        {
            var open=new Stack<(string Token,int Start)>();
            var clean=text.ToCharArray();
            foreach(Match match in Tokens.Matches(text))
            {
                token.ThrowIfCancellationRequested();
                string part=match.Value;
                if(part[0] is '/' or '"')
                {
                    for(int j=match.Index;j<match.Index+match.Length;j++)if(clean[j]!='\n')clean[j]=' ';
                }
                else if(Pairs.ContainsKey(part))open.Push((part,match.Index));
                else if(!open.TryPeek(out var item)||Pairs[item.Token]!=part)Mark(match.Index,$"未匹配的 {part}");
                else open.Pop();
            }
            foreach(var item in open.Take(32))Mark(item.Start,$"{item.Token} 缺少 {Pairs[item.Token]}");
            var code=new string(clean);
            var widths=new Dictionary<string,long>();
            foreach(Match m in Declarations.Matches(code))
                if(int.TryParse(m.Groups[1].Value,out int a)&&int.TryParse(m.Groups[2].Value,out int b))
                    widths[m.Groups[3].Value]=Math.Abs((long)a-b)+1;
            foreach(Match m in Literals.Matches(code))
                if(widths.TryGetValue(m.Groups[1].Value,out var width)&&int.TryParse(m.Groups[2].Value,out int bits)&&bits>width)
                    Mark(m.Index,$"{m.Groups[1].Value} 仅 {width} 位，{bits} 位常量会被截断");
            foreach(Match m in Condition.Matches(code))
                if(!Else.IsMatch(code.AsSpan(m.Index+m.Length)))
                    Mark(m.Index,"组合分支可能保留旧值，请检查默认赋值或 else 分支");
        }
        catch(RegexMatchTimeoutException){ /* Skip incomplete hints while typing a large buffer. */ }
        return issues.OrderBy(i=>i.Line).ToList();
    }

    // Only resolve already open translation units. Log content cannot open arbitrary paths.
    internal static (int Index,int Line)? FindLocation(string message,IReadOnlyList<string> names,bool eventSource=false)
    {
        for(int i=0;i<names.Count;i++)
        {
            string pattern=@"(?:^|[\\/\s:])"+Regex.Escape(names[i])+@":([1-9][0-9]*)(?=[:\s|]|$)";
            var match=Regex.Match(message,pattern,RegexOptions.CultureInvariant|RegexOptions.IgnoreCase);
            if(match.Success&&int.TryParse(match.Groups[1].Value,out int line))return(i,line);
        }
        if(eventSource&&names.Count==1)
        {
            // The independent event parser uses a stable virtual filename.
            // Map it only to the single source already loaded by this editor.
            var alias=Regex.Match(message,@"(?:^|[\\/\s:])(?:source|design)\.sv:([1-9][0-9]*)(?=[:\s|]|$)",
                RegexOptions.CultureInvariant|RegexOptions.IgnoreCase);
            if(alias.Success&&int.TryParse(alias.Groups[1].Value,out int line))return(0,line);
        }
        return null;
    }
}
