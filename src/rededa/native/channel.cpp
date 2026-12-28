// Two-axis negotiated interval routing. C++17, standard library only.
// Every variable represents a track ID. Its neighbors determine the span
// of its conductor. Moving it reroutes precisely its incident hyperedges.
#include <algorithm>
#include <cmath>
#include <iostream>
#include <limits>
#include <numeric>
#include <random>
#include <vector>
#include <string>
using namespace std;
struct Range {
    int lo, hi, sign, a, b;
    int size() const { return hi-lo+1+b-a+1; }
};
struct Track {
    int d=0, fix=-1, pin=-1, lane=0, inv=0, seed=0, lo=0, hi=0;
    vector<int> in, out, touch;
    Range path{};
};
struct Router {
    int nx,nz,depth,n,iters,attempt,verbose,seed;
    mt19937 rng;
    vector<Track> nets;
    vector<int> occ,history,cost,order,hot;
    int price=10;
    long long best=numeric_limits<long long>::max();
    vector<pair<int,int>> answer;
    int length(int d) const {return d%2?nz:nx;}
    int width(int d) const {return d%2?nx:nz;}
    int base(int i) const {
        const Track& t=nets[i];return t.d*2*nx*nz+t.lane*length(t.d);
    }

    Range bounds(int i) const {
        auto& t=nets[i];int lo=1000000,hi=-1;
        for (auto v:t.in){lo=min(lo,nets[v].lane);hi=max(hi,nets[v].lane);}
        int a=1000000,b=-1;
        for (auto v:t.out){a=min(a,nets[v].lane);b=max(b,nets[v].lane);}
        if(t.pin>=0){a=min(a,t.pin);b=max(b,t.pin);}
        if(hi<0)return {0,-1,0,b<0?0:a,b};
        if(t.inv)return {lo,hi,2,a,b};
        int launch=clamp(a,lo,hi);
        if(b<0)launch=(lo+hi)/2;
        return {lo,hi,0,min(launch,a),max(launch,b)};
    }
    int score(int off,int a,int z) const {
        int s=0;
        for(int j=off+a;j<=off+z;j++)s+=cost[j];
        return s;
    }
    int choose(int i,Range &r) const {
        const int start=base(i), out=start+nx*nz;
        int s=score(start,r.lo,r.hi);
        if(r.sign!=2) return s+score(out,r.a,r.b);
        int l=r.lo-1, h=r.hi+1;
        int left=l>=0 ? cost[start+l]+score(out,min(l,r.a),max(l,r.b)):100000000;
        int right=h<length(nets[i].d)?cost[start+h]+score(out,min(h,r.a),max(h,r.b)):100000000;
        if(left==100000000 && right==100000000){
            if(r.b<0)r.a=0;
            return 100000000;
        }
        if(left<right || (left==right && r.lo+r.hi>length(nets[i].d))){
            r.lo=l;r.sign=-1;r.a=min(r.a,l);r.b=max(r.b,l);return s+left;
        }
        r.hi=h;r.sign=1;r.a=min(r.a,h);r.b=max(r.b,h);return s+right;
    }
    void update(int i,int delta){
        int b=base(i);auto& r=nets[i].path;
        for(int j=b+r.lo;j<=b+r.hi;j++){
            occ[j]+=delta;
            cost[j]+=price*delta;
        }
        b+=nx*nz;
        for(int j=b+r.a;j<=b+r.b;j++){
            occ[j]+=delta;
            cost[j]+=price*delta;
        }
    }
    void initialize(){
        int L;
        if(!(cin>>n>>nx>>nz>>depth>>iters>>seed>>verbose))throw runtime_error("missing routing problem");
        if(nx<2||nz<2||depth<0||n<1||n>2000000||1LL*nx*nz*(depth+1)>80000000)
            throw runtime_error("invalid grid size");
        rng.seed(seed);
        nets.resize(n);
        for(int i=0;i<n;i++){
            auto& t=nets[i];int count;
            cin>>t.d>>t.fix>>t.pin>>t.inv>>t.seed>>t.lo>>t.hi>>count;
            if(!cin||count>n||count<0||t.d<0||t.d>depth||t.fix>=width(t.d)||t.pin>=length(t.d))
                throw runtime_error("invalid track record");
            for(int j=0;j<count;j++){
                int prev;cin>>prev;
                if(prev<0||prev>=i||nets[prev].d+1!=t.d)throw runtime_error("invalid layer dependency");
                t.in.push_back(prev);nets[prev].out.push_back(i);
            }
            if(t.lo<0||t.lo>t.hi||t.hi>=width(t.d))throw runtime_error("bad track window");
            t.lane=t.fix>=0?t.fix:clamp(t.seed,t.lo,t.hi);
        }
        L=2*nx*nz*(depth+1);
        history.resize(L);occ.resize(L);cost.resize(L);hot.resize(n);
        for(int i=0;i<n;i++){
            Track &t=nets[i];
            if(t.fix<0 && (t.pin>=0 || !t.in.empty() || !t.out.empty()))order.push_back(i);
            t.touch=t.in;t.touch.insert(t.touch.end(),t.out.begin(),t.out.end());
            t.touch.push_back(i);
            sort(t.touch.begin(),t.touch.end());
            t.touch.erase(unique(t.touch.begin(),t.touch.end()),t.touch.end());
        }
    }
    void setPrices(int step){
        price=min(18000, 22+step*7);
        for(size_t j=0;j<occ.size();j++){
            if(occ[j]>1)history[j]+=max(5,price/7)*(occ[j]-1);
            else if(step>0 && step%7==0)history[j]=history[j]*9/10;
            history[j]=min(history[j],150000);
            cost[j]=4+price*occ[j]+history[j];
        }
    }
    void move(int i,int temp){
        Track& t=nets[i];int orig=t.lane;
        for(int v:t.touch)update(v,-1);
        Range mine=bounds(i);
        int winner=orig;
        long long bestscore=numeric_limits<long long>::max();
        for(int a=t.lo;a<=t.hi;a++){
            t.lane=a;
            Range r=mine;
            long long s=choose(i,r);
            for(int j:t.touch){
                if(j==i)continue;
                if(s-temp>bestscore) break;
                r=bounds(j);
                s+=choose(j,r);
            }
            if(temp)s-=rng()%temp;
            if(s<bestscore || (s==bestscore && a==orig)){
                bestscore=s;winner=a;
            }
        }
        t.lane=winner;
        for(int j:t.touch){
            auto& v=nets[j];v.path=bounds(j);
            choose(j,v.path);

            update(j,1);
        }
    }
    void solve(){
        fill(cost.begin(),cost.end(),4);
        for(int i=0;i<n;i++){
            auto& t=nets[i];t.path=bounds(i);
            choose(i,t.path);
            update(i,1);
        }
        int stale=0,legal=0;
        for(int step=0;step<iters;step++){
            setPrices(step);
            int temp = step<5?18:(step%11==10?price/2:4);
            if(legal)temp=0;
            shuffle(order.begin(),order.end(),rng);
            for(int i:order){
                if(step>8 && hot[i]==0 && step%10!=0 && rng()%17!=0 && !legal)continue;
                move(i,temp);
            }
            long long overflow=0,length=0;
            fill(hot.begin(),hot.end(),0);
            for(int i=0;i<n;i++){
                auto r=nets[i].path;
                length+=r.size();
                int b=base(i);
                bool hit=r.sign==2;
                if(hit)overflow++;
                for(int j=b+r.lo;j<=b+r.hi;j++)if(occ[j]>1){
                    overflow+=occ[j]-1;hit=true;
                }
                b+=nx*nz;
                for(int j=b+r.a;j<=b+r.b;j++)if(occ[j]>1){
                    overflow+=occ[j]-1;hit=true;
                }
                if(hit)for(int j:nets[i].touch)hot[j]++;
            }
            if(verbose && (step<6||step%10==9||overflow==0))
                cerr<<step<<" conflicts="<<overflow<<" wire="<<length<<'\n';
            long long val=overflow*100000000LL+length;
            if(val<best){
                stale=0;best=val;answer.clear();
                for(auto&t:nets)answer.push_back({t.lane,t.path.sign});
            }else ++stale;
            if(!overflow){
                fill(history.begin(),history.end(),0);
                if(++legal>=3)break;
            }
            if(stale>100 && best/100000000>80)break;
        }
        cout<<best/100000000<<" "<<best%100000000<<"\n";
        for(auto [lane,sign]:answer)cout<<lane<<' '<<sign<<'\n';
    }
};
int main(){
    ios::sync_with_stdio(false);cin.tie(nullptr);
    try { Router router;router.initialize();router.solve(); }
    catch(const exception &e){cerr<<e.what()<<"\n";return 1;}
}
