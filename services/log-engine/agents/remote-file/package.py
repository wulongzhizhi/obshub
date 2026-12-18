import hashlib,zipfile,json
from pathlib import Path
root=Path(__file__).resolve().parent
p=root/'build/yxl-remote-agent-v002.pyz'
p.parent.mkdir(parents=True,exist_ok=True)
with p.open('wb') as f:
 f.write(b'#!/usr/bin/env python3\n')
 with zipfile.ZipFile(f,'w') as archive:
  for n in ['__main__.py','collector.py','remote_agent.py','handoff_fds.py']:
   e=zipfile.ZipInfo(n,(2026,1,1,0,0,0));e.compress_type=zipfile.ZIP_DEFLATED;e.external_attr=0o100644<<16
   archive.writestr(e,(root/'src'/n).read_bytes())
p.chmod(0o755)
h=hashlib.sha256(p.read_bytes()).hexdigest()
(root/'build/SHA256SUMS').write_text(h+'  '+p.name+'\n')
print(h)
