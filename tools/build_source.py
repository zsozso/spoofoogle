"""Export reviewable source using an allowlist; never export a live installation."""
import argparse,gzip,hashlib,json,re,tarfile,os,zipfile
from pathlib import Path

DOCS={'VERSION','update.sh','README.md','README.pl.md','LICENSE','THIRD_PARTY_NOTICES.md','install.sh','GENERIC_INSTALLATION.md','UI_BACKEND_CONTRACT.md','SECURITY.md','RELEASE_CHECKLIST.md','AUDIT_REPORT.md','.gitignore','.gitattributes','package.json','package-lock.json'}
ASSETS={'control_config.grpc','mic_flac_header.bin','speech_template.grpc','speech_template_manifest.json'}
DOC_IMAGES={'how-it-works-en.svg','how-it-works-pl.svg','spoofoogle-logo.png','ui-overview-en.png','ui-overview-pl.png','ui-speakers-en.png','ui-speakers-pl.png','ui-speech-en.png','ui-speech-pl.png','ui-collage-en.png','ui-collage-pl.png'}
LINUX_FILES={'prepare_user.sh','requirements.txt','check_gosia.py','configure_install.py','install_generic.py','install_device_manager.sh','install_panel.sh','install_services.sh','install_codex.py'}

def selected_files(root):
    root=Path(root).resolve()
    candidates=[]
    for folder,directories,files in os.walk(root,followlinks=False):
        relative=Path(folder).relative_to(root)
        if relative==Path('.'):
            directories[:]=[d for d in directories if d in ('app','tests','tools','linux','config_examples','.github','docs')]
        elif relative==Path('app'):
            directories[:]=[d for d in directories if d in ('panel','voice_agent','public_tls','assets','locales')]
        else:
            directories[:]=[d for d in directories if d not in ('runtime','logs','models','.venv','.git','private','.codex','__pycache__','certs','test_request_shapes')]
        candidates.extend(Path(folder)/name for name in files)
    for path in sorted(candidates):
        relative=path.relative_to(root);parts=relative.parts
        if any(part in ('runtime','logs','models','.venv','.git','private','.codex','__pycache__','certs') for part in parts):continue
        allowed=(len(parts)==1 and path.name in DOCS
            or len(parts)==2 and parts[0] in ('tests','tools') and path.suffix in ('.py','.cjs')
            or len(parts)==2 and parts[0]=='linux' and path.name in LINUX_FILES
            or len(parts)==2 and parts[0]=='config_examples' and path.name.endswith('.example.json')
            or len(parts)==2 and parts[0]=='app' and (path.suffix=='.py' or path.name=='piper_catalog.json')
            or parts[0]=='docs' and path.suffix=='.md'
            or len(parts)==3 and parts[:2]==('docs','assets') and path.name in DOC_IMAGES
            or len(parts)==3 and parts[:2]==('app','locales') and path.suffix=='.json'
            or len(parts)==3 and parts[:2]==('app','panel') and path.suffix in ('.js','.css','.html','.svg','.png','.ico')
            or len(parts)==3 and parts[:2]==('app','voice_agent') and path.name in (('AGENTS.md',)+tuple(name for code in ('pl','en','de','fr','es','it','nl','hu') for name in ('AGENTS.'+code+'.md','instructions.'+code+'.json')))
            or len(parts)==3 and parts[:2]==('app','public_tls') and path.suffix in ('.pem','.crt','.md')
            or len(parts)==3 and parts[:2]==('app','assets') and path.name in ASSETS
            or len(parts)==4 and parts[:2]==('app','assets') and parts[2] in ('music_intents','local_commands','speech_compat','ha_intents','speech_messages') and path.suffix=='.json'
            or len(parts)==2 and parts[0]=='.github' and path.name=='FUNDING.yml'
            or len(parts)==3 and parts[:2]==('.github','workflows') and path.suffix=='.yml')
        if not allowed or not path.is_file():continue
        if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent!=root):
            raise ValueError('Symlink in exported source: '+str(relative))
        data=path.read_bytes()
        if re.search(rb'(?m)^-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\r?$',data):
            raise ValueError('Private key in source: '+str(relative))
        if re.search(rb'(?i)sk-(?:proj-)?[a-z0-9_-]{40,}',data):
            raise ValueError('Potential API credential in source: '+str(relative))
        # Match .gitattributes so the manifest remains valid after a Linux checkout.
        if path.suffix in ('.py','.sh','.js','.cjs','.json','.md','.yml','.css','.html','.txt','.svg') or path.name in ('LICENSE','VERSION','.gitignore','.gitattributes'):
            data=data.replace(b'\r\n',b'\n')
        yield relative,data

def build(root,destination):
    destination=Path(destination)
    if destination.exists():raise ValueError('Choose a new output directory; refusing to overwrite')
    files=list(selected_files(root))
    if not any(str(name).replace('\\','/')=='app/device_manager.py' for name,_ in files):raise ValueError('Not a Mini source tree')
    destination.mkdir(parents=True)
    manifest=[]
    for name,data in files:
        target=destination/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
        manifest.append({'path':name.as_posix(),'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    (destination/'SOURCE_MANIFEST.json').write_bytes((json.dumps(manifest,indent=2)+'\n').encode('utf-8'))
    archive=destination.parent/(destination.name+'.tar.gz')
    def public_metadata(info):
        info.uid=info.gid=0;info.uname=info.gname='';info.mtime=0
        info.mode=0o755 if info.isdir() or info.name.endswith('.sh') else 0o644
        info.pax_headers={}
        return info
    with archive.open('xb') as raw:
        with gzip.GzipFile(filename='',fileobj=raw,mode='wb',mtime=0) as compressed:
            with tarfile.open(fileobj=compressed,mode='w',format=tarfile.PAX_FORMAT) as package:
                package.add(destination,arcname=destination.name,filter=public_metadata)
    zip_path=destination.parent/(destination.name+'.zip')
    with zipfile.ZipFile(zip_path,'x',compression=zipfile.ZIP_DEFLATED) as package:
        for path in sorted(destination.rglob('*')):
            if not path.is_file():continue
            info=zipfile.ZipInfo(destination.name+'/'+path.relative_to(destination).as_posix(),date_time=(2020,1,1,0,0,0))
            info.create_system=3;info.external_attr=((0o100755 if path.suffix=='.sh' else 0o100644)<<16)
            info.compress_type=zipfile.ZIP_DEFLATED
            package.writestr(info,path.read_bytes())
    return {'directory':str(destination),'archive':str(archive),'zip':str(zip_path),'files':len(manifest)}

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();print(json.dumps(build(args.source,args.output)))
