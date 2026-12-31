"""Isolated transaction guard for a version-pinned native MESH implementation.

Only a temporary copy is compiled. No installed source, cached router, normal
compiler entry point or placement is modified. The cold first pass has no
snapshot to fall back to. On subsequent passes a failed reattachment rolls
back the complete removed group, including every owner, parent, reference
count and source XOR. No retry, extra turn or solver budget is introduced.
"""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import subprocess

from minechip.paths import NATIVE
from rededa.synth import toolchain

from .mesh_cut import require


BASE = "b26e4aaae777ace10a73f1f5507c3d2991c79f5aa661d8b03ad62266bec2d840"


_TRANSACTION = r"""
    int txPass=0,txRollbacks=0;
    struct Tx {
        vector<int> group,installed;
        vector<vector<int>> previous;
        vector<array<int,2>> ownership;
    };
    template<class Iter> Tx pullGroup(Iter first,Iter last){
        Tx tx;
        if(txPass>1){
            tx.group.assign(first,last);
            tx.previous.reserve(tx.group.size());
            // Take all snapshots before removing the first shared prefix.
            for(int i:tx.group){
                const auto& e=edges[i];
                if(e.path.size()<2||e.path.front()!=e.a||e.path.back()!=e.b)
                    throw runtime_error("invalid prior transaction limb");
                tx.previous.push_back(e.path);
                sites(e,[&](int p,int id,int parent){
                    auto* c=cells[p].find(id);
                    if(!c||c->refs<1||c->parent!=parent)
                        throw runtime_error("invalid prior transaction claim");
                    tx.ownership.push_back({c->refs,c->sourceXor});
                });
            }
        }
        for(auto it=first;it!=last;++it)remove(edges[*it]);
        return tx;
    }
    void restoreGroup(const Tx& tx,int failed,bool branch,bool reverse){
        if(txPass<=1||tx.group.empty()||tx.group.size()!=tx.previous.size()
                ||tx.installed.size()>=tx.group.size())
            throw runtime_error("no prior transaction witness");
        for(int i:tx.installed)remove(edges[i]);
        for(size_t j=0;j<tx.group.size();++j){
            auto& e=edges[tx.group[j]];
            e.path=tx.previous[j];
            add(e);
        }
        size_t count=0;
        for(size_t j=0;j<tx.group.size();++j){
            const auto& e=edges[tx.group[j]];
            if(e.path!=tx.previous[j])throw runtime_error("rollback changed a route");
            sites(e,[&](int p,int id,int parent){
                auto* c=cells[p].find(id);
                if(!c||c->parent!=parent||count>=tx.ownership.size()
                    ||tx.ownership[count]!=array<int,2>{c->refs,c->sourceXor})
                    throw runtime_error("rollback changed a tree owner");
                ++count;
            });
        }
        if(count!=tx.ownership.size())throw runtime_error("incomplete rollback");
        ++txRollbacks;
        cerr<<"mesh-tx restore pass="<<txPass<<" part="<<(branch?"branch":"tree")
            <<" reverse="<<reverse<<" failed="<<failed<<" size="<<tx.group.size()
            <<" installed="<<tx.installed.size()<<" refs="<<count<<'\n';
    }
    void checkClaims(int over){
        // Recover counts from the actual paths after the pass. This also
        // detects an orphan on an attempted route outside the old footprint.
        int64_t claims=0,refs=0;
        int conflicts=0;
        for(const auto& e:edges){
            if(e.path.size()<2||e.path.front()!=e.a||e.path.back()!=e.b)
                throw runtime_error("transaction dropped a routed arc");
            ++epoch;
            sites(e,[&](int p,int id,int parent){
                if(seen[p]==epoch)throw runtime_error("transaction self contact");
                seen[p]=epoch;
                auto& cell=cells[p];
                if((cell.terminal&&cell.terminal!=id)||(parent< -1&&(cell.stop&2)))
                    throw runtime_error("invalid terminal or diode bed after transaction");
                for(auto& c:cell.uses)if(c.net==id){
                    if(c.parent!=parent)throw runtime_error("transaction parent changed");
                    ++c.auditRefs;
                    c.auditXor^=e.source;
                    ++refs;
                    return;
                }
                throw runtime_error("missing transaction owner");
            });
        }
        for(auto& cell:cells){
            conflicts+=max(0,int(cell.uses.size())-1);
            for(auto& c:cell.uses){
                if(c.refs<1||c.refs!=c.auditRefs||c.sourceXor!=c.auditXor)
                    throw runtime_error("transaction owner count mismatch");
                c.auditRefs=c.auditXor=0;
                ++claims;
            }
        }
        if(conflicts!=over)throw runtime_error("transaction waived congestion");
        cerr<<"mesh-tx audit pass="<<txPass<<" arcs="<<edges.size()<<" claims="<<claims
            <<" refs="<<refs<<" conflicts="<<conflicts<<" restored="<<txRollbacks<<'\n';
        txPass=txRollbacks=0;
    }
"""

_LIMBS = """        Tx tx=pullGroup(clean,tree.end());
        for(auto it=clean;it!=tree.end();++it){
            auto& e=edges[*it];
            if(!connect(e,tree,reverse?0:fixed++)){
                if(txPass<=1)throw runtime_error("isolated mesh branch "+to_string(*it));
                restoreGroup(tx,*it,true,reverse);
                return 0;
            }
            add(e);
            tx.installed.push_back(*it);
        }
"""

_TREE = """                int added=0;
                for(int i:tree){
                    auto& edge=edges[i];
                    if(!connect(edge,tree,reverse?0:added++)){
                        if(txPass<=1)throw runtime_error("isolated mesh contact "+to_string(i));
                        restoreGroup(tx,i,false,reverse);
                        routed-=int(tx.installed.size());
                        break;
                    }
                    add(edge);
                    tx.installed.push_back(i);
                    ++routed;
                }
"""


def patched(raw):
    """Refuse to transplant the guard onto an unreviewed implementation."""
    data = raw.replace(b"\r\n", b"\n")
    require(sha256(data).hexdigest() == BASE, "native transaction source version mismatch")
    pre, marker, mesh = data.decode("utf8").partition("struct Mesh {")
    require(marker and mesh, "no native directed solver")

    def edit(before, after):
        nonlocal mesh
        require(mesh.count(before) == 1, "ambiguous temporary source patch")
        mesh = mesh.replace(before, after)

    def section(start, end, replacement):
        tail = mesh.index(end, mesh.index(start))
        edit(mesh[mesh.index(start):tail], replacement)

    edit("struct Claim {int net,parent,refs,sourceXor;};",
         "struct Claim {int net,parent,refs,sourceXor; int auditRefs=0,auditXor=0;};")
    edit('            resume=true;\n            int64_t count=0;',
         '            throw runtime_error("transaction experiments require cold input");\n'
         '            int64_t count=0;')
    edit('                    if(strict)return false;\n'
         '                    throw runtime_error("self-intersecting mesh path");',
         '                    if(strict||txPass>1)return false;\n'
         '                    throw runtime_error("self-intersecting mesh path");')
    edit("    int repair(vector<int>& tree,bool reverse){",
         _TRANSACTION + "    int repair(vector<int>& tree,bool reverse){")
    section("        // A hot destination can force a forward wave",
            "        return int(tree.end()-clean);", _LIMBS)
    edit("            shifts=resume||turn>=min(5,rounds/2);",
         "            txPass=turn+1;\n            shifts=resume||turn>=min(5,rounds/2);")
    edit("                for(int i:tree)remove(edges[i]);\n                if(turn%5==0){",
         "                Tx tx=pullGroup(tree.begin(),tree.end());\n                if(turn%5==0){")
    section("                int added=0;\n                for(int i:tree){\n"
            "                    auto& edge=edges[i];\n"
            "                    if(!connect(edge,tree,reverse?0:added++))",
            "            }\n            int over=0;", _TREE)
    edit("            if(over<best){stale=0;best=over;}else ++stale;",
         "            checkClaims(over);\n"
         "            if(over<best){stale=0;best=over;}else ++stale;")
    return (pre + marker + mesh).encode("utf8")


def source():
    return patched((NATIVE / "compact.cpp").read_bytes())


def build(folder, data):
    """Compile one private binary. Do not consult or update the production cache."""
    root = Path(folder).resolve()
    require(root.is_dir() and not any(root.iterdir()), "expected a fresh compiler sandbox")
    require(data == source(), "changed temporary solver source")
    cpp = root / "transaction.cpp"
    with cpp.open("xb") as handle:
        handle.write(data)
    command = toolchain.compiler_command()
    via_wsl = len(command) > 1
    name = "transaction.exe" if os.name == "nt" and not via_wsl else "transaction"
    completed = subprocess.run([*command, *toolchain.FLAGS, "-o", name, cpp.name],
                               cwd=root, capture_output=True, timeout=150)
    require(completed.returncode == 0, completed.stderr.decode(errors="replace")[-1500:])
    require(cpp.read_bytes() == data and (root / name).is_file(), "missing temporary binary")
    return ([*command[:-1], "nice", "-n", "9", "./" + name] if via_wsl
            else [str(root / name)])
