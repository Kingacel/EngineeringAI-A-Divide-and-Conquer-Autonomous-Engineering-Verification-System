"""PLAN SECTION 17 / first milestone - self-contained 3D viewer with cell selection and 27-cell highlighting.

HOW IT WORKS
    `export_viewer(result, path)` writes ONE html file (no libraries, no network): objects drawn as
    wireframe boxes / pipe polylines coloured by discipline, the spatial grid optionally overlaid,
    and findings (clash / clearance markers) as red / amber dots. Sliders pick a cell M[q1,q2,q3];
    the 3x3x3 (or wider, via the radius slider) neighbourhood is highlighted and the candidate
    object ids found by the scan are listed - exactly the plan's milestone. Drag to orbit, wheel
    to zoom. The data blob is embedded JSON generated from the analysis result.
"""
from __future__ import annotations

import json
from pathlib import Path

HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>AEC-Verify viewer</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{--bg:#fff;--fg:#1a1a1a;--mut:#666;--bd:#d0d0d0;--panel:#f6f6f4}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--mut:#9a9a9a;--bd:#333;--panel:#202020}}
body{margin:0;font:14px system-ui,sans-serif;background:var(--bg);color:var(--fg);display:flex;flex-wrap:wrap}
#c{flex:1 1 560px;min-width:300px;height:70vh;border-bottom:1px solid var(--bd);touch-action:none}
#side{flex:1 1 280px;padding:10px;max-height:70vh;overflow:auto;background:var(--panel)}
label{display:block;margin:6px 0;color:var(--mut)} input[type=range]{width:100%} h3{margin:8px 0 4px;font-size:14px}
.chip{display:inline-block;padding:1px 6px;margin:1px;border:1px solid var(--bd);border-radius:10px;font-size:12px}
.f{border-left:4px solid #d33;padding:2px 6px;margin:4px 0;font-size:12px}.f.w{border-color:#e8a000}
</style></head><body><canvas id="c"></canvas><div id="side"><b id="title"></b>
<label>Q1 (x) <span id="v1"></span><input id="q1" type="range" min="0" value="0"></label>
<label>Q2 (y) <span id="v2"></span><input id="q2" type="range" min="0" value="0"></label>
<label>Q3 (z) <span id="v3"></span><input id="q3" type="range" min="0" value="0"></label>
<label>Neighbour radius (cells) <span id="vr"></span><input id="r" type="range" min="1" max="4" value="1"></label>
<label><input id="grid" type="checkbox"> show grid</label>
<h3>Scan result</h3><div id="scan"></div><h3>Findings</h3><div id="finds"></div>
<p style="color:var(--mut);font-size:12px">Candidates only: sharing a cell is not a collision. Findings come from exact geometry checks.</p></div>
<script>
const D=__DATA__;const cv=document.getElementById('c'),g=cv.getContext('2d');
const COL={STRUCTURAL:'#2f6fd0',MECHANICAL:'#1d9e75',ELECTRICAL:'#d98a00',CIVIL:'#8a6d3b',MACHINE_DESIGN:'#8b4fc8',UNCLASSIFIED:'#888'};
let yaw=-0.7,pitch=0.5,zoom=1,drag=null;const c0=D.center;
function proj(p){let x=p[0]-c0[0],y=p[1]-c0[1],z=p[2]-c0[2];let a=Math.cos(yaw),b=Math.sin(yaw);let x1=x*a-y*b,y1=x*b+y*a;
let c=Math.cos(pitch),s=Math.sin(pitch);let y2=y1*c-z*s,z2=y1*s+z*c;const k=Math.min(cv.width,cv.height)/(D.span*1.3)*zoom;return[cv.width/2+x1*k,cv.height/2-z2*k,y2]}
function line(a,b,col,w){const A=proj(a),B=proj(b);g.strokeStyle=col;g.lineWidth=w||1;g.beginPath();g.moveTo(A[0],A[1]);g.lineTo(B[0],B[1]);g.stroke()}
function box(lo,hi,col,w){const v=[];for(let i=0;i<8;i++)v.push([i&1?hi[0]:lo[0],i&2?hi[1]:lo[1],i&4?hi[2]:lo[2]]);
[[0,1],[2,3],[4,5],[6,7],[0,2],[1,3],[4,6],[5,7],[0,4],[1,5],[2,6],[3,7]].forEach(e=>line(v[e[0]],v[e[1]],col,w))}
function cellBox(q){const o=D.origin,s=D.cell;return[[o[0]+q[0]*s,o[1]+q[1]*s,o[2]+q[2]*s],[o[0]+(q[0]+1)*s,o[1]+(q[1]+1)*s,o[2]+(q[2]+1)*s]]}
function sel(){return[+q1.value,+q2.value,+q3.value]}
function scan(q,r){const ids=new Set(),cells=[];for(let i=-r;i<=r;i++)for(let j=-r;j<=r;j++)for(let k=-r;k<=r;k++){const n=[q[0]+i,q[1]+j,q[2]+k];
if(n.some((v,a)=>v<0||v>=D.dims[a]))continue;const key=n.join(',');const c=D.cells[key];if(c){cells.push(n);c.forEach(x=>ids.add(x))}}return{ids:[...ids].sort(),cells}}
function draw(){cv.width=cv.clientWidth;cv.height=cv.clientHeight;g.clearRect(0,0,cv.width,cv.height);
if(grid.checked)Object.keys(D.cells).forEach(k=>{const q=k.split(',').map(Number),b=cellBox(q);box(b[0],b[1],'rgba(128,128,128,.25)',.5)});
const q=sel(),r=+document.getElementById('r').value,S=scan(q,r);const hi=new Set(S.ids);
D.objects.forEach(o=>{const col=hi.has(o.id)?COL[o.disc]||'#888':(COL[o.disc]||'#888')+'55';const w=hi.has(o.id)?2:1;
if(o.kind==='pipe')for(let i=0;i<o.pts.length-1;i++)line(o.pts[i],o.pts[i+1],col,w+1);else box(o.lo,o.hi,col,w)});
const nb=D.cell;S.cells.forEach(n=>{const b=cellBox(n);box(b[0],b[1],'rgba(220,60,60,.45)',1)});const b=cellBox(q);box(b[0],b[1],'#d33',2.5);
D.findings.forEach(f=>{const P=proj(f.loc);g.fillStyle=f.sev==='clash'?'#d33':'#e8a000';g.beginPath();g.arc(P[0],P[1],5,0,7);g.fill()});
v1.textContent=q[0];v2.textContent=q[1];v3.textContent=q[2];vr.textContent=r;
document.getElementById('scan').innerHTML='<div>'+S.cells.length+' occupied of '+(Math.pow(2*r+1,3))+' cells scanned</div>'+S.ids.map(i=>'<span class="chip">'+i+'</span>').join('')}
q1.max=D.dims[0]-1;q2.max=D.dims[1]-1;q3.max=D.dims[2]-1;title.textContent=D.name+' - '+D.status;
finds.innerHTML=D.findings.map(f=>'<div class="f '+(f.sev==='clash'?'':'w')+'">'+f.text+'</div>').join('')||'<i>none</i>';
['q1','q2','q3','r','grid'].forEach(i=>document.getElementById(i).oninput=draw);
cv.onpointerdown=e=>{drag=[e.clientX,e.clientY];cv.setPointerCapture(e.pointerId)};cv.onpointerup=()=>drag=null;
cv.onpointermove=e=>{if(!drag)return;yaw+=(e.clientX-drag[0])*.01;pitch=Math.max(-1.5,Math.min(1.5,pitch+(e.clientY-drag[1])*.01));drag=[e.clientX,e.clientY];draw()};
cv.onwheel=e=>{e.preventDefault();zoom*=e.deltaY<0?1.1:.9;draw()};addEventListener('resize',draw);draw();
</script></body></html>"""


def export_viewer(result, path) -> Path:
    from .core.geometry import PipeShape
    m = result.matrix
    objs = []
    for o in result.model.objects:
        d = result.classification[o.id]["discipline"]
        if isinstance(o.shape, PipeShape):
            objs.append({"id": o.id, "disc": d, "kind": "pipe", "pts": [list(p) for p in o.shape.points]})
        else:
            b = o.aabb(); objs.append({"id": o.id, "disc": d, "kind": "box", "lo": list(b.lo), "hi": list(b.hi)})
    b = result.model.bounds()
    finds = [{"loc": k["location"], "sev": "clash" if k["status"] == "GEOMETRIC_CLASH" else "clr",
              "text": f"{k['status']}: {k['a']} / {k['b']} measured {k['measured_mm']} mm, required {k['required_mm']} mm ({k['section']})"}
             for k in result.clearances if k["status"] in ("GEOMETRIC_CLASH", "CLEARANCE_VIOLATION")]
    data = {"name": result.model.name, "status": result.final_status, "origin": list(m.origin), "cell": m.cell, "dims": list(m.dims),
            "center": list(b.center), "span": max(b.size) or 1.0, "objects": objs, "findings": finds,
            "cells": {",".join(map(str, q)): sorted(s.fragments) for q, s in m.sections.items() if not s.empty}}
    p = Path(path); p.write_text(HTML.replace("__DATA__", json.dumps(data)), encoding="utf-8")
    return p
