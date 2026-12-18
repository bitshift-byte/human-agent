"""Verify diagrams locally in an ephemeral, network-denied Chrome page."""

import json
import re
import secrets
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

_BUNDLE = "581ed7d74bd9048d0e3a91363927d72ef22942d7722546b27f7cc29e35390eb8"


def render_diagrams(blocks: list[str]) -> bool | None:
    if not blocks:
        return True
    if len(blocks) > 12 or any(
        len(b) > 40000 or re.search(r"(?im)^\s*(?:---|%%\{|click\s)", b) for b in blocks
    ):
        return False
    binary = next(
        (
            x
            for x in (
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/usr/bin/chromium",
                "/usr/bin/google-chrome",
            )
            if Path(x).is_file()
        ),
        None,
    )
    if not binary:
        return None
    try:
        asset = (
            Path(__file__).resolve().parents[3]
            / "web/node_modules/mermaid/dist/mermaid.min.js"
        )
        library = asset.read_bytes()
        if sha256(library).hexdigest() != _BUNDLE:
            return None
        token = secrets.token_hex(20)
        code = library.decode().replace("</script", "<\\/script")
        source = json.dumps(blocks, ensure_ascii=True).replace("<", "\\u003c")
        page = f"""<!doctype html><meta charset=utf-8>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-{token}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<body><script nonce="{token}">{code}</script><script nonce="{token}">
(async()=>{{try{{
mermaid.initialize({{startOnLoad:false,securityLevel:"strict",htmlLabels:false,maxEdges:400,suppressErrorRendering:true}});
let i=0;
for(const block of {source}){{
 const result=await mermaid.render('d'+(++i),block);
 const t=document.createElement('template');t.innerHTML=result.svg;
 const svg=t.content.querySelector("svg");
 if(!svg || !svg.querySelector("g,path")) throw Error();
}}
document.body.textContent='rendered';
}}catch{{document.body.textContent='invalid'}}}})();
</script>"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "verify.html"
            path.write_text(page, encoding="utf8")
            proc = subprocess.run(
                [
                    binary,
                    "--headless",
                    "--disable-background-networking",
                    "--disable-sync",
                    "--no-first-run",
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--virtual-time-budget=6000",
                    "--user-data-dir=" + str(path.parent / "profile"),
                    "--dump-dom",
                    path.as_uri(),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            if not proc.returncode:
                if b"<body>rendered</body>" in proc.stdout:
                    return True
                if b"<body>invalid</body>" in proc.stdout:
                    return False
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None
    return None
