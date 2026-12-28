// Pitch-two continuation router for the measured SERV comparison. C++17.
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
#include <random>
#include <stdexcept>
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
    vector<vector<int>> byStage;
    vector<int> group;
    vector<Route> original;
    int area, penalty=22;
    vector<Wire> nets;
    vector<int> occupancy,price,memory,active,hot,blocked;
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
            w.lane=w.fixed>=0?w.fixed:clamp(w.lane,w.low,w.high);
            for(int j=0;j<cnt;j++){
                if(!(cin>>v)||v<0||v>=i||nets[v].stage!=w.stage-1)
                    throw runtime_error("bad wiring dependency");
                w.from.push_back(v);nets[v].to.push_back(i);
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
    void run(){
        for(int i=0;i<n;++i)commit(i);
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
                if(!cleanup&&step>6&&hot[i]==0&&step%10&&rng()%max(1,effort))continue;
                relocate(i,temp);
            }
            if(exchange>0&&!cleanup&&step>3&&step%3==2){
                for(int i:active)if(hot[i])pairPass(i,exchange);
            }
            stale=observe(step)?stale+1:0;
            if(!best.conflicts&&++legal>=4)break;
            if(stale>180&&best.conflicts>20)break;
            if(stale>320)break;
        }
    }
    void output() const {
        cout<<best.conflicts<<' '<<best.length<<' '<<best.projected<<'\n';
        for(auto point:best.coords)cout<<point[0]<<' '<<point[1]<<' '<<point[2]<<'\n';
    }
};
int main(){
    ios::sync_with_stdio(false);cin.tie(nullptr);
    try{Search s;s.input();s.run();s.output();}
    catch(const exception& e){cerr<<e.what()<<'\n';return 1;}
}
