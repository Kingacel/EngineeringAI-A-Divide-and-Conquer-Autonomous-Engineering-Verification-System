"""Build the GitHub Pages site in _site/. The building app runs the same Python in the browser (Pyodide)."""
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "_site"
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/"

SHIM = '''<script src="%spyodide.js"></script>
<script>
const realFetch=window.fetch.bind(window);
const ready=(async()=>{const py=await loadPyodide();
py.unpackArchive(await (await realFetch('app.zip')).arrayBuffer(),'zip');
py.runPython('import json\\nfrom engineering_agent.intake import intake, sample, latest\\nfrom engineering_agent.logs import recent');return py})();
window.fetch=async(url,o)=>{if(!String(url).startsWith('/api/'))return realFetch(url,o);
const py=await ready;let code='list(recent)';
if(url==='/api/sample')code='sample()';
if(url==='/api/intake'){py.globals.set('name',decodeURIComponent(o.headers['X-Filename']));
py.globals.set('data',py.toPy(new Uint8Array(await o.body.arrayBuffer())));code='intake(name, bytes(data))'}
return new Response(py.runPython('json.dumps('+code+', default=str)'))};
async function openViewer(e){e.preventDefault();const py=await ready;
const html=py.runPython("latest.get('viewer', b'').decode()");
if(!html)return alert('Load a model with stated units first.');
location.href=URL.createObjectURL(new Blob([html],{type:'text/html'}))}
</script>
'''.replace('%spyodide.js', PYODIDE + 'pyodide.js', 1)


def build():
    shutil.rmtree(OUT, ignore_errors=True)
    shutil.copytree(ROOT / "site", OUT)
    shutil.copy(ROOT / "docs" / "sample_viewer.html", OUT)
    shutil.copy(ROOT / "buildings.png", OUT)
    with zipfile.ZipFile(OUT / "app.zip", "w") as z:
        for f in (ROOT / "engineering_agent").rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                z.write(f, f.relative_to(ROOT))
    page = (ROOT / "engineering_agent" / "intake.html").read_text(encoding="utf-8")
    for old, new in [('<a href="/viewer">', '<a href="#" onclick="openViewer(event)">'),
                     ('href="/site/index.html"', 'href="index.html"'),
                     ('href="/docs/sample_viewer.html"', 'href="sample_viewer.html"'),
                     ('href="/buildings.png"', 'href="buildings.png"'),
                     ("<script>\n", SHIM + "<script>\n")]:
        assert old in page, old
        page = page.replace(old, new, 1)
    (OUT / "building.html").write_text(page, encoding="utf-8")
    home = OUT / "index.html"
    links = '<p><a href="building.html">Building model app</a> · <a href="sample_viewer.html">Sample viewer</a> · <a href="buildings.png">Reference image</a></p>'
    text = home.read_text(encoding="utf-8")
    assert "<h1>" in text
    home.write_text(text.replace("<h1>", links + "\n<h1>", 1), encoding="utf-8")


if __name__ == "__main__":
    build()
