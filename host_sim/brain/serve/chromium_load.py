"""Headless-Chromium WebGL2 GPU load for the GPU-swap ruling measurement (contract §9 brain-serve B, §12).

Runs with a Python that has Playwright (the main venv).  Launches Chromium with the GPU flags the recorder will use,
reports the real WebGL renderer string (SwiftShader = CPU fallback, flagged), and keeps the GPU busy with a
full-screen fragment-shader loop at 1920x1080 for `--seconds`.  Prints one JSON line.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

PAGE = """<!doctype html><html><body style="margin:0"><canvas id=c width=1920 height=1080></canvas><script>
const c=document.getElementById('c');const g=c.getContext('webgl2');
const dbg=g.getExtension('WEBGL_debug_renderer_info');
window.renderer=dbg?g.getParameter(dbg.UNMASKED_RENDERER_WEBGL):g.getParameter(g.RENDERER);
function sh(t,s){const x=g.createShader(t);g.shaderSource(x,s);g.compileShader(x);return x;}
const p=g.createProgram();
g.attachShader(p,sh(g.VERTEX_SHADER,`#version 300 es
in vec2 a;void main(){gl_Position=vec4(a,0.,1.);}`));
g.attachShader(p,sh(g.FRAGMENT_SHADER,`#version 300 es
precision highp float;uniform float t;out vec4 o;void main(){vec2 u=gl_FragCoord.xy/1000.;float s=0.;
for(int i=0;i<ITER;i++){s+=sin(u.x*float(i)+t)*cos(u.y*float(i)-t);}o=vec4(fract(s),0.3,0.5,1.);}`));
g.linkProgram(p);g.useProgram(p);const b=g.createBuffer();g.bindBuffer(g.ARRAY_BUFFER,b);
g.bufferData(g.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),g.STATIC_DRAW);
const l=g.getAttribLocation(p,'a');g.enableVertexAttribArray(l);g.vertexAttribPointer(l,2,g.FLOAT,false,0,0);
const tl=g.getUniformLocation(p,'t');window.frames=0;const px=new Uint8Array(4);
function f(ts){for(let k=0;k<PASSES;k++){g.uniform1f(tl,ts/1000+k);g.drawArrays(g.TRIANGLES,0,3);}
g.readPixels(0,0,1,1,g.RGBA,g.UNSIGNED_BYTE,px);window.frames++;requestAnimationFrame(f);}
requestAnimationFrame(f);
</script></body></html>"""

FLAGS = ["--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--iter", type=int, default=64)
    ap.add_argument("--passes", type=int, default=4)
    a = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright  # noqa: PLC0415
    with sync_playwright() as p:
        b = p.chromium.launch(args=FLAGS)
        pg = b.new_page(viewport={"width": 1920, "height": 1080})
        pg.set_content(PAGE.replace("ITER", str(a.iter)).replace("PASSES", str(a.passes)))
        renderer = pg.evaluate("window.renderer")
        print(json.dumps({"loaded_wall_ns": time.time_ns(), "renderer": renderer}), flush=True)
        t0 = time.monotonic()
        f0 = pg.evaluate("window.frames")
        time.sleep(a.seconds)
        f1 = pg.evaluate("window.frames")
        dt = time.monotonic() - t0
        b.close()
    print(json.dumps({"renderer": renderer, "software_fallback": "SwiftShader" in str(renderer),
                      "fps": round((f1 - f0) / dt, 2), "seconds": round(dt, 2), "flags": FLAGS,
                      "iter": a.iter, "passes": a.passes}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
