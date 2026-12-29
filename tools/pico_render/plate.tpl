<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=1600">
<title>MineChip · PicoRV32 优化对比</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#0c141e;color:#f3f6f9}
body{font-family:"Segoe UI","Microsoft YaHei UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{width:1600px;height:900px;padding:39px 52px 35px;display:grid;grid-template-rows:82px 562px 1fr}
header,.title,.brand,.attrs,.ruler,.metric-head,.values{display:flex;align-items:center}
header{justify-content:space-between;border-bottom:1px solid #394956;padding-bottom:26px}
.title{gap:24px;align-items:baseline}
h1{font-size:51px;line-height:1;font-weight:650;letter-spacing:-1.8px;margin:0}
#scope{font-size:26px;color:#d2dae3;font-weight:500;letter-spacing:.4px}
.brand{font-weight:600;gap:11px;font-size:24px;color:#c0ccd5}
#pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}
figure{margin:0;display:flex;flex-direction:column}
.attrs{height:74px;justify-content:space-between;padding-right:2px}
h2{margin:0;font-size:25px;line-height:1;font-weight:600}
figure+figure h2,.down{color:#a6e995}
.dims{font:22px Consolas,"Cascadia Mono",monospace;color:#c2cfd9;letter-spacing:.25px}
.photo{position:relative}
img{display:block;width:100%;height:auto}
.ruler{position:absolute;left:22px;bottom:21px;gap:10px;color:#c4ced8;font-size:17px}
.ruler i{height:9px;border:solid #b5c4d2;border-width:0 1.5px 1.5px}
#stats{border-top:1px solid #394956;padding:25px 0 20px;display:grid;grid-template-columns:1.06fr 1.16fr 1fr}
.item{padding:0 40px;border-left:1px solid #364554}
.item:first-child{padding-left:0;border:0}.item:last-child{padding-right:0}
.metric-head{gap:20px;color:#c7d1db;font-size:22px;line-height:1.3}
.change{font-size:24px;line-height:1.2;font-weight:650}
.values{gap:20px;margin-top:12px;font-size:36px;font-weight:600;letter-spacing:-.4px;line-height:1}
.old{font-weight:400;color:#a2b2c3}.arrow{font-size:29px;color:#748a9f}
footer{font-size:17px;color:#98aaba;display:flex;justify-content:space-between;align-items:end}
</style>
<main>
<header>
  <div class="title"><h1>PicoRV32</h1><span id="scope">$scope</span></div>
  <div class="brand">MineChip</div>
</header>
<section id="pair">
  <figure>
    <div class="attrs"><h2>优化前</h2><span class="dims">$before_dims</span></div>
    <div class="photo"><img alt="优化前" src="$before_src"><div class="ruler"><i style="width:$ruler"></i>128 格</div></div>
  </figure>
  <figure>
    <div class="attrs"><h2>优化后</h2><span class="dims">$after_dims</span></div>
    <div class="photo"><img alt="优化后" src="$after_src"><div class="ruler"><i style="width:$ruler"></i>128 格</div></div>
  </figure>
</section>
<section id="stats">$metrics</section>
<footer><span>$note</span><span>$scale_note</span></footer>
</main>
</html>
