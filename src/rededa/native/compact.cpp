// Coupled multilayer routing and directed 3-D trees. C++17.
// Choose a row, its two occupied intervals and their shared launch contact.
// Three degrees of freedom differ from a single-conductor interval router:
// (1) A launch can slide through the gap between input and output terminals.
// (2) Two loads of one source must be on distinct lanes, and vice versa.
// (3) The initial tracks can come from a previous, slightly larger solution.
#include <algorithm>
#include <array>
#include <cstdint>
#include <functional>
#include <iostream>
#include <limits>
#include <queue>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>
using namespace std;
constexpr int INF=250000000, OFFSET=100000;
struct Shape {
    int lo=OFFSET, hi=-1, a=OFFSET, b=-1;
    int wire() const {return max(0,hi-lo+1)+max(0,b-a+1);}
    int projected() const {return max(0,max(hi,b)-min(lo,a)+1);}
};
struct Route:Shape {
    int launch=-1, bend=0;
};
struct Wire {
    int stage=0, pin=-1, fixed=-1, lane=-1, low=0, high=0;
    bool inv=false;
    vector<int> from,to,affected,peers;
    Route r;
};
struct Solution {
    int conflicts=INF, length=INF, projected=INF;
    vector<array<int,3>> coords;
};
struct Search {
    mt19937 rng;
    int n,nx,nz,depth,rounds,seed,verbose,pref,avoid,anneal,effort;
    int exchange, hdiv, heatPeriod;
    int relayRadius=0;
    bool restore=false;
    vector<vector<int>> byStage;
    vector<int> group;
    vector<Route> original;
    int area, penalty=22;
    vector<Wire> nets;
    vector<int> occupancy,price,memory,active,hot,blocked;
    // A buried register blocks a vertical contact, not the conductor
    // passing horizontally below it. Charge each link on its receiving end.
    vector<unsigned char> viaMask,hasMask;
    bool keepOut(int stage,int lane,int pin) const {
        return pref==3 && hasMask[stage] && viaMask[stage*area+lane*height(stage)+pin];
    }
    int viaCost(const Wire& w) const {
        if(pref!=3||!hasMask[w.stage])return 0;
        int hits=0;
        for(int i:w.from)hits+=int(keepOut(w.stage,w.lane,nets[i].lane));
        return hits;
    }
    Solution best;
    int width(int d) const {return (d&1)?nx:nz;}
    int height(int d) const {return (d&1)?nz:nx;}
    int base(const Wire& w) const {return (2*w.stage)*area+w.lane*height(w.stage);}
    void input(){
        if(!(cin>>n>>nx>>nz>>depth>>rounds>>seed>>verbose>>pref>>avoid>>anneal>>effort))
            throw runtime_error("missing header");
        if(!(cin>>exchange>>hdiv>>heatPeriod))throw runtime_error("missing exchange flags");
        if(n<=0||n>200000||nx<2||nz<2||nx>512||nz>512||depth<0||depth>1024||
           1LL*nx*nz*(depth+1)>6000000||rounds<1||rounds>50000||
           hdiv<1||heatPeriod<1||anneal<0||anneal>100000||avoid<0||avoid>100)
            throw runtime_error("grid out of range");
        // Mode 1 is the original sliding handoff. Mode 2 adds coupled
        // cell moves and optionally restores an independently checked seam.
        if(pref==2||pref==3){
            if(!(cin>>relayRadius>>restore)||relayRadius<1||relayRadius>512)
                throw runtime_error("invalid relay window");
        }
        nets.resize(n);area=nx*nz;byStage.resize(depth+1);
        int edges=0;
        for(int i=0;i<n;++i){
            Wire& w=nets[i];
            int cnt,v,inv;
            if(!(cin>>w.stage>>w.fixed>>w.pin>>inv>>w.lane>>w.low>>w.high>>cnt)||
               w.stage<0||w.stage>depth||w.fixed>=width(w.stage)||w.pin>=height(w.stage)||
               w.low<0||w.high>=width(w.stage)||w.low>w.high||cnt<0||cnt>n||
               (edges+=cnt)>3000000)
                throw runtime_error("bad wire record");
            w.inv=inv;
            byStage[w.stage].push_back(i);
            if(restore&&(w.lane<w.low||w.lane>w.high||(w.fixed>=0&&w.lane!=w.fixed)))
                throw runtime_error("warm contact outside its window");
            w.lane=w.fixed>=0?w.fixed:clamp(w.lane,w.low,w.high);
            for(int j=0;j<cnt;j++){
                if(!(cin>>v)||v<0||v>=i||nets[v].stage!=w.stage-1)
                    throw runtime_error("bad wiring dependency");
                w.from.push_back(v);nets[v].to.push_back(i);
            }
            if(restore){
                if(!(cin>>w.r.launch)||w.r.launch<0||w.r.launch>=height(w.stage))
                    throw runtime_error("invalid warm seam");
            }
            if(w.stage&&w.from.empty())throw runtime_error("floating net");
        }
        auto dedup=[](vector<int>& a){
            sort(a.begin(),a.end());a.erase(unique(a.begin(),a.end()),a.end());
        };
        long long interactions=0;
        for(const auto& w:nets){
            interactions+=w.from.size()*w.from.size()+w.to.size()*w.to.size();
            if(interactions>12000000)throw runtime_error("fanout limit exceeded");
        }
        for(int i=0;i<n;++i){
            Wire& w=nets[i];
            dedup(w.from);dedup(w.to);
            w.affected=w.from;
            w.affected.insert(w.affected.end(),w.to.begin(),w.to.end());
            for(int u:w.from)for(int peer:nets[u].to)if(peer!=i)w.peers.push_back(peer);
            for(int u:w.to)for(int peer:nets[u].from)if(peer!=i)w.peers.push_back(peer);
            dedup(w.peers);
            if(w.fixed<0&&(w.pin>=0||!w.affected.empty()))active.push_back(i);
        }
        const int length=2*(depth+1)*area;
        if(pref==3){
            int count;
            if(!(cin>>count)||count<0||count>length/2)throw runtime_error("invalid via map size");
            viaMask.assign(length/2,0);
            hasMask.assign(depth+1,0);
            for(int k=0;k<count;k++){
                int d,lane,t;
                if(!(cin>>d>>lane>>t)||d<=0||d>depth||lane<0||lane>=width(d)||t<0||t>=height(d))
                    throw runtime_error("via outside grid");
                hasMask[d]=viaMask[d*area+lane*height(d)+t]=1;
            }
        }
        occupancy.assign(length,0);price.assign(length,4);memory.assign(length,0);
        hot.resize(n);blocked.resize(max(nx,nz));rng.seed(seed);
    }
    Shape mandatory(const Wire& w) const {
        Shape s;
        for(int i:w.from){int v=nets[i].lane;s.lo=min(s.lo,v);s.hi=max(s.hi,v);}
        for(int i:w.to){int v=nets[i].lane;s.a=min(s.a,v);s.b=max(s.b,v);}
        if(w.pin>=0){s.a=min(s.a,w.pin);s.b=max(s.b,w.pin);}
        return s;
    }
    int sum(int b,int lo,int hi) const {
        int cost=0;
        for(int i=lo;i<=hi;++i)cost+=price[b+i];
        return cost;
    }
    int route(const Wire& w,const Shape& s,Route& r) const {
        int in=base(w), out=in+area;
        int constant=sum(in,s.lo,s.hi)+sum(out,s.a,s.b);
        if(pref==3)constant+=min(100,viaCost(w))*penalty*6;
        static_cast<Shape&>(r)=s;
        r.bend=0;
        if(s.hi<0){r.launch=w.pin>=0?w.pin:s.a;return constant;}
        if(!w.inv&&s.a<=s.hi&&s.lo<=s.b){
            r.launch=max(s.lo,s.a);
            return constant;
        }
        int bestcost=INF,launch=-1,bend=0;
        auto offer=[&](int t,int dir,int cost){
            if(cost<bestcost||(cost==bestcost&&t==w.r.launch)){
                bestcost=cost;launch=t;bend=w.inv?dir:0;
            }
        };
        if(s.b<0&&!w.inv){
            for(int k=s.lo;k<=s.hi;++k)offer(k,0,price[out+k]);
        }else{
            for(int dir:{-1,1}){
                if(!w.inv&&(dir<0?s.b>=s.lo:s.a<=s.hi))continue;
                int t=dir<0?s.lo:s.hi;
                if(w.inv)t+=dir;
                if(t<0||t>=height(w.stage))continue;
                int cost=w.inv?price[in+t]:0;
                if(s.b<0)cost+=price[out+t];
                else if(t<s.a)cost+=sum(out,t,s.a-1);
                else if(t>s.b)cost+=sum(out,s.b+1,t);
                offer(t,dir,cost);
                if(pref==0||s.b<0)continue;
                // Slide the seam. Each step adds one input voxel and frees
                // exactly one output voxel. Moving farther than the closest
                // output cannot help when every site price is positive.
                while(dir<0?t>s.b:t<s.a){
                    cost+=price[in+t+dir]-price[out+t];t+=dir;
                    offer(t,dir,cost);
                }
            }
        }
        if(launch<0){r.bend=2;r.launch=0;return INF;}
        r.lo=min(s.lo,launch);r.hi=max(s.hi,launch);
        r.a=min(s.a,launch);r.b=max(s.b,launch);
        r.bend=bend;r.launch=launch;
        return constant+bestcost;
    }
    void mark(int i,int delta){
        Wire& w=nets[i];Route& s=w.r;
        int j=base(w);
        for(int k=s.lo;k<=s.hi;++k){occupancy[j+k]+=delta;price[j+k]+=delta*penalty;}
        j+=area;
        for(int k=s.a;k<=s.b;++k){occupancy[j+k]+=delta;price[j+k]+=delta*penalty;}
    }
    void commit(int i){
        Wire& w=nets[i];route(w,mandatory(w),w.r);mark(i,1);
    }
    void relocate(int i,int temp){
        Wire& w=nets[i];
        int old=w.lane;
        mark(i,-1);
        for(int v:w.affected)mark(v,-1);
        if(avoid)for(int j:w.peers)++blocked[nets[j].lane];
        Shape mine=mandatory(w);
        int win=old;
        long long bestScore=numeric_limits<long long>::max();
        for(int a=w.low;a<=w.high;a++){
            w.lane=a;
            Route test;
            long long score=route(w,mine,test);
            if(avoid)score+=1LL*penalty*avoid*blocked[a];
            if(score-temp>bestScore)continue;
            for(int j:w.affected){
                Wire& other=nets[j];
                score+=route(other,mandatory(other),test);
                if(score-temp>bestScore)break;
            }
            if(temp)score-=rng()%temp;
            if(score<bestScore||(score==bestScore&&a==old)){bestScore=score;win=a;}
        }
        w.lane=win;
        if(avoid)for(int j:w.peers)--blocked[nets[j].lane];
        commit(i);
        for(int v:w.affected)commit(v);
    }
    bool swapLanes(int i,int j){
        Wire& a=nets[i];
        Wire& b=nets[j];
        int x=a.lane,y=b.lane;
        if(x==y||b.fixed>=0||y<a.low||y>a.high||x<b.low||x>b.high)return false;
        // Include the complete incident neighborhood exactly once. The
        // projected intervals of unaffected layers are invariant.
        group.clear();group.push_back(i);group.push_back(j);
        group.insert(group.end(),a.affected.begin(),a.affected.end());
        for(int v:b.affected)if(find(a.affected.begin(),a.affected.end(),v)==a.affected.end())group.push_back(v);
        original.clear();
        // The price is affine in occupancy. Charging each segment after
        // removal (or before insertion) counts each conflicting pair once.
        // Rejected exchanges restore both branch shapes and all site costs.
        long long before=0,after=0;
        for(int k:group){
            const auto& w=nets[k];
            const auto& s=w.r;
            original.push_back(s);
            mark(k,-1);
            before+=sum(base(w),s.lo,s.hi)+sum(base(w)+area,s.a,s.b);
        }
        swap(a.lane,b.lane);
        int done=0;
        for(int k:group){
            Wire& v=nets[k];
            after+=route(v,mandatory(v),v.r);
            if(after>=before)break;
            mark(k,1);++done;
        }
        if(after<before)return true;
        for(int t=0;t<done;++t)mark(group[t],-1);
        swap(a.lane,b.lane);
        int t=0;
        for(int k:group){nets[k].r=original[t++];mark(k,1);}
        return false;
    }
    void pairPass(int i,int radius){
        Wire& a=nets[i];
        int x=a.lane;
        auto& pins=byStage[a.stage];
        const int count=int(pins.size()),start=rng()%count;
        for(int k=0;k<count;k++){
            int j=pins[(start+k)%count];const Wire& b=nets[j];
            if(abs(b.lane-x)>radius||x==b.lane||b.fixed>=0)continue;
            if((a.r.hi<b.r.lo||a.r.lo>b.r.hi)&&(a.r.b<b.r.a||a.r.a>b.r.b))continue;
            if(swapLanes(i,j))break;
        }
    }
    int observe(int step){
        int overflow=0,length=0,wire=0;
        fill(hot.begin(),hot.end(),0);
        for(int i=0;i<n;++i){
            Wire& w=nets[i];Route& s=w.r;
            int emitted=0,j=base(w);
            if(pref==3)emitted+=2*viaCost(w);
            if(s.bend==2)emitted+=n;
            for(int k=s.lo;k<=s.hi;++k)emitted+=occupancy[j+k]-1;
            j+=area;
            for(int k=s.a;k<=s.b;++k)emitted+=occupancy[j+k]-1;
            overflow+=emitted;
            length+=s.wire();wire+=s.projected();
            if(emitted){
                hot[i]+=2;for(int j:w.affected)hot[j]++;
            }
        }
        if(verbose&&(step<3||step%40==19||overflow==0))
            cerr<<step<<" incidence="<<overflow<<" conductor="<<length<<" projected="<<wire<<endl;
        if(overflow<best.conflicts||(overflow==best.conflicts&&length<best.length)){
            best.conflicts=overflow;best.length=length;best.projected=wire;
            best.coords.resize(n);
            for(int i=0;i<n;++i){Wire& w=nets[i];best.coords[i]={w.lane,w.r.launch,w.r.bend};}
            return 0;
        }
        return 1;
    }
    // A maximal chain of single-fanout, single-input cells is a path in a
    // three-dimensional lattice. Each pair of planes carries a horizontal
    // (or vertical) run, with its own position for the seam. Endpoints can
    // have arbitrary fan-in and fan-out and remain in their current lanes.
    vector<vector<int>> chains;
    struct Range {
        int lo, hi, off=0;
        int count() const { return hi-lo+1; }
    };
    vector<Range> windows;
    vector<int> previous, next, trace;
    int cost[512], source[512];
    void prepareChains(){
        auto relay=[&](int i){
            auto& w=nets[i];
            return w.fixed<0 && w.pin<0 && w.from.size()==1 && w.to.size()==1;
        };
        for(int i=0;i<n;++i){
            if(!relay(i)||relay(nets[i].from[0])||!relay(nets[i].to[0]))continue;
            vector<int> path{nets[i].from[0]};
            int k=i;
            while(relay(k)){path.push_back(k);k=nets[k].to[0];}
            path.push_back(k);
            chains.push_back(move(path));
        }
    }
    // Min-plus scan. Traverse the collector then the drive plane. Every
    // extra step costs the site it enters. Inverters must leave the input
    // by at least one step before they are allowed to change planes.
    // previous[here,from] -> next[to,here]. Save only the best incoming
    // lane. With both lanes known, route() recovers the optimal seam.
    void traverse(const Wire& w, const Range& from, const Range& here, const Range& to){
        int sp=from.count(), sw=here.count(), st=to.count();
        int l=max(0,min(from.lo,to.lo)-int(w.inv));
        int h=min(height(w.stage)-1,max(from.hi,to.hi)+int(w.inv));
        next.assign(sw*st,INF);
        for(int a=here.lo;a<=here.hi;a++){
            const int b=2*w.stage*area+a*height(w.stage);
            const int *prior=&previous[(a-here.lo)*sp];
            int* path=&trace[here.off+(a-here.lo)*st];
            fill(cost+l,cost+h+1,INF);
            for(int dir:{1,-1}){
                int cur=INF, arg=-1;
                for(int x=dir>0?l:h;x>=l&&x<=h;x+=dir){
                    int q=(x>=from.lo&&x<=from.hi)?prior[x-from.lo]:INF;
                    if(q<INF&&keepOut(w.stage,a,x))q+=penalty*6;
                    if(!w.inv&&q<cur){cur=q;arg=x;}
                    cur+=price[b+x];
                    if(cur<cost[x]){cost[x]=cur;source[x]=arg;}
                    if(w.inv&&q+price[b+x]<cur){cur=q+price[b+x];arg=x;}
                }
            }
            for(int dir:{1,-1}){
                int cur=INF, arg=-1;
                for(int x=dir>0?l:h;x>=l&&x<=h;x+=dir){
                    if(cost[x]<cur){cur=cost[x];arg=source[x];}
                    cur+=price[b+area+x];
                    if(x<to.lo||x>to.hi)continue;
                    int& v=next[(x-to.lo)*sw+(a-here.lo)];
                    if(cur<v){v=cur;path[x-to.lo]=arg;}
                }
            }
        }
        previous.swap(next);
    }
    bool reroute(const vector<int>& path,int radius){
        int last=int(path.size())-1;
        windows.resize(path.size());
        int size=0;
        int left[2]={512,512}, right[2]={0,0};
        // The final pass can move a whole detour inside its bounding
        // rectangle. During negotiation use a small per-contact window.
        if(restore){
            for(int u:path){
                const auto& v=nets[u];
                int axis=v.stage&1;
                left[axis]=min(left[axis],v.lane);
                right[axis]=max(right[axis],v.lane);
            }
        }
        for(int j=0;j<=last;j++){
            const Wire& w=nets[path[j]];
            int r=j>0&&j<last?radius:0;
            windows[j]={max(w.low,w.lane-r),min(w.high,w.lane+r)};
            if(restore)
                windows[j]={max(w.low,left[w.stage&1]-r),min(w.high,right[w.stage&1]+r)};
            if(!r)windows[j]={w.lane,w.lane};
            if(j>1){
                windows[j-1].off=size;
                size+=windows[j-1].count()*windows[j].count();
                // Limit the temporary backtrace on pathological deep grids.
                if(size>2000000)return false;
            }
        }
        trace.resize(size);
        long long incumbent=0;
        for(int i:path){
            auto& w=nets[i];auto& s=w.r;
            mark(i,-1);
            incumbent+=sum(base(w),s.lo,s.hi)+sum(base(w)+area,s.a,s.b);
            if(pref==3)incumbent+=1LL*viaCost(w)*penalty*6;
        }
        auto& a=nets[path[1]];int old=a.lane;
        previous.clear();
        Route trial;
        auto& start=nets[path[0]];
        for(int x=windows[1].lo;x<=windows[1].hi;x++){
            a.lane=x;
            previous.push_back(route(start,mandatory(start),trial));
        }
        a.lane=old;
        for(int j=1;j<last;j++)
            traverse(nets[path[j]],windows[j-1],windows[j],windows[j+1]);
        auto& b=nets[path[last-1]];old=b.lane;
        auto& finish=nets[path[last]];
        int bestLast=-1;
        for(int x=windows[last-1].lo;x<=windows[last-1].hi;x++){
            b.lane=x;
            int prior=previous[x-windows[last-1].lo];
            if(prior==INF)continue;
            int extra=route(finish,mandatory(finish),trial);
            if(extra==INF)continue;
            long long score=prior+extra;
            if(score<incumbent){incumbent=score;bestLast=x;}
        }
        b.lane=old;
        if(bestLast<0){for(int i:path)mark(i,1);return false;}
        b.lane=bestLast;
        for(int j=last-1;j>1;j--){
            auto& here=windows[j];auto& to=windows[j+1];
            int x=nets[path[j]].lane-here.lo, y=nets[path[j+1]].lane-to.lo;
            nets[path[j-1]].lane=trace[here.off+x*to.count()+y];
        }
        for(int i:path)commit(i);
        return true;
    }
    void pathPass(int step,bool all,int radius){
        int attempts=0,accepted=0;
        shuffle(chains.begin(),chains.end(),rng);
        for(auto& path:chains){
            if(!all&&none_of(path.begin(),path.end(),[&](int i){return hot[i]>=2;}))
                continue;
            ++attempts;
            if(reroute(path,radius))++accepted;
        }
        if(verbose&&(step<3||step%40==19))
            cerr<<"reroutes="<<attempts<<" accepted="<<accepted<<endl;
    }

    // Price each side independently up to the crossing of adjacent tracks.
    // Their own collectors depend on both coordinates and are scored jointly.
    using Offer=pair<long long,int>;
    vector<Offer> aa,bb;
    void offers(int i,int mate,int radius,vector<Offer>& result){
        Wire& w=nets[i];
        int old=w.lane;
        for(int j:w.peers)++blocked[nets[j].lane];
        result.clear();
        Route scratch;
        for(int x=max(old-radius,w.low);x<=min(old+radius,w.high);x++){
            if(blocked[x])continue;
            w.lane=x;
            long long score=0;
            for(int j:w.affected)if(j!=mate){
                auto& other=nets[j];
                score+=route(other,mandatory(other),scratch);
            }
            result.emplace_back(score,x);
        }
        sort(result.begin(),result.end());
        w.lane=old;
        for(int j:w.peers)--blocked[nets[j].lane];
    }
    bool movePair(int i,int j,int radius){
        Wire& a=nets[i];Wire& b=nets[j];
        if(a.fixed>=0||b.fixed>=0)return false;
        group.clear();
        group.push_back(i);group.push_back(j);
        for(int t:a.affected)if(t!=j)group.push_back(t);
        for(int t:b.affected)if(t!=i)group.push_back(t);
        long long before=0;
        for(int t:group){
            auto& w=nets[t];const auto& s=w.r;
            mark(t,-1);
            before+=sum(base(w),s.lo,s.hi)+sum(base(w)+area,s.a,s.b);
        }
        offers(i,j,radius,aa);
        offers(j,i,radius,bb);
        int x0=a.lane,y0=b.lane,winA=x0,winB=y0;
        long long bestScore=before;
        Route scratch;
        for(auto [xa,x]:aa){
            if(bb.empty()||xa+bb[0].first>=bestScore)break;
            a.lane=x;
            Shape shape=mandatory(b);
            for(auto [yb,y]:bb){
                if(xa+yb>=bestScore)break;
                b.lane=y;
                long long score=xa+yb+route(b,shape,scratch);
                if(score>=bestScore)continue;
                score+=route(a,mandatory(a),scratch);
                if(score<bestScore){bestScore=score;winA=x;winB=y;}
            }
        }
        a.lane=winA;b.lane=winB;
        if(bestScore<before&&((x0!=winA)||(y0!=winB))){
            // Reprice the complete group. Two side branches may now
            // occupy the same voxel even when their own costs were low.
            original.clear();
            long long after=0;
            for(int t:group){
                auto& w=nets[t];
                original.push_back(w.r);
                after+=route(w,mandatory(w),w.r);
                mark(t,1);
            }
            if(after<before)return true;
            for(int t:group)mark(t,-1);
            a.lane=x0;b.lane=y0;
            int idx=0;
            for(int t:group)nets[t].r=original[idx++];
        }
        for(int t:group)mark(t,1);
        return false;
    }
    void crossingPass(int step,int radius){
        int attempts=0,accepted=0;
        for(int i:active)if(hot[i]>=2){
            auto& w=nets[i];
            if(w.affected.empty())continue;
            int k=rng()%w.affected.size();
            for(int m=0;m<(int)w.affected.size();m++){
                int j=w.affected[k];
                k=(k+1)%w.affected.size();
                if(nets[j].fixed>=0)continue;
                ++attempts;
                if(movePair(i,j,radius)){++accepted;break;}
            }
        }
        if(verbose&&(step<3||step%40==19))
            cerr<<"junctions="<<attempts<<" accepted="<<accepted<<endl;
    }

    void run(){
        if(relayRadius)prepareChains();
        for(int i=0;i<n;++i){
            Wire& w=nets[i];
            if(!restore||!w.stage){commit(i);continue;}
            Route& r=w.r;
            static_cast<Shape&>(r)=mandatory(w);
            int t=r.launch;
            if(w.inv){
                if(t>=r.lo&&t<=r.hi)throw runtime_error("warm seam crosses collector");
                r.bend=t<r.lo?-1:1;
            }
            r.lo=min(r.lo,t);r.hi=max(r.hi,t);
            r.a=min(r.a,t);r.b=max(r.b,t);
            mark(i,1);
        }
        int stale=0,legal=0;
        observe(-1);
        for(int step=0;step<rounds;++step){
            bool cleanup=best.conflicts==0;
            penalty=cleanup?18000:min(16000,22+7*step);
            for(int j=0;j<int(price.size());++j){
                if(cleanup)memory[j]=0;
                else if(occupancy[j]>1)memory[j]=min(90000,memory[j]+(occupancy[j]-1)*max(5,penalty/hdiv));
                else if(step%7==0)memory[j]=memory[j]*9/10;
                price[j]=4+memory[j]+occupancy[j]*penalty;
            }
            int temp=cleanup?0:(step<4?anneal:(step%heatPeriod==heatPeriod-1?penalty/2:4));
            shuffle(active.begin(),active.end(),rng);
            for(int i:active){
                if(!cleanup&&step>6&&hot[i]==0&&step%(relayRadius?40:10)&&rng()%max(1,effort))continue;
                relocate(i,relayRadius&&step>=4?min(65,temp):temp);
            }
            if(exchange>0&&!cleanup&&step>3&&step%3==2){
                for(int i:active)if(hot[i])pairPass(i,exchange);
            }
            if(relayRadius){
                bool all=cleanup||step==2||step==7||step==19||(step%70==39);
                if(all||step%3==1)
                    pathPass(step,all,all&&!restore?min(relayRadius,6):relayRadius);
            }
            if(relayRadius && !cleanup && step>=7 && step%4==3)
                crossingPass(step,min(relayRadius,8));
            stale=observe(step)?stale+1:0;
            if(!best.conflicts&&++legal>=(restore?rounds:4))break;
            if(stale>180&&best.conflicts>20)break;
            if(stale>320)break;
        }
    }
    void output() const {
        cout<<best.conflicts<<' '<<best.length<<' '<<best.projected<<'\n';
        for(auto point:best.coords)cout<<point[0]<<' '<<point[1]<<' '<<point[2]<<'\n';
    }
};

// Remove a track by shifting a set of coordinates one position left. Every
// tight inequality x[v] >= x[u] + gap requires that moving v also moves u.
// Cutting a soft arc charges one temporary overlap for the next routing pass.
// Hard arcs protect bank pitches, Q/D offsets and inverter polarity.
struct LaneCut {
    using Capacity = int64_t;
    struct Edge { int to, back; Capacity capacity; };
    vector<vector<Edge>> graph;
    vector<int> depth, cursor, path;
    const int source, sink;
    const Capacity hard;

    LaneCut(int n,Capacity infinity)
        : graph(n+2),depth(n+2),cursor(n+2),source(n),sink(n+1),hard(infinity) {}

    void arc(int u,int v,Capacity capacity){
        if(u==v||!capacity)return;
        graph[u].push_back({v,int(graph[v].size()),capacity});
        graph[v].push_back({u,int(graph[u].size())-1,0});
    }
    bool reachable(bool reverse=false){
        fill(depth.begin(),depth.end(),-1);
        int start=reverse?sink:source;
        queue<int> q;
        depth[start]=0;
        q.push(start);
        while(!q.empty()){
            int u=q.front();
            q.pop();
            for(const Edge& e:graph[u]){
                Capacity capacity=reverse?graph[e.to][e.back].capacity:e.capacity;
                if(!capacity||depth[e.to]>=0)continue;
                depth[e.to]=depth[u]+1;
                q.push(e.to);
            }
        }
        return depth[reverse?source:sink]>=0;
    }
    Capacity solve(){
        // Blocking flows on the level graph. Use an explicit DFS stack:
        // folding can create long paths even on a shallow physical grid.
        Capacity flow=0;
        while(reachable()){
            fill(cursor.begin(),cursor.end(),0);
            path.assign(1,source);
            while(!path.empty()){
                int u=path.back();
                if(u==sink){
                    path.pop_back();
                    Capacity amount=hard;
                    for(int v:path)amount=min(amount,graph[v][cursor[v]].capacity);
                    for(int v:path){
                        Edge& e=graph[v][cursor[v]];
                        e.capacity-=amount;
                        graph[e.to][e.back].capacity+=amount;
                    }
                    if(amount>=hard-flow)return -1;
                    flow+=amount;
                    path.resize(1);
                    continue;
                }
                int& pos=cursor[u];
                while(pos<int(graph[u].size())){
                    const Edge& e=graph[u][pos];
                    if(e.capacity>0&&depth[e.to]==depth[u]+1)break;
                    ++pos;
                }
                if(pos==int(graph[u].size())){
                    depth[u]=-1;
                    path.pop_back();
                }else path.push_back(graph[u][pos].to);
            }
        }
        return flow;
    }
};

void minCut(){
    string op;
    int n,m;
    if(!(cin>>op>>n>>m)||op!="CUT"||n<1||n>400000||m<0||m>12000000)
        throw runtime_error("invalid cut size");
    struct Arc {int u,v; int64_t cost;};
    vector<Arc> arcs(m);
    int64_t bound=1;
    for(auto& a:arcs){
        if(!(cin>>a.u>>a.v>>a.cost)||a.u<0||a.u>n+1||a.v<0||a.v>n+1||
           a.cost < -1||a.cost>numeric_limits<int64_t>::max()-bound)
            throw runtime_error("invalid cut arc");
        if(a.cost>0)bound+=a.cost;
    }
    LaneCut cut(n,bound);
    for(const auto& a:arcs)cut.arc(a.u,a.v,a.cost<0?bound:a.cost);
    int64_t flow=cut.solve();
    cout<<flow<<'\n';
    if(flow<0)return;
    for(int i=0;i<n;++i)cout<<int(cut.depth[i]>=0)<<' ';
    cout<<'\n';
}

void shrink(){
    string op;
    int n,m,width,target;
    if(!(cin>>op>>n>>m>>width>>target)||op!="SHRINK"||n<1||n>201024||
       m<0||m>12000000||width<2||width>512||target<2||target>width)
        throw runtime_error("invalid contraction size");
    struct Rule {int u,v,gap; bool soft;};
    vector<Rule> rules(m);
    vector<int> x(n),low(n),tail(n);
    for(int i=0;i<n;++i)
        if(!(cin>>x[i]>>low[i]>>tail[i])||low[i]<0||low[i]>x[i]||
           tail[i]<0||tail[i]>=width||x[i]>=width-tail[i])
            throw runtime_error("invalid contraction margin");
    for(auto& e:rules)
        if(!(cin>>e.u>>e.v>>e.gap>>e.soft)||e.u<0||e.u>=n||e.v<0||e.v>=n||
           e.gap < -width||x[e.v]-x[e.u]<e.gap)
            throw runtime_error("invalid contraction edge");
    LaneCut cut(n,2*m+1);
    bool reverse=false;
    while(width>target){
        for(auto& list:cut.graph)list.clear();
        for(int i=0;i<n;++i){
            if(x[i]+tail[i]==width-1)cut.arc(cut.source,i,cut.hard);
            if(x[i]==low[i])cut.arc(i,cut.sink,cut.hard);
        }
        for(const auto& e:rules){
            int slack=x[e.v]-x[e.u]-e.gap;
            if(!slack)cut.arc(e.v,e.u,e.soft?1:cut.hard);
            if(slack<0){
                // A relaxed contact may separate again, never cross twice.
                // Its next deficit is 1 + moved[v] - moved[u].
                cut.arc(cut.source,e.u,1);
                cut.arc(e.v,cut.sink,1);
                cut.arc(e.v,e.u,cut.hard);
            }
        }
        if(cut.solve()<0)break;
        // Alternate the two extreme minimum cuts to balance displacement.
        if(reverse)cut.reachable(true);
        for(int i=0;i<n;++i)if((cut.depth[i]>=0)!=reverse)--x[i];
        reverse=!reverse;
        --width;
    }
    cout<<width<<'\n';
    for(int value:x)cout<<value<<' ';
    cout<<'\n';
}
// Directed three-dimensional negotiation. A site is a strong-power junction.
// A two-block horizontal step has one isolated repeater. A three-block
// step changes track parity with two diodes in series. Its upward arc is a torch
// (or an odd inverter stack at a reserved shelf). Descending is never legal.
// Launch trees may share prefixes, collector trees may share suffixes. The
// intermediate transport of unrelated Boolean inputs is never merged.
struct Mesh {
    // XOR of source identifiers recovers the remaining driver when
    // a collector drops from two incoming branches to one.
    struct Claim {int net,parent,refs,sourceXor;};
    struct Site {
        int terminal=0,history=0;
        unsigned char stop=0;
        vector<Claim> uses;
        const Claim* find(int net) const {
            for(const auto& c:uses)if(c.net==net)return &c;
            return nullptr;
        }
    };
    struct Arc {
        int source,sink,a,b,high;
        vector<int> path;
        int owner(int q) const {return q>=high?sink:source;}
    };
    vector<Site> cells;
    vector<Arc> edges;
    vector<vector<int>> trees,feeders;
    vector<int> dist,prev,opened,order,reverseOrder,seen,inv;
    int epoch=0,style=7;
    vector<int> gap,extra;
    vector<unsigned char> mobile;
    int window=6000,rental=0;
    bool finishing=false,detached=false;
    vector<int> charge;
    int divisor=0;
    int weight(int id) const {return divisor?charge[(id-1)/2]/divisor:0;}
    int liftCost(int id,int h) const {return 1+gap[h]+(1+gap[h]/2)*weight(id);}
    bool local=false,collect=false;
    bool shifts=false,resume=false;
    int nx,nz,depth,area,rounds,seed,penalty;
    mt19937 rng;
    int at(int x,int plane,int z) const {
        if(x<0||x>=nx||z<0||z>=nz||plane<0||plane>2*depth)
            throw runtime_error("mesh point outside frame");
        return plane*area+z*nx+x;
    }
    void reserve(int q,int owner){
        if(owner==-1&&cells[q].terminal==-1)return;
        if(cells[q].terminal)throw runtime_error("overlapping mesh terminals");
        cells[q].terminal=owner;
    }
    void input(){
        string tag;int n,m,k;
        if(!(cin>>tag>>nx>>nz>>depth>>n>>m>>k>>rounds>>seed)||tag!="MESH"||
           nx<3||nx>1023||nz<3||nz>1023||depth<1||depth>1024||
           1LL*nx*nz*(2*depth+1)>8000000||n<1||n>200000||m<1||m>3000000||
           k<0||k>8000000||rounds<1||rounds>50000)
            throw runtime_error("invalid mesh header");
        area=nx*nz;
        rng.seed(seed);
        cells.resize((2*depth+1)*area);
        dist.assign(cells.size(),INF);
        prev.resize(cells.size());seen.resize(cells.size());
        vector<int> out(n),in(n,-1);
        trees.resize(n);feeders.resize(n);
        for(int i=0;i<n;i++){
            int d,x,z,u,v;
            if(!(cin>>d>>x>>z>>u>>v)||d<0||d>depth)
                throw runtime_error("invalid mesh node");
            out[i]=at(x,2*d,z);
            bool launchOnly=d&&u==-1&&v==-1;
            inv.push_back(!launchOnly&&(x!=u||z!=v));
            reserve(out[i],2*i+1);
            if(d&&!launchOnly){
                in[i]=at(u,2*d-1,v);
                if((x!=u||z!=v)&&(abs(x-u)+abs(z-v)!=2||(x!=u&&z!=v)))
                    throw runtime_error("nonlocal mesh inverter");
                reserve(in[i],2*i+2);
                if(x!=u||z!=v){
                    reserve(at(x,2*d-1,z),-1);
                    reserve(at((x+u)/2,2*d-1,(z+v)/2),-1);
                    cells[at((x+u)/2,2*d,(z+v)/2)].stop|=2;
                }
            }
        }
        int64_t length=0;
        for(int i=0;i<m;i++){
            int a,b;
            if(!(cin>>a>>b)||a<0||b<=a||b>=n||out[a]>=in[b])
                throw runtime_error("invalid mesh edge");
            int first=out[a]/area,last=in[b]/area;
            if((length+=last-first)>12000000)throw runtime_error("mesh flight budget exceeded");
            edges.push_back({2*a+1,2*b+2,out[a],in[b],last*area,{}});
            if(trees[a].empty())order.push_back(a);
            trees[a].push_back(i);
            if(feeders[b].empty())reverseOrder.push_back(b);
            feeders[b].push_back(i);
        }
        // A private input needs no source branches. It can join a common
        // negative collector from the first inversion onwards. A shared
        // fanout retains its own level tree until the last collecting plane.
        for(auto& e:edges)
            if(trees[(e.source-1)/2].size()==1&&feeders[(e.sink-2)/2].size()>1)
                e.high=(e.a/area+1)*area;
        for(int i=0;i<k;i++){
            int x,d,z,what;
            if(!(cin>>x>>d>>z>>what)||d<0||d>2*depth)
                throw runtime_error("invalid mesh clearance");
            int q=at(x,d,z);
            if(what==0)reserve(q,-1);
            else if(what==1)cells[q].stop|=1;
            else if(what==2)cells[q].stop|=2;
            else throw runtime_error("invalid mesh resource type");
        }
        // Within this same placement search, a blocked gate may have moved.
        // The previous conductor trees are only proposals. Re-check every
        // physical resource against the NEW reservations before reuse.
        mobile.assign(n,0);
        gap.assign(2*depth,0);
        extra.assign(2*depth+1,0);
        if(cin>>tag){
            if(tag=="SHELVES"){
                for(int h=0;h<2*depth;++h){
                    if(!(cin>>gap[h])||gap[h]<0||gap[h]>2048||gap[h]%4)
                        throw runtime_error("invalid mesh shelf height");
                    extra[h+1]=extra[h]+gap[h];
                }
                if(!(cin>>tag))return;
            }
            if(tag=="MOBILE"){
                int count;
                if(!(cin>>count)||count<0||count>n)throw runtime_error("invalid mobile gate count");
                for(int j=0;j<count;++j){
                    int i;
                    if(!(cin>>i)||i<0||i>=n||mobile[i]||trees[i].empty()||feeders[i].empty())
                        throw runtime_error("invalid mobile gate");
                    mobile[i]=1;
                }
                if(!(cin>>tag))return;
            }
            if(tag=="SWITCHING"){
                int count;
                if(!(cin>>count)||count!=n)throw runtime_error("invalid mesh switching count");
                charge.resize(n);
                for(int& price:charge)
                    if(!(cin>>price)||price<0||price>64)throw runtime_error("invalid mesh switching price");
                if(!(cin>>tag))return;
            }
            if(tag!="REWIRE")throw runtime_error("unknown mesh continuation");
            resume=true;
            int64_t count=0;
            string row;
            getline(cin,row);
            for(auto& e:edges){
                if(!getline(cin,row))throw runtime_error("incomplete mesh continuation");
                istringstream words(row);
                bool keep=true;
                int q;
                while(words>>q){
                    if(q<0||q>=int(cells.size())||++count>24000000)
                        throw runtime_error("mesh continuation outside frame");
                    if(!e.path.empty()){
                        int p=e.path.back(),span=abs(q-p);
                        if(q==p+area){
                            if(cells[p].stop&1)keep=false;
                        }else if(p/area!=q/area||
                                 !((p/nx==q/nx&&(span==2||span==3))||
                                   span==2*nx||span==3*nx))
                            throw runtime_error("invalid mesh continuation step");
                    }
                    e.path.push_back(q);
                }
                if(!words.eof()||e.path.size()<2)throw runtime_error("broken mesh continuation");
                if(e.path.front()!=e.a||e.path.back()!=e.b)keep=false;
                ++epoch;
                sites(e,[&](int pos,int id,int parent){
                    const auto& slot=cells[pos];
                    if((slot.terminal&&slot.terminal!=id)||(parent < -1&&(slot.stop&2)))
                        keep=false;
                    if(seen[pos]==epoch)throw runtime_error("self-contact in mesh continuation");
                    seen[pos]=epoch;
                });
                if(keep)add(e);else e.path.clear();
            }
            if(cin>>tag)throw runtime_error("extra mesh continuation records");
        }
    }
    int code(int p,int q) const {
        int dim=abs(q-p)<nx?1:nx;
        return -2-8*p-4*int(dim!=1)-2*int(q<p)-int(abs(q-p)==3*dim);
    }
    template<class F> void sites(const Arc& e,F act) const {
        for(int i=0;i<int(e.path.size());++i){
            int q=e.path[i],id=e.owner(q);
            int parent=q<e.high&&i?e.path[i-1]:
                (q>=e.high&&i+1<int(e.path.size())?e.path[i+1]:-1);
            act(q,id,parent);
            if(!i)continue;
            int p=e.path[i-1];
            if(q==p+area)continue;
            int step=(q>p?1:-1)*(abs(q-p)<nx?1:nx);
            for(int r=p+step;r!=q;r+=step)act(r,id,code(p,q));
        }
    }
    void remove(const Arc& e){
        sites(e,[&](int q,int id,int){
            auto& used=cells[q].uses;
            int i=0;
            while(i<int(used.size())&&used[i].net!=id)++i;
            if(i==int(used.size()))throw runtime_error("missing tree claim");
            used[i].sourceXor^=e.source;
            if(!--used[i].refs){used[i]=used.back();used.pop_back();}
        });
    }
    void add(const Arc& e){
        sites(e,[&](int q,int id,int parent){
            auto& used=cells[q].uses;
            int j=0;
            while(j<int(used.size())&&used[j].net!=id)++j;
            if(j==int(used.size()))used.push_back({id,parent,1,e.source});
            else{
                if(used[j].parent!=parent)throw runtime_error("cyclic shared path");
                ++used[j].refs;used[j].sourceXor^=e.source;
            }
        });
    }
    // Prefer the front of an equal-cost wave, without scan-order dependence.
    using Entry=array<int,3>;
    vector<Entry> queue;
    void push(Entry value){
        queue.push_back(value);
        push_heap(queue.begin(),queue.end(),greater<Entry>());
    }
    bool connect(Arc& e,const vector<int>& tree,int added,bool strict=false,int retry=0){
        int target=e.b%area,tx=target%nx,tz=target/nx,last=e.b/area;
        int rate=weight(e.source),horizontal=(rate+3)/7,vertical=8+4*rate;
        dist[e.a]=0;
        prev[e.a]=-1;
        opened.push_back(e.a);
        // With a wired collector, the terminal is no longer the only
        // destination. Price a few existing inverted suffixes as alternate
        // goals. Only actual legal contacts can terminate the search.
        array<array<int,4>,4> goals;
        int count=0;
        if(strict&&collect){
            int best[4]={INF,INF,INF,INF};
            for(int i:feeders[(e.sink-2)/2]){
                const auto& peer=edges[i];
                if(&peer==&e)continue;
                int limit=max(e.high,peer.high);
                for(int j=0;j<int(peer.path.size());++j){
                    int p=peer.path[j];
                    if(p<limit||!(p/area&1)||p==e.b)continue;
                    int level=p/area,x=p%nx,z=p%area/nx;
                    int val=style*(abs(x-e.a%nx)+abs(z-e.a%area/nx))+vertical*(level-e.a/area)
                        +vertical/2*extra[level];
                    int far=0;
                    for(int g=1;g<4;++g)if(best[g]>best[far])far=g;
                    if(val<best[far]){
                        goals[far]={x,z,level,int(peer.path.size())-j-1};
                        best[far]=val;count=max(count,far+1);
                    }
                }
            }
        }
        auto remaining=[&](int x,int z,int plane){
            int cost=(strict?style:6)*(abs(tx-x)+abs(tz-z))+(strict?vertical:4)*(last-plane)
                +(strict?vertical/2*(extra[last]-extra[plane]):0);
            for(int j=0;j<count;++j){
                auto [a,b,h,r]=goals[j];
                if(h<plane)continue;
                int d=style*(abs(a-x)+abs(b-z))+vertical*(h-plane)+vertical/2*(extra[h]-extra[plane])+r/4;
                cost=min(cost,d);
            }
            return cost;
        };
        auto estimate=[&](int q){
            return remaining(q%nx,(q%area)/nx,q/area);
        };
        push({estimate(e.a),0,e.a});
        // Every already routed branch is an eligible source.  Its parent
        // pointer fixes polarity and gives a unique path back to the root.
        // The common level transport costs no extra physical repeater.
        for(int j=0;j<added;++j){
            const auto& limb=edges[tree[j]];
            if(&limb==&e)continue;
            int limit=min(e.high,limb.high);
            for(int t=1;t<int(limb.path.size())&&limb.path[t]<limit;++t){
                int q=limb.path[t];
                if(dist[q]!=INF)continue;
                int c=strict?t/(finishing?12:4):t;dist[q]=c;prev[q]=limb.path[t-1];opened.push_back(q);
                push({c+estimate(q),-c,q});
            }
        }
        while(!queue.empty()){
            pop_heap(queue.begin(),queue.end(),greater<Entry>());
            auto item=queue.back();queue.pop_back();
            int p=item[2],score=-item[1];
            if(score!=dist[p])continue;
            if(p==e.b)break;
            // Only a transactional improvement may stop early. Initial
            // connections and the periodic full-tree search are unbounded.
            if((strict&&int(opened.size())>window)||(local&&opened.size()>16000))break;
            // Weighted A* visits each point once, even when the start tree
            // reaches around a congested pocket by several different routes.
            dist[p]=-1;
            int d=p/area,h=p%area,x=h%nx,z=h/nx;
            const auto* tail=p>=e.high?cells[p].find(e.sink):nullptr;
            auto visit=[&](int q,int u,int v,int level){
                if(dist[q]<=score)return;
                int owner=e.owner(q);
                auto& dest=cells[q];
                if(dest.terminal&&dest.terminal!=owner)return;
                const auto* branch=dest.find(owner);
                if(detached&&branch)return;
                if(branch&&branch->parent < -1)return;
                // Wired OR before a positive-phase merge would change the
                // truth function. A positive part of an existing shared
                // suffix is usable only from its established predecessor.
                if(branch&&q>=e.high&&!(level&1)&&!tail)return;
                if(branch&&q<e.high&&branch->parent!=p)return;
                int over=int(dest.uses.size())-int(branch!=nullptr);
                if(strict&&over&&!rental)return;
                int across=d==level?int(bool(d&1)==bool(x!=u)):0;
                int span=d==level?abs(x-u)+abs(z-v):0;
                int delta=strict?(d==level?(span==2?12+4*horizontal:21+8*horizontal):4*(1+liftCost(e.source,d))):
                    (d==level?(span==2?8:26)+2*across:3);
                if(branch)delta=strict?0:1;
                int64_t total=int64_t(score)+delta+(strict||branch?0:dest.history)
                    +int64_t(rental?rental:penalty)*over;
                if(span){
                    int dir=(q-p)/span,back=prev[p]-p;
                    if(prev[p]>=0&&(back==2*dir||back==3*dir))return;
                    for(int m=p+dir;m!=q;m+=dir){
                        const auto& mid=cells[m];
                        if(mid.terminal||mid.stop&2)return;
                        auto* share=mid.find(owner);
                        if(detached&&share)return;
                        if(share&&share->parent!=code(p,q))return;
                        int use=int(mid.uses.size())-int(share!=nullptr);
                        if(strict&&use&&!rental)return;
                        total+=int64_t(rental?rental:penalty)*use+(strict||share?0:mid.history);
                    }
                }
                if(total>=dist[q])return;
                if(dist[q]==INF)opened.push_back(q);
                dist[q]=int(total);prev[q]=p;
                int future=strict&&collect&&branch&&q>=e.high?0:remaining(u,v,level);
                push({int(total)+future,-int(total),q});
            };
            if(tail){
                int q=tail->parent;
                if(q<0||q>=int(cells.size()))throw runtime_error("invalid mesh collector successor");
                visit(q,q%nx,(q%area)/nx,q/area);
                continue;
            }
            int mask=cells[p].stop;
            if(d<last&&!(mask&1))visit(p+area,x,z,d+1);
            for(int len=2;len<=(shifts?3:2);++len){
                if(x>=len)visit(p-len,x-len,z,d);
                if(x+len<nx)visit(p+len,x+len,z,d);
                if(z>=len)visit(p-nx*len,x,z-len,d);
                if(z+len<nz)visit(p+nx*len,x,z+len,d);
            }
        }
        bool ok=dist[e.b]!=INF;
        if(ok){
            e.path.clear();
            for(int q=e.b;q!=-1;q=prev[q]){
                if(q<0||q>=int(cells.size())||e.path.size()>=opened.size())
                    throw runtime_error("broken mesh predecessor chain");
                e.path.push_back(q);
            }
            reverse(e.path.begin(),e.path.end());
        }
        for(int q:opened)dist[q]=INF;
        opened.clear();
        queue.clear();
        if(!ok&&!shifts){
            // A narrowly packed inverter can be inaccessible from the
            // even lattice. Open the intervening track for this arc only.
            shifts=true;
            ok=connect(e,tree,added,strict,retry);
            shifts=false;
            return ok;
        }
        if(ok&&(shifts||strict)){
            ++epoch;
            int loop=-1;
            sites(e,[&](int q,int,int){if(seen[q]==epoch)loop=q;seen[q]=epoch;});
            if(loop>=0){
                if(retry>=8){
                    if(strict)return false;
                    throw runtime_error("self-intersecting mesh path");
                }
                // A parity change can skirt a corner and cross its own
                // previous support. Exclude the crossing for this search.
                int old=cells[loop].terminal;
                cells[loop].terminal=-1;
                ok=connect(e,tree,added,strict,retry+1);
                cells[loop].terminal=old;
            }
        }
        return ok;
    }
    bool crowded(int i) const {
        if(edges[i].path.empty())return true;
        bool hot=false;
        sites(edges[i],[&](int q,int,int){hot|=cells[q].uses.size()>1;});
        return hot;
    }
    int repair(vector<int>& tree,bool reverse){
        // Reconstruct only the affected limbs. In the endgame, remove a
        // common prefix simultaneously, but retain completed sibling routes.
        auto clean=partition(tree.begin(),tree.end(),[&](int i){return !crowded(i);});
        int fixed=int(clean-tree.begin());
        if(fixed==int(tree.size()))return 0;
        shuffle(clean,tree.end(),rng);
        // A hot destination can force a forward wave to flood the die.
        // Preserve the whole old branch set so a bounded local search can
        // roll back, then give the next full-tree turn another chance.
        vector<vector<int>> snapshot;
        for(auto it=clean;it!=tree.end();++it){
            auto& e=edges[*it];
            remove(e);
            if(local)snapshot.push_back(e.path);
        }
        for(auto it=clean;it!=tree.end();++it){
            auto& e=edges[*it];
            if(!connect(e,tree,reverse?0:fixed++)){
                if(!local)throw runtime_error("isolated mesh branch "+to_string(*it));
                for(auto t=clean;t!=it;++t)remove(edges[*t]);
                for(auto t=clean;t!=tree.end();++t){
                    edges[*t].path=move(snapshot[t-clean]);add(edges[*t]);
                }
                return 0;
            }
            add(e);
        }
        return int(tree.end()-clean);
    }
    int pathDelay(const Arc& e) const {
        int count=0;
        for(int j=1;j<int(e.path.size());++j){
            int p=e.path[j-1],q=e.path[j],m=abs(q-p);
            count+=q==p+area?1:m/(m<nx?1:nx)-1;
        }
        return count;
    }
    // The objective is actual extra material at a fixed set of contacts:
    // one junction, two blocks per new diode and one torch per unique lift.
    // Clock shelf compensation is fixed independently by the timing pass.
    int marginal(const Arc& e) const {
        int cost=0;
        sites(e,[&](int q,int id,int parent){
            const auto* use=cells[q].find(id);
            if(!use)cost+=parent < -1?2+(weight(e.source)+3)/7:1;
            else if(id==e.sink&&use->refs==1&&parent < -1)
                cost+=(weight(id)+3)/7-(weight(use->sourceXor)+3)/7;
        });
        for(int j=1;j<int(e.path.size());++j){
            int p=e.path[j-1],q=e.path[j];
            if(q!=p+area)continue;
            const auto* a=cells[p].find(e.owner(p));
            const auto* b=cells[q].find(e.owner(q));
            if(!(a&&b&&e.owner(p)==e.owner(q)))cost+=liftCost(e.source,p/area);
            else if(q>=e.high&&a->refs==1)
                cost+=(1+gap[p/area]/2)*(weight(e.sink)-weight(a->sourceXor));
        }
        return cost;
    }
    int delay(int i) const {
        const auto& edge=edges[i];
        return pathDelay(edge)+1+inv[(edge.sink-2)/2]+(extra[edge.b/area]-extra[edge.a/area])/2;
    }
    // A leaf-only pass cannot move a shared trunk. Tear down one source
    // tree, or one connected branch of that tree, and rebuild it against
    // hard reservations. Process sources in topological order. The exact
    // arrival from the rebuilt prefix plus the longest unchanged suffix
    // limits each candidate to the original critical path.
    void regrow(int turns){
        int n=trees.size();
        auto taxi=[&](int a,int b){
            return abs(a%nx-b%nx)+abs((a%area)/nx-(b%area)/nx)+2*abs(a/area-b/area);
        };
        for(int turn=0;turn<turns;++turn){
            vector<int> rest(n),arrival(n);
            int gain=0,moves=0,tries=0;
            style=turn%3==0?7:turn%3==1?6:9;
            for(int a=n-1;a>=0;--a)
                for(int i:trees[a])rest[a]=max(rest[a],delay(i)+rest[(edges[i].sink-2)/2]);
            int limit=*max_element(rest.begin(),rest.end());
            for(int a=0;a<n;++a){
                auto& tree=trees[a];
                if(tree.empty())continue;
                auto propose=[&](vector<int> lot){
                    if(lot.size()<2)return;
                    ++tries;
                    if(turn%5==0){
                        sort(lot.begin(),lot.end(),[&](int l,int r){
                            auto& e=edges[l];auto& f=edges[r];
                            return make_pair(e.high,-taxi(e.a,e.b))<make_pair(f.high,-taxi(f.a,f.b));
                        });
                    }else if(turn%5==1){
                        sort(lot.begin(),lot.end(),[&](int l,int r){
                            auto& e=edges[l];auto& f=edges[r];
                            return taxi(e.a,e.b)>taxi(f.a,f.b);
                        });
                    }else shuffle(lot.begin(),lot.end(),rng);
                    int before=0,after=0,oldDelay=0,newDelay=0,added=0;
                    vector<vector<int>> old;
                    old.reserve(lot.size());
                    for(int i:lot){
                        auto& edge=edges[i];remove(edge);
                        oldDelay+=delay(i);before+=marginal(edge);
                        old.emplace_back(move(edge.path));
                        edge.path.clear();
                    }
                    for(int i:lot){
                        auto& edge=edges[i];
                        if(!connect(edge,tree,int(tree.size()),true))break;
                        int cost=delay(i);
                        if(cost+arrival[a]+rest[(edge.sink-2)/2]>limit)break;
                        newDelay+=cost;
                        after+=marginal(edge);
                        if(after>=before)break;
                        add(edge);++added;
                    }
                    if(added==int(lot.size())&&int64_t(newDelay)*10<=int64_t(oldDelay)*(finishing?18:11)){
                        gain+=before-after;++moves;
                    }else{
                        for(int j=0;j<added;++j)remove(edges[lot[j]]);
                        for(int j=0;j<int(lot.size());++j){
                            auto& edge=edges[lot[j]];
                            edge.path=move(old[j]);add(edge);
                        }
                    }
                };
                if(tree.size()>1){
                    if(turn<2)propose(tree);
                    if(finishing&&turn>=2&&turn%3==0){
                        // A long fanout may have chosen the wrong fork in
                        // its first routing order. Group nearby destinations
                        // across the existing tree boundaries as well.
                        vector<int> pending=tree;
                        shuffle(pending.begin(),pending.end(),rng);
                        while(pending.size()>1){
                            int p=edges[pending.back()].b;
                            int size=2+int(rng()%5);
                            auto metric=[&](int i){
                                int q=edges[i].b;
                                return abs(p%nx-q%nx)+abs((p%area)/nx-(q%area)/nx)
                                    +((turn%2)?2:6)*abs(q/area-p/area);
                            };
                            sort(pending.begin(),pending.end(),[&](int i,int j){
                                return metric(i)>metric(j);
                            });
                            vector<int> lot;
                            do{lot.push_back(pending.back());pending.pop_back();}
                            while(!pending.empty()&&int(lot.size())<size);
                            propose(move(lot));
                        }
                    }else if(turn>=2){
                        int cap=turn%3==2?4:turn%3==0?9:16;
                        vector<pair<int,int>> roots;
                        for(int i:tree){
                            auto& edge=edges[i];
                            for(int p:edge.path){
                                if(p>=edge.high)break;
                                const auto* claim=cells[p].find(edge.source);
                                if(claim->refs>cap)continue;
                                if(claim->refs>1)roots.push_back({p,i});
                                break;
                            }
                        }
                        sort(roots.begin(),roots.end());
                        for(int j=0;j<int(roots.size());){
                            vector<int> lot;
                            int p=roots[j].first;
                            do{lot.push_back(roots[j++].second);}
                            while(j<int(roots.size())&&roots[j].first==p);
                            propose(move(lot));
                        }
                    }
                }
                for(int i:tree){
                    int b=(edges[i].sink-2)/2;
                    arrival[b]=max(arrival[b],arrival[a]+delay(i));
                }
            }
            cerr<<"regrow "<<turn<<" gain="<<gain<<" moves="<<moves<<"/"<<tries<<" critical="<<limit<<'\n';
        }
    }

    // Move an internal collector and its launch as one physical object.
    // All incident branches are ripped up together. Keep the old tree if
    // the hard reservations, true marginal material or timing test fails.
    // The caller reconstructs the accepted pose from both sets of paths.
    void relocate(int turns){
        if(none_of(mobile.begin(),mobile.end(),[](int v){return v;}))return;
        window=finishing?980:2500;
        int n=trees.size();
        auto vacant=[&](int q){
            return !cells[q].terminal&&cells[q].uses.empty();
        };
        auto clear=[&](int a,int b){
            int c=a-area;
            if(!vacant(a)||!vacant(b)||(cells[a].stop&2))return false;
            if(c==b)return true;
            int mid=(c+b)/2;
            if(!vacant(c)||!vacant(mid)||(cells[mid+area].stop&2))return false;
            for(auto& use:cells[mid+area].uses)if(use.parent < -1)return false;
            return true;
        };
        auto mark=[&](int k,int a,int b,bool active){
            cells[a].terminal=active?2*k+1:0;
            cells[b].terminal=active?2*k+2:0;
            if(a-area!=b){
                int mid=(a-area+b)/2;
                cells[a-area].terminal=cells[mid].terminal=active?-1:0;
                if(active)cells[mid+area].stop|=2;else cells[mid+area].stop&=~2;
            }
            for(int j:trees[k])edges[j].a=a;
            for(int j:feeders[k])edges[j].b=b;
        };
        for(int turn=0;turn<turns;++turn){
            vector<int> rest(n),arrival(n);
            int gain=0,moves=0,tries=0;
            style=turn%2==0?7:6;
            for(int a=n-1;a>=0;--a)
                for(int i:trees[a])rest[a]=max(rest[a],delay(i)+rest[(edges[i].sink-2)/2]);
            int limit=*max_element(rest.begin(),rest.end());
            for(int k=0;k<n;++k){
                auto& out=trees[k];auto& in=feeders[k];
                auto incoming=[&](){
                    int eta=0;
                    for(int i:in)eta=max(eta,arrival[(edges[i].source-1)/2]+delay(i));
                    return eta;
                };
                arrival[k]=incoming();
                if(!mobile[k]||in.size()+out.size()>(finishing?18u:10u))continue;
                int a=edges[out[0]].a,b=edges[in[0]].b;
                vector<int> lot=in;
                lot.insert(lot.end(),out.begin(),out.end());
                vector<vector<int>> saved;
                int before=0,oldDelay=0;
                for(int i:lot){
                    auto& e=edges[i];remove(e);
                    before+=marginal(e);oldDelay+=delay(i);
                    saved.emplace_back(move(e.path));e.path.clear();
                }
                mark(k,a,b,false);
                int best=before,ua=a,ub=b;
                int x=a%nx,z=a%area/nx,off=(b+area-a)/2;
                for(int dx=-4;dx<=4;dx+=2)for(int dz=-4;dz<=4;dz+=2){
                    if(x+dx<0||x+dx>=nx||z+dz<0||z+dz>=nz||abs(dx)+abs(dz)>6)continue;
                    for(int sign=1;sign>=(off?-1:1);sign-=2){
                        int sx=off==1||off==-1?2*sign*off:0;
                        int sz=off==nx||off==-nx?2*sign*(off/nx):0;
                        if(x+dx+sx<0||x+dx+sx>=nx||z+dz+sz<0||z+dz+sz>=nz)continue;
                        int qa=a+dx+dz*nx,qb=qa-area+sx+sz*nx;
                        if((qa==a&&qb==b)||!clear(qa,qb))continue;
                        ++tries;
                        mark(k,qa,qb,true);
                        int cost=0,total=0,added=0;
                        for(int i:lot){
                            auto& e=edges[i];auto& siblings=trees[(e.source-1)/2];
                            if(!connect(e,siblings,int(siblings.size()),true))break;
                            cost+=marginal(e);
                            total+=delay(i);
                            if(cost>=best||int64_t(total)*10>int64_t(oldDelay)*(finishing?18:11))break;
                            add(e);++added;
                        }
                        if(added==int(lot.size())){
                            int eta=incoming(),far=0;
                            for(int i:out)far=max(far,delay(i)+rest[(edges[i].sink-2)/2]);
                            if(eta+far<=limit){
                                best=cost;ua=qa;ub=qb;
                                for(int j=0;j<added;++j)saved[j]=edges[lot[j]].path;
                            }
                        }
                        for(int j=0;j<added;++j)remove(edges[lot[j]]);
                        for(int i:lot)edges[i].path.clear();
                        mark(k,qa,qb,false);
                    }
                }
                mark(k,ua,ub,true);
                for(int j=0;j<int(lot.size());++j){
                    auto& edge=edges[lot[j]];edge.path=move(saved[j]);add(edge);
                }
                if(best<before){++moves;gain+=before-best;arrival[k]=incoming();}
            }
            cerr<<"moves "<<turn<<" gain="<<gain<<" accepted="<<moves<<"/"<<tries<<" critical="<<limit<<'\n';
        }
        window=6000;
    }

    // Fold an unbranched source suffix into the destination tree, leaving
    // every live source fork intact. The owner can change on odd faces only.
    void phase(bool earlier){
        int moves=0;
        for(auto& e:edges){
            if(feeders[(e.sink-2)/2].size()<2)continue;
            int first=(e.a/area+1),last=e.b/area;
            if(first==last)continue;
            int limit=earlier?first:last;
            if(earlier){
                for(int q:e.path){
                    if(q>=e.high)break;
                    if(cells[q].find(e.source)->refs>1)
                        limit=max(limit,q/area+1+((q/area)&1));
                }
            }else{
                for(int q:e.path)if(q>=e.high&&cells[q].find(e.sink)->refs>1){
                    limit=q/area;break;
                }
                if(!(limit&1))throw runtime_error("positive collector crossing");
            }
            if(limit*area!=e.high){
                remove(e);e.high=limit*area;add(e);++moves;
            }
        }
        cerr<<"phase early="<<earlier<<" recuts="<<moves<<'\n';
    }

    // One temporary trail can displace a few existing branches. Only the
    // proposal may overlap. Rip up each displaced branch, restore it under
    // hard exclusions and keep the whole change only if material decreases.
    // A rejection restores every path and its original timing entry.
    void exchange(int turns){
        vector<int> timing(edges.size()),arrival(trees.size()),indices;
        for(int i=0;i<int(edges.size());++i){indices.push_back(i);timing[i]=delay(i);}
        auto longest=[&](){
            fill(arrival.begin(),arrival.end(),0);
            int result=0;
            for(int k=0;k<int(trees.size());++k)for(int i:trees[k]){
                int b=(edges[i].sink-2)/2;
                arrival[b]=max(arrival[b],arrival[k]+timing[i]);
                result=max(result,arrival[b]);
            }
            return result;
        };
        int limit=longest();
        vector<int> stamp(edges.size());
        int serial=0;
        constexpr int maximum=6;
        for(int turn=0;turn<turns;++turn){
            window=1800;
            style=turn%3==0?6:turn%3==1?7:5;
            int gain=0,moves=0,swaps=0;
            shuffle(indices.begin(),indices.end(),rng);
            for(int i:indices){
                auto& e=edges[i];auto& tree=trees[(e.source-1)/2];
                remove(e);
                int before=marginal(e);
                if(before<5){add(e);continue;}
                vector<int> saved=move(e.path);e.path.clear();
                rental=turn%4==0?2:turn%4==1?5:turn%4==2?1:8;
                bool ok=connect(e,tree,int(tree.size()),true);
                rental=0;
                if(!ok||marginal(e)>=before||delay(i)>timing[i]*2+2){
                    e.path=move(saved);add(e);continue;
                }
                vector<int> displaced;
                ++serial;
                sites(e,[&](int p,int owner,int){
                    if(int(displaced.size())>maximum)return;
                    for(const auto& other:cells[p].uses){
                        int id=other.net;
                        if(id==owner)continue;
                        const auto& family=id&1?trees[(id-1)/2]:feeders[(id-2)/2];
                        int found=0;
                        for(int j:family){
                            if(j==i)continue;
                            bool hit=false;
                            sites(edges[j],[&](int q,int net,int){if(q==p&&net==id)hit=true;});
                            if(!hit)continue;
                            if(stamp[j]!=serial){displaced.push_back(j);stamp[j]=serial;}
                            if(int(displaced.size())>maximum||++found==other.refs)break;
                        }
                        if(int(displaced.size())<=maximum&&found!=other.refs)
                            throw runtime_error("incomplete mesh branch accounting");
                    }
                });
                if(int(displaced.size())>maximum){e.path=move(saved);add(e);continue;}
                shuffle(displaced.begin(),displaced.end(),rng);
                vector<vector<int>> copies;
                for(int j:displaced){
                    auto& leg=edges[j];remove(leg);before+=marginal(leg);
                    copies.emplace_back(move(leg.path));leg.path.clear();
                }
                int after=marginal(e);add(e);
                int added=0;
                for(int j:displaced){
                    auto& leg=edges[j];auto& siblings=trees[(leg.source-1)/2];
                    if(!connect(leg,siblings,int(siblings.size()),true))break;
                    after+=marginal(leg);
                    if(after>=before||delay(j)>timing[j]*2+2)break;
                    add(leg);++added;
                }
                bool success=added==int(displaced.size())&&after<before;
                if(success){
                    timing[i]=delay(i);
                    for(int j:displaced)timing[j]=delay(j);
                    success=longest()<=limit;
                }
                if(success){
                    gain+=before-after;++moves;if(added)++swaps;
                    continue;
                }
                remove(e);
                for(int j=0;j<added;++j)remove(edges[displaced[j]]);
                for(int t=0;t<int(displaced.size());++t){
                    int j=displaced[t];auto& leg=edges[j];
                    leg.path=move(copies[t]);add(leg);timing[j]=delay(j);
                }
                e.path=move(saved);add(e);timing[i]=delay(i);
            }
            cerr<<"exchange "<<turn<<" gain="<<gain<<" moves="<<moves<<" swaps="<<swaps<<'\n';
            if(!moves)break;
        }
        window=6000;
    }
    void compactTrees(){
        // The fast pass establishes a legal, short critical path. This
        // second pass can spend its slack to coalesce distant branches.
        finishing=true;
        window=2400;
        regrow(7);
        relocate(3);
        window=2400;
        regrow(6);
        exchange(4);
        phase(true);
        exchange(2);
        phase(false);
        regrow(4);
        style=7;
        polish(1);
        finishing=false;
    }

    // Trial one common negative collector before its final rank. Route
    // every feeder to a free odd-plane junction, then the single trunk to
    // the physical sink. The detached trunk must never reuse a feeder.
    void earlyJoin(int turns){
        bool savedCollect=collect;
        collect=false;
        int n=trees.size();
        for(int turn=0;turn<turns;++turn){
            vector<int> rest(n),arrival(n);
            for(int a=n-1;a>=0;--a)
                for(int i:trees[a])rest[a]=max(rest[a],delay(i)+rest[(edges[i].sink-2)/2]);
            int limit=*max_element(rest.begin(),rest.end());
            int gain=0,taken=0,tried=0,fails=0,late=0;
            style=turn%2==0?7:6;window=2200;
            for(int b=0;b<n;++b){
                auto& lot=feeders[b];if(lot.empty())continue;
                int last=edges[lot.front()].b/area,earliest=0;
                for(int i:lot)earliest=max(earliest,edges[i].a/area+1);
                auto trial=[&](){
                    int h=earliest;
                    if(turn%3==1)h+=2*((last-earliest)/4);
                    if(turn%3==2)h=last-2;
                    // A shared trunk must begin after every participating
                    // launch. An even face would implement the wrong merge.
                    int dest=edges[lot.front()].b;
                    ++tried;
                    int before=0,after=0,oldDelay=0,newDelay=0;
                    vector<vector<int>> old;
                    vector<int> cuts,xs,zs;
                    int hot=-1,hotx=0,hotz=0;
                    for(int i:lot){
                        auto& e=edges[i];remove(e);oldDelay+=delay(i);before+=marginal(e);
                        int p=e.a;
                        if(turn%4!=0)for(int q:e.path){if(q/area>h)break;p=q;}
                        xs.push_back(p%nx);zs.push_back(p%area/nx);
                        if(weight(e.source)>hot){hot=weight(e.source);hotx=xs.back();hotz=zs.back();}
                        cuts.push_back(e.high);old.emplace_back(move(e.path));e.path.clear();
                    }
                    xs.push_back(dest%nx);zs.push_back(dest%area/nx);
                    auto median=[](vector<int>& v){sort(v.begin(),v.end());return v[v.size()/2];};
                    int x=median(xs),z=median(zs);
                    if(turn%4==2){x=hotx;z=hotz;}
                    if(turn%4==3){x=dest%nx;z=dest%area/nx;}
                    int junction=-1;
                    for(int r=0;r<=6&&junction<0;++r)for(int u=x-r;u<=x+r&&junction<0;++u){
                        int dz=r-abs(u-x);
                        for(int v:{z-dz,z+dz}){
                            if(u<0||u>=nx||v<0||v>=nz||((u|v)&1))continue;
                            int q=at(u,h,v);
                            if(!cells[q].terminal&&cells[q].uses.empty()&&!(cells[q].stop&1)){
                                junction=q;break;
                            }
                        }
                    }
                    vector<Arc> heads;
                    if(junction!=-1)for(int i:lot){
                        auto& e=edges[i];auto& tree=trees[(e.source-1)/2];
                        Arc head={e.source,e.sink,e.a,junction,h*area,{}};
                        if(!connect(head,tree,int(tree.size()),true))break;
                        add(head);heads.emplace_back(move(head));
                    }
                    bool ok=heads.size()==lot.size();
                    Arc tail={2*b+2,2*b+2,junction,dest,(last+1)*area,{}};
                    if(ok){
                        detached=true;
                        ok=connect(tail,{},0,true);
                        detached=false;
                    }
                    for(auto& e:heads)remove(e);
                    int added=0;
                    if(ok){
                        for(int k=0;k<int(lot.size());++k){
                            int i=lot[k];auto& e=edges[i];
                            e.path=move(heads[k].path);
                            e.high=h*area;
                            e.path.insert(e.path.end(),tail.path.begin()+1,tail.path.end());
                            int time=delay(i);
                            if(arrival[(e.source-1)/2]+time+rest[b]>limit){++late;break;}
                            after+=marginal(e);newDelay+=time;add(e);++added;
                        }
                    }else ++fails;
                    if(added==int(lot.size())&&after<before&&int64_t(newDelay)*10<=int64_t(oldDelay)*16){
                        ++taken;gain+=before-after;
                    }else{
                        for(int j=0;j<added;++j)remove(edges[lot[j]]);
                        for(int j=0;j<int(lot.size());++j){
                            auto& e=edges[lot[j]];e.high=cuts[j];e.path=move(old[j]);add(e);
                        }
                    }
                };
                if(lot.size()>1&&earliest<last)trial();
                for(int i:lot)arrival[b]=max(arrival[b],arrival[(edges[i].source-1)/2]+delay(i));
            }
            cerr<<"capture "<<turn<<" moves="<<taken<<"/"<<tried<<" gain="<<gain<<" failed="<<fails<<" late="<<late<<" critical="<<limit<<'\n';
        }
        collect=savedCollect;window=6000;
    }

    // Count each physical object once. Includes every extra pair of
    // inverters between decks, not just the number of logical plane changes.
    struct Inventory {
        int64_t blocks=0,diodes=0,torches=0,activity=0;
    };
    Inventory inventory(){
        Inventory out;
        auto driver=[&](const Arc& e,int p){
            int id=e.owner(p);
            const auto* c=cells[p].find(id);
            return id==e.sink&&c->refs>1?id:e.source;
        };
        ++epoch;
        for(const auto& e:edges)sites(e,[&](int p,int,int parent){
            if(seen[p]==epoch)return;
            seen[p]=epoch;
            if(parent < -1){
                ++out.diodes;out.blocks+=2;
                out.activity+=charge[(driver(e,p)-1)/2];
            }else ++out.blocks;
        });
        ++epoch;
        for(const auto& e:edges)for(int j=1;j<int(e.path.size());++j){
            int p=e.path[j-1];
            if(e.path[j]!=p+area||seen[p]==epoch)continue;
            seen[p]=epoch;
            int rises=1+gap[p/area]/2;
            out.torches+=rises;out.blocks+=2*rises-1;
            out.activity+=7LL*rises*charge[(driver(e,p)-1)/2];
        }
        return out;
    }
    // Passes after legalization are transactional. A lower price alone
    // cannot excuse a more expensive or more active final physical board.
    void priceSwitching(){
        if(charge.empty())return;
        Inventory before=inventory();
        vector<Arc> original=edges;
        finishing=true;
        divisor=1;
        earlyJoin(5);
        window=2100;
        regrow(7);
        exchange(4);
        phase(true);
        exchange(3);
        phase(false);
        // Recover material from the shorter, less active arms. Retain a
        // smaller price on the busiest trunks so savings survive the pass.
        divisor=4;
        relocate(3);
        regrow(6);
        exchange(3);
        phase(true);
        exchange(2);
        phase(false);
        divisor=0;
        regrow(4);
        exchange(2);
        finishing=false;
        Inventory after=inventory();
        bool keep=after.blocks<=before.blocks&&after.torches<=before.torches&&
            after.activity<=before.activity&&after.diodes*100<=before.diodes*101;
        cerr<<"switching blocks="<<before.blocks<<"->"<<after.blocks
            <<" torches="<<before.torches<<"->"<<after.torches
            <<" diodes="<<before.diodes<<"->"<<after.diodes
            <<" cost="<<before.activity<<"->"<<after.activity<<" accepted="<<keep<<'\n';
        // This is the last optimization. Emission only reads the chosen
        // paths. The Python checker independently rebuilds all resources.
        if(!keep)edges=move(original);
    }

    void polish(int turns){
        // Once legal, reroute one limb at a time under hard exclusions.
        // No route gets slower and an unsuccessful change is transactional.
        for(int turn=0;turn<turns;++turn){
            int before=0,after=0,accepted=0;
            shuffle(order.begin(),order.end(),rng);
            for(int k:order){
                auto& tree=trees[k];
                shuffle(tree.begin(),tree.end(),rng);
                for(int j=0;j<int(tree.size());++j){
                    swap(tree[j],tree.back());
                    auto& edge=edges[tree.back()];
                    remove(edge);
                    int was=marginal(edge),len=pathDelay(edge);
                    vector<int> saved=edge.path;
                    bool ok=connect(edge,tree,int(tree.size())-1,true);
                    int now=ok?marginal(edge):INF;
                    int current=ok?pathDelay(edge):INF;
                    if(ok&&current<=len&&(now<was||(now==was&&current<len))){
                        before+=was;after+=now;++accepted;
                    }else edge.path=move(saved);
                    add(edge);
                    swap(tree[j],tree.back());
                }
            }
            cerr<<"polish "<<turn<<" moves="<<accepted<<" gain="<<before-after<<'\n';
            if(!accepted)break;
        }
    }
    void run(){
        int best=INF,stale=0;
        for(int turn=0;turn<rounds;++turn){
            shifts=resume||turn>=min(5,rounds/2);
            int price=turn+(resume?32:0);
            penalty=min(5000,12+price*9);
            bool reverse=turn%3==2;
            auto& targets=reverse?reverseOrder:order;
            shuffle(targets.begin(),targets.end(),rng);
            int routed=0;
            for(int k:targets){
                auto& tree=reverse?feeders[k]:trees[k];
                if((turn||resume)&&none_of(tree.begin(),tree.end(),[&](int i){return crowded(i);}))continue;
                if(price>7&&price%9!=0){
                    // The first pass of a continuation also has to supply
                    // every branch invalidated by the new reservations.
                    local=turn>12;
                    routed+=repair(tree,reverse);
                    local=false;
                    continue;
                }
                // Pull the full tree: removing just one sink leaves its
                // congested shared trunk occupied by the remaining siblings.
                for(int i:tree)remove(edges[i]);
                if(turn%5==0){
                    sort(tree.begin(),tree.end(),[&](int i,int j){
                        return edges[i].high<edges[j].high||
                            (edges[i].high==edges[j].high&&i<j);
                    });
                }else shuffle(tree.begin(),tree.end(),rng);
                int added=0;
                for(int i:tree){
                    auto& edge=edges[i];
                    if(!connect(edge,tree,reverse?0:added++))
                        throw runtime_error("isolated mesh contact "+to_string(i));
                    add(edge);
                    ++routed;
                }
            }
            int over=0;
            for(auto& c:cells){
                int excess=int(c.uses.size())-1;
                if(excess>0){
                    over+=excess;
                    c.history=min(50000,c.history+excess*(9+min(180,price)));
                }else if(turn%23==22){
                    c.history=c.history*9/10;
                }
            }
            if(over<best){stale=0;best=over;}else ++stale;
            if(turn<8||turn%10==9||over==0)
                cerr<<"mesh pass="<<turn+1<<" rerouted="<<routed<<" conflicts="<<over<<'\n';
            if(!over||turn+1==rounds||stale>90){
                if(!over){
                    polish(1);
                    regrow(6);
                    relocate(2);
                    regrow(4);
                    style=7;
                    collect=true;
                    phase(true);
                    polish(2);
                    phase(false);
                    regrow(2);
                    phase(true);
                    polish(1);
                    phase(false);
                    compactTrees();
                    priceSwitching();
                }
                cout<<over<<' '<<turn+1<<' '<<edges.size()<<'\n';
                for(const auto& e:edges){
                    for(int q:e.path)cout<<q<<' ';
                    cout<<'\n';
                }
                return;
            }
        }
    }
};

int main(){
    ios::sync_with_stdio(false);cin.tie(nullptr);
    try{
        cin>>ws;
        if(cin.peek()=='S')shrink();
        else if(cin.peek()=='C')minCut();
        else if(cin.peek()=='M'){Mesh mesh;mesh.input();mesh.run();}
        else{Search s;s.input();s.run();s.output();}
    }
    catch(const exception& e){cerr<<e.what()<<'\n';return 1;}
}
