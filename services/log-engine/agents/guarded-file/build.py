import hashlib, json, os, sys, zipfile
from pathlib import Path
root=Path(__file__).resolve().parent
target=root/'build'/'yxl-guarded-file-agent.pyz'
target.parent.mkdir(parents=True,exist_ok=True)
with target.open('wb') as f:
 f.write(b'#!/usr/bin/env python3\n')
 with zipfile.ZipFile(f,'w') as z:
  for path in sorted((root/'src').glob('*.py')):
   item=zipfile.ZipInfo(path.name,(2026,1,1,0,0,0));item.compress_type=zipfile.ZIP_DEFLATED;item.external_attr=0o100644<<16
   z.writestr(item,path.read_bytes())
target.chmod(0o755)
info={'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'modules':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'src').glob('*.py')}}
(root/'build'/'build.json').write_text(json.dumps(info,indent=2)+'\n')
print(info['sha256'])
