// Pitch-two continuation and local multilayer routing. C++17.
// Choose a row, its two occupied intervals and their shared launch contact.
// Three degrees of freedom differ from a single-conductor interval router:
// (1) A launch can slide through the gap between input and output terminals.
// (2) Two loads of one source must be on distinct lanes, and vice versa.
// (3) The initial tracks can come from a previous, slightly larger solution.
#include <algorithm>
#include <array>
#include <cstdint>
#include <iostream>
#include <limits>
#include <queue>
#include <random>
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
int main(){
    ios::sync_with_stdio(false);cin.tie(nullptr);
    try{
        cin>>ws;
        if(cin.peek()=='S')shrink();
        else if(cin.peek()=='C')minCut();
        else{Search s;s.input();s.run();s.output();}
    }
    catch(const exception& e){cerr<<e.what()<<'\n';return 1;}
}
