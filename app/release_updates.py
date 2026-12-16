"""Release updater. Standard library only; source files and user data never share ownership."""
import argparse,contextlib,hashlib,json,os,re,shutil,stat,subprocess,sys,tarfile,threading,time,urllib.request,uuid
from pathlib import Path,PurePosixPath

REPOSITORY='bskrobek/spoofoogle'
PROTOCOL=1
DATA_SCHEMA=1
UNITS=('mini-network.service','mini-voice.service','mini-device-manager.service','mini-panel.service')
BUSY={'queued','downloading','dependencies','backing_up','installing','restarting','rolling_back'}
ROOT_FILES={'VERSION','README.md','README.pl.md','LICENSE','THIRD_PARTY_NOTICES.md','install.sh','update.sh','GENERIC_INSTALLATION.md','UI_BACKEND_CONTRACT.md','SECURITY.md','RELEASE_CHECKLIST.md','AUDIT_REPORT.md','.gitignore','.gitattributes','package.json','package-lock.json'}
_local_lock=threading.Lock()
COMMAND_LOG=None

class UpdateError(ValueError):
    def __init__(self,code):self.code=code;super().__init__(code)

def version_key(value):
    match=re.fullmatch(r'v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([a-zA-Z0-9.-]+))?',value or '')
    if not match:raise UpdateError('invalid_version')
    major,minor,patch,pre=match.groups()
    if pre is not None and any(not part or part.isdigit() and len(part)>1 and part.startswith('0') for part in pre.split('.')):raise UpdateError('invalid_version')
    return (int(major),int(minor),int(patch),1 if pre is None else 0,tuple((0,int(x)) if x.isdigit() else (1,x) for x in (pre or '').split('.')))

def version(project):
    try:
        value=(Path(project)/'VERSION').read_text(encoding='utf-8-sig').strip();version_key(value);return value
    except (OSError,ValueError):return '0.8.0-alpha.1'

def read(path,default=None):
    try:return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError,ValueError):return {} if default is None else default

def atomic(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary=path.with_name(path.name+'.tmp-'+uuid.uuid4().hex)
    try:
        fd=os.open(str(temporary),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as output:
            json.dump(data,output,ensure_ascii=True,indent=2);output.write('\n');output.flush();os.fsync(output.fileno())
        os.replace(temporary,path)
        sync_directory(path.parent)
    finally:
        if temporary.exists():temporary.unlink()

def sync_directory(path):
    if os.name=='posix':
        descriptor=os.open(str(path),os.O_RDONLY)
        try:os.fsync(descriptor)
        finally:os.close(descriptor)

def folder(project):return Path(project)/'runtime/updates'

def source_path(name):
    """Files eligible for code replacement. Mutable app JSON/keys/runtime are excluded."""
    p=PurePosixPath(name)
    if not name or '\\' in name or p.is_absolute() or any(x in ('.','..','') for x in name.split('/')):return False
    parts=p.parts
    if len(parts)==1:return name in ROOT_FILES or name=='SOURCE_MANIFEST.json'
    if any(x in ('runtime','models','logs','.venv','.git','.codex','certs','private','__pycache__') for x in parts):return False
    if parts[0] in ('tools','tests'):return len(parts)==2 and p.suffix in ('.py','.cjs')
    if parts[0]=='linux':return len(parts)==2 and p.suffix in ('.py','.sh','.txt')
    if parts[0]=='docs':return p.suffix in ('.md','.svg','.png')
    if parts[0]=='.github':return p.suffix=='.yml'
    if parts[0]=='config_examples':return len(parts)==2 and name.endswith('.example.json')
    if parts[0]!='app':return False
    if len(parts)==2:return p.suffix=='.py' or p.name=='piper_catalog.json'
    if parts[1]=='panel':return len(parts)==3 and p.suffix in ('.js','.css','.html','.svg','.png','.ico')
    if parts[1]=='locales':return len(parts)==3 and p.suffix=='.json'
    if parts[1]=='voice_agent':return len(parts)==3 and p.name in (('AGENTS.md',)+tuple(name for code in ('pl','en','de','fr','es','it','nl','hu') for name in ('AGENTS.'+code+'.md','instructions.'+code+'.json')))
    if parts[1]=='public_tls':return len(parts)==3 and p.suffix in ('.pem','.crt','.md') and 'key' not in p.name.lower()
    if parts[1]=='assets':
        return len(parts)==3 and p.name in ('control_config.grpc','mic_flac_header.bin','speech_template.grpc','speech_template_manifest.json') or len(parts)==4 and parts[2] in ('music_intents','local_commands','speech_compat','ha_intents','speech_messages') and p.suffix=='.json'
    return False

def safe_path(root,name):
    if not source_path(name):raise UpdateError('unsafe_source_path')
    root=Path(root).resolve();target=root/name
    if any(p.is_symlink() for p in (target,*target.parents) if p!=root and root in p.parents):raise UpdateError('source_symlink')
    if not target.resolve().is_relative_to(root):raise UpdateError('unsafe_source_path')
    return target

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def manifest(tree):
    value=read(Path(tree)/'SOURCE_MANIFEST.json',[])
    if not isinstance(value,list) or not value or len(value)>2000:raise UpdateError('invalid_manifest')
    result={}
    for row in value:
        if not isinstance(row,dict):raise UpdateError('invalid_manifest')
        name=row.get('path','')
        if not source_path(name) or name=='SOURCE_MANIFEST.json' or name in result:raise UpdateError('invalid_manifest')
        if not isinstance(row.get('bytes'),int) or not 0<=row['bytes']<=40*1024*1024 or not re.fullmatch('[a-f0-9]{64}',row.get('sha256','')):raise UpdateError('invalid_manifest')
        result[name]=row
    for required in ('VERSION','app/panel_server.py','app/device_manager.py','app/release_updates.py','linux/requirements.txt'):
        if required not in result:raise UpdateError('invalid_manifest')
    return result

def validate_tree(tree):
    rows=manifest(tree)
    for name,row in rows.items():
        path=safe_path(tree,name)
        if not path.is_file() or path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:raise UpdateError('source_integrity')
    actual={p.relative_to(tree).as_posix() for p in Path(tree).rglob('*') if p.is_file()}
    if actual!=set(rows)|{'SOURCE_MANIFEST.json'}:raise UpdateError('unmanaged_release_file')
    return rows

def record_install(project):
    """Run by installer, not by an update: establish the owned-source baseline."""
    project=Path(project).resolve()
    # The release manifest, not a directory scan, defines ownership. User extensions
    # such as app/custom.py remain user data even though their suffix is source-like.
    declared=manifest(project)
    rows={}
    for name,row in declared.items():
        path=safe_path(project,name)
        if not path.is_file() or path.stat().st_size!=row['bytes'] or digest(path)!=row['sha256']:raise UpdateError('local_source_changes')
        rows[name]=row['sha256']
    rows['SOURCE_MANIFEST.json']=digest(project/'SOURCE_MANIFEST.json')
    atomic(folder(project)/'installed.json',{'protocol':PROTOCOL,'version':version(project),'files':rows,'data_schema':DATA_SCHEMA})

def verify_install(project):
    installed=read(folder(project)/'installed.json')
    rows=installed.get('files')
    if not isinstance(rows,dict) or not rows or installed.get('data_schema')!=DATA_SCHEMA or installed.get('protocol')!=PROTOCOL:raise UpdateError('setup_required')
    for name,checksum in rows.items():
        path=safe_path(project,name)
        if not path.is_file() or digest(path)!=checksum:raise UpdateError('local_source_changes')
    return installed

def allowed_url(url):
    from urllib.parse import urlsplit
    p=urlsplit(url)
    return p.scheme=='https' and p.username is None and p.port in (None,443) and p.hostname in ('api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com')

class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,request,fp,code,msg,headers,url):
        if not allowed_url(url):raise UpdateError('download_source')
        return super().redirect_request(request,fp,code,msg,headers,url)

def download(url,target=None,limit=2*1024*1024):
    if not allowed_url(url):raise UpdateError('download_source')
    request=urllib.request.Request(url,headers={'User-Agent':'Spoofoogle-updater/1','Accept':'application/vnd.github+json' if 'api.github.com' in url else 'application/octet-stream'})
    try:
        with urllib.request.build_opener(SafeRedirect()).open(request,timeout=30) as response:
            if int(response.headers.get('Content-Length','0'))>limit:raise UpdateError('download_size')
            if target:
                total=0
                with Path(target).open('xb') as output:
                    while True:
                        block=response.read(65536)
                        if not block:break
                        total+=len(block)
                        if total>limit:raise UpdateError('download_size')
                        output.write(block)
                return None
            raw=response.read(limit+1)
            if len(raw)>limit:raise UpdateError('download_size')
            return raw
    except UpdateError:raise
    except Exception:raise UpdateError('network_error') from None

def check(project,prereleases=False):
    project=Path(project)
    try:
        releases=json.loads(download('https://api.github.com/repos/'+REPOSITORY+'/releases?per_page=30'))
        if not isinstance(releases,list):raise UpdateError('release_metadata')
        eligible=[]
        for item in releases:
            if item.get('draft') or item.get('prerelease') and not prereleases:continue
            try:key=version_key(item.get('tag_name'))
            except UpdateError:continue
            if key[3]==0 and not prereleases:continue
            eligible.append((key,item))
        latest=max(eligible,key=lambda x:x[0])[1] if eligible else None
        result={'checked_at':time.time(),'prereleases':prereleases,'available':False}
        if latest:
            tag=latest['tag_name'];assets={a['name']:a for a in latest.get('assets',[]) if isinstance(a,dict) and 'name' in a}
            names=('release.json','SHA256SUMS','spoofoogle-'+tag.removeprefix('v')+'.tar.gz')
            urls={}
            for name in names:
                item=assets.get(name,{})
                url=item.get('browser_download_url','')
                if not url.startswith('https://github.com/'+REPOSITORY+'/releases/download/'+tag+'/') or not allowed_url(url):raise UpdateError('release_assets_missing')
                urls[name]=url
            result.update(version=tag.removeprefix('v'),tag=tag,notes=str(latest.get('body') or '')[:12000],url='https://github.com/'+REPOSITORY+'/releases/tag/'+tag,assets=urls,available=version_key(tag)>version_key(version(project)))
        atomic(folder(project)/'check.json',result)
        return public_state(project)
    except UpdateError as error:
        atomic(folder(project)/'check.json',{'checked_at':time.time(),'error':error.code,'available':False,'prereleases':prereleases})
        return public_state(project)
    except Exception:
        atomic(folder(project)/'check.json',{'checked_at':time.time(),'error':'release_metadata','available':False})
        return public_state(project)

def public_state(project):
    base=folder(project);cached=read(base/'check.json');job=read(base/'status.json')
    release={k:cached[k] for k in ('checked_at','available','version','notes','url','error','prereleases') if k in cached}
    status={k:job[k] for k in ('state','error','version','started_at','finished_at','backup','rolled_back') if k in job}
    ready=(base/'runner.py').is_file() and (base/'installed.json').is_file() and (base/'service-installed').is_file()
    return {'current_version':version(project),'configured':ready,'release':release,'job':status,'busy':job.get('state') in BUSY}

def command(*args,timeout=60):
    if COMMAND_LOG:
        with Path(COMMAND_LOG).open('ab') as output:
            Path(COMMAND_LOG).chmod(0o600)
            return subprocess.run(list(args),check=True,stdout=output,stderr=subprocess.STDOUT,timeout=timeout)
    return subprocess.run(list(args),check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)


_operation_mutex=threading.RLock()

@contextlib.contextmanager
def operation_lock(project):
    path=Path(project)/'runtime/configuration_operation.lock';path.parent.mkdir(parents=True,exist_ok=True)
    with _operation_mutex,path.open('a') as lock:
        if os.name=='posix':
            import fcntl;fcntl.flock(lock,fcntl.LOCK_EX)
        try:yield
        finally:
            if os.name=='posix':fcntl.flock(lock,fcntl.LOCK_UN)

def request_update(project,expected_version):
    with operation_lock(project):return _request_update(project,expected_version)

def _request_update(project,expected_version):
    project=Path(project).resolve()
    if not _local_lock.acquire(False):raise UpdateError('update_busy')
    request_lock=None
    try:
        if os.name=='posix':
            import fcntl
            request_lock=(folder(project)/'request.lock').open('a')
            try:fcntl.flock(request_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise UpdateError('update_busy')
        state=public_state(project);cached=read(folder(project)/'check.json')
        if state['busy']:raise UpdateError('update_busy')
        if read(project/'runtime/local_room_ha.json').get('phase') in ('queued','applying','resuming'):raise UpdateError('configuration_busy')
        if not state['configured']:raise UpdateError('setup_required')
        if read(folder(project)/'transaction.json').get('phase') not in (None,'complete','rolled_back','recovered'):raise UpdateError('rollback_failed')
        if not cached.get('available') or cached.get('version')!=expected_version or time.time()-cached.get('checked_at',0)>86400:raise UpdateError('check_required')
        verify_install(project)
        request={'version':cached['version'],'tag':cached['tag'],'assets':cached['assets'],'requested_at':time.time(),'id':uuid.uuid4().hex}
        atomic(folder(project)/'request.json',request)
        atomic(folder(project)/'status.json',{'state':'queued','version':request['version'],'started_at':time.time()})
        try:command('/usr/bin/systemctl','start','--no-block','mini-update.service')
        except Exception:
            atomic(folder(project)/'status.json',{'state':'failed','error':'service_start_failed','version':request['version']});raise UpdateError('service_start_failed') from None
        return public_state(project)
    finally:
        if request_lock:request_lock.close()
        _local_lock.release()

def extract(archive,destination):
    destination=Path(destination);destination.mkdir()
    with tarfile.open(archive,'r:gz') as package:
        members=package.getmembers()
        if len(members)>2600 or sum(m.size for m in members)>160*1024*1024:raise UpdateError('archive_size')
        prefix=None;seen=set()
        for member in members:
            p=PurePosixPath(member.name)
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()) or p.is_absolute() or '\\' in member.name or '..' in p.parts:raise UpdateError('unsafe_archive')
            if not p.parts:raise UpdateError('unsafe_archive')
            if prefix is None:prefix=p.parts[0]
            if p.parts[0]!=prefix:raise UpdateError('unsafe_archive')
            if len(p.parts)==1:
                if not member.isdir():raise UpdateError('unsafe_archive')
                continue
            name='/'.join(p.parts[1:])
            if member.isdir():continue
            if name in seen or not source_path(name):raise UpdateError('unsafe_archive')
            seen.add(name);path=destination/name;path.parent.mkdir(parents=True,exist_ok=True)
            with package.extractfile(member) as source,path.open('xb') as output:shutil.copyfileobj(source,output)
            path.chmod(0o755 if name.endswith('.sh') else 0o644)
    return validate_tree(destination)

def fetch_release(project,request,work):
    tag=request['tag'];target_version=request['version']
    if tag.removeprefix('v')!=target_version:raise UpdateError('release_metadata')
    version_key(target_version)
    assets=request['assets'];archive_name='spoofoogle-'+target_version+'.tar.gz'
    for name in ('release.json','SHA256SUMS',archive_name):
        if not assets.get(name,'').startswith('https://github.com/'+REPOSITORY+'/releases/download/'+tag+'/'):raise UpdateError('download_source')
    checks=download(assets['SHA256SUMS']).decode('ascii')
    hashes={}
    for line in checks.splitlines():
        bits=line.split()
        if len(bits)!=2 or not re.fullmatch('[0-9a-f]{64}',bits[0]):raise UpdateError('release_checksum')
        hashes[bits[1].lstrip('*')]=bits[0]
    metadata_raw=download(assets['release.json'])
    if hashlib.sha256(metadata_raw).hexdigest()!=hashes.get('release.json'):raise UpdateError('release_checksum')
    metadata=json.loads(metadata_raw)
    if metadata.get('version')!=target_version or metadata.get('updater_protocol')!=PROTOCOL or metadata.get('data_schema')!=DATA_SCHEMA or metadata.get('migrations')!=[] or metadata.get('service_schema')!=1:raise UpdateError('incompatible_release')
    minimum=metadata.get('python_min',[3,12])
    if not isinstance(minimum,list) or len(minimum)!=2 or any(type(n) is not int for n in minimum) or tuple(sys.version_info[:2])<tuple(minimum):raise UpdateError('python_version')
    archive=work/archive_name;download(assets[archive_name],archive,80*1024*1024)
    if digest(archive)!=hashes.get(archive_name):raise UpdateError('release_checksum')
    rows=extract(archive,work/'source')
    if version(work/'source')!=target_version:raise UpdateError('release_metadata')
    return rows

def copy_file(source,target):
    target=Path(target);target.parent.mkdir(parents=True,exist_ok=True)
    temporary=target.with_name(target.name+'.update-'+uuid.uuid4().hex)
    try:
        shutil.copy2(source,temporary)
        with temporary.open('rb') as durable:os.fsync(durable.fileno())
        os.replace(temporary,target);sync_directory(target.parent)
    finally:
        if temporary.exists():temporary.unlink()

def mutable_files(project,owned):
    """Back up every unowned file in app/runtime, including OAuth, profiles and TLS keys.
    Symlinks are recorded as links, never followed into models, home or other devices."""
    for directory in ('app','runtime'):
        for current,dirs,files in os.walk(Path(project)/directory,followlinks=False):
            here=Path(current)
            dirs[:]=[d for d in dirs if not (here/ d == folder(project)) and d!='__pycache__']
            for name in files+list(dirs):
                path=here/name;relative=path.relative_to(project).as_posix()
                if path.is_symlink():
                    if name in dirs:dirs.remove(name)
                    yield relative,path
                elif path.is_file() and relative not in owned:yield relative,path

def space_required(project,rows):
    data=sum(p.lstat().st_size for _,p in mutable_files(project,rows))
    owned=sum(safe_path(project,n).stat().st_size for n in rows if safe_path(project,n).is_file())
    return data+owned+512*1024*1024

def snapshot(project,backup,installed):
    backup.mkdir(parents=True,mode=0o700)
    for name in installed['files']:copy_file(safe_path(project,name),backup/'code'/name)
    links=[]
    for name,path in mutable_files(project,installed['files']):
        target=backup/'data'/name;target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        if path.is_symlink():links.append({'path':name,'target':os.readlink(path)})
        else:shutil.copy2(path,target);target.chmod(stat.S_IMODE(path.stat().st_mode)&0o700)
    atomic(backup/'links.json',links);atomic(backup/'installed.json',installed)
    for current,dirs,files in os.walk(backup,topdown=False):
        for name in files:
            with (Path(current)/name).open('rb') as durable:os.fsync(durable.fileno())
        sync_directory(current)
    atomic(backup/'complete',{'complete':True})



def data_path(project,name):
    """Resolve a mutable snapshot path without traversing an external parent."""
    p=PurePosixPath(name)
    if not name or p.is_absolute() or '\\' in name or any(part in ('','.','..') for part in name.split('/')) or p.parts[0] not in ('app','runtime'):
        raise UpdateError('rollback_data_conflict')
    project=Path(project).resolve();target=project/name
    if not target.parent.resolve().is_relative_to(project):raise UpdateError('rollback_data_conflict')
    return target

def retain_rollback_data(backup,name,path):
    """Retain a replaced file/link/directory without reading symlink targets."""
    backup=Path(backup);storage=backup/'rollback-new-data'
    if storage.is_symlink():raise UpdateError('rollback_data_conflict')
    storage.mkdir(parents=True,exist_ok=True,mode=0o700)
    bucket=storage/uuid.uuid4().hex;bucket.mkdir(mode=0o700)
    target=bucket/PurePosixPath(name).name
    records=read(backup/'quarantine.json',[])
    records.append({'path':name,'retained_as':target.relative_to(backup).as_posix()})
    atomic(backup/'quarantine.json',records)
    os.replace(path,target);sync_directory(path.parent);sync_directory(target.parent)

def quarantine_new_data(project,backup,owned):
    """Remove new-version data from the live tree, retaining its bytes privately."""
    project=Path(project).resolve();backup=Path(backup)
    original={path.relative_to(backup/'data').as_posix() for path in (backup/'data').rglob('*') if path.is_file()}
    original.update(row['path'] for row in read(backup/'links.json',[]))
    for name,path in list(mutable_files(project,owned)):
        if name in original:continue
        retain_rollback_data(backup,name,data_path(project,name))

def restore_data(project,backup,owned=None):
    project=Path(project).resolve();backup=Path(backup)
    known=set(read(backup/'installed.json').get('files',{}))|set(owned or ())
    quarantine_new_data(project,backup,known)
    for path in (backup/'data').rglob('*'):
        if not path.is_file():continue
        name=path.relative_to(backup/'data').as_posix();target=data_path(project,name)
        if target.is_symlink() or target.exists() and not target.is_file():
            retain_rollback_data(backup,name,target)
        copy_file(path,target)
    for entry in read(backup/'links.json',[]):
        target=data_path(project,entry['path'])
        if target.is_symlink() and os.readlink(target)==entry['target']:continue
        if target.exists() or target.is_symlink():retain_rollback_data(backup,entry['path'],target)
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_name(target.name+'.rollback-link-'+uuid.uuid4().hex)
        try:
            temporary.symlink_to(entry['target']);os.replace(temporary,target);sync_directory(target.parent)
        finally:temporary.unlink(missing_ok=True)


def switch_environment(project,new,backup):
    live=project/'.venv'
    if live.is_symlink():
        atomic(backup/'environment.json',{'kind':'symlink','target':os.readlink(live)})
        temporary=project/('.venv-link-'+uuid.uuid4().hex);temporary.symlink_to(new,target_is_directory=True);os.replace(temporary,live)
    else:
        atomic(backup/'environment.json',{'kind':'directory','target':str(backup/'previous-venv')})
        live.rename(backup/'previous-venv');sync_directory(project);sync_directory(backup)
        live.symlink_to(new,target_is_directory=True)
    sync_directory(project)

def restore_environment(project,backup):
    record=read(backup/'environment.json')
    if not record:return
    live=project/'.venv'
    if record['kind']=='directory':
        previous=backup/'previous-venv'
        if previous.exists():
            if live.is_symlink():live.unlink()
            if live.exists():raise UpdateError('rollback_environment_conflict')
            previous.rename(live);sync_directory(backup)
    else:
        temporary=project/('.venv-rollback-'+uuid.uuid4().hex);temporary.symlink_to(record['target'],target_is_directory=True);os.replace(temporary,live)
    sync_directory(project)

def systemctl(*args):return command('/usr/bin/systemctl',*args,timeout=150)

def active_units():
    return [unit for unit in UNITS if subprocess.run(['/usr/bin/systemctl','is-active','--quiet',unit],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0]

def start_and_check(project,units,expected_version):
    for unit in reversed(units):systemctl('start',unit)
    deadline=time.monotonic()+60;consecutive=0
    while time.monotonic()<deadline:
        healthy=all(subprocess.run(['/usr/bin/systemctl','is-active','--quiet',unit],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0 for unit in units)
        if healthy:
            if 'mini-panel.service' not in units:return
            try:
                # Loopback health checks no credentials/configuration are returned.
                with urllib.request.urlopen('http://127.0.0.1:8088/api/health',timeout=3) as response:health=json.load(response)
                if health.get('version')==expected_version and health.get('ready') is True:
                    consecutive+=1
                    if consecutive>=3:return
                else:consecutive=0
            except Exception:consecutive=0
        else:consecutive=0
        time.sleep(2)
    raise UpdateError('health_check_failed')

def rollback(project,journal,restart=True):
    base=folder(project);backup=base/journal['backup']
    if not (backup/'complete').is_file():raise UpdateError('backup_incomplete')
    if restart:
        for unit in UNITS:
            if unit in journal['units']:systemctl('stop',unit)
    old=read(backup/'installed.json')
    for name in journal['new_files']:
        path=safe_path(project,name)
        if name not in old['files'] and path.exists():path.unlink()
    for name in old['files']:copy_file(backup/'code'/name,safe_path(project,name))
    restore_data(project,backup,owned=journal['new_files']);restore_environment(project,backup);atomic(base/'installed.json',old)
    if restart:start_and_check(project,journal['units'],old['version'])

def apply_release(project,work,rows,installed,new_environment,request,progress):
    for name in set(rows)|{'SOURCE_MANIFEST.json'}:
        path=safe_path(project,name)
        if path.exists() and name not in installed['files']:raise UpdateError('source_data_conflict')
    base=folder(project);units=active_units()
    backup_name='backups/'+time.strftime('%Y%m%d-%H%M%S')+'-'+request['id'][:8]
    backup=base/backup_name
    # Journal before stopping: a power loss while stopping/backup must restart old services.
    journal={'phase':'stopping','units':units,'backup':backup_name,'new_files':sorted(set(rows)|{'SOURCE_MANIFEST.json'}),'version':request['version']}
    atomic(base/'transaction.json',journal)
    try:
        for unit in units:systemctl('stop',unit)
        progress('backing_up');snapshot(project,backup,installed)
        journal['phase']='installing';atomic(base/'transaction.json',journal)
        progress('installing',backup=backup_name)
        for name in journal['new_files']:copy_file(work/'source'/name,safe_path(project,name))
        for name in set(installed['files'])-set(journal['new_files']):
            path=safe_path(project,name)
            if path.exists():path.unlink()
        switch_environment(project,new_environment,backup)
        atomic(base/'installed.json',{'protocol':PROTOCOL,'version':request['version'],'data_schema':DATA_SCHEMA,'files':{name:digest(project/name) for name in journal['new_files']}})
        progress('restarting',backup=backup_name)
        start_and_check(project,units,request['version'])
        journal['phase']='complete';atomic(base/'transaction.json',journal)
        return backup_name
    except BaseException:
        progress('rolling_back',backup=backup_name)
        if journal['phase']=='stopping':start_and_check(project,units,installed['version'])
        else:rollback(project,journal)
        journal['phase']='rolled_back';atomic(base/'transaction.json',journal)
        raise

def worker(project,recover_only=False):
    import fcntl
    global COMMAND_LOG
    if sys.platform!='linux' or os.geteuid()==0:raise UpdateError('unsupported_host')
    project=Path(project).resolve();base=folder(project);base.mkdir(parents=True,exist_ok=True,mode=0o700)
    COMMAND_LOG=base/'worker.log'
    with (base/'lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        request=read(base/'request.json')
        status=read(base/'status.json')
        journal=read(base/'transaction.json')
        if journal and journal.get('phase') not in ('complete','rolled_back','recovered'):
            try:
                if recover_only and active_units():raise UpdateError('services_running')
                if journal['phase']=='stopping':
                    if not recover_only:start_and_check(project,journal['units'],version(project))
                else:
                    if recover_only:rollback(project,journal,restart=False)
                    else:rollback(project,journal)
                journal['phase']='recovered';atomic(base/'transaction.json',journal)
                atomic(base/'status.json',{'state':'failed','error':'interrupted_update','rolled_back':True,'finished_at':time.time()})
            except Exception:
                atomic(base/'status.json',{'state':'failed','error':'rollback_failed','finished_at':time.time()})
                if recover_only:raise UpdateError('rollback_failed') from None
            return
        if status.get('state') in BUSY and (status.get('state')!='queued' or recover_only):
            if journal.get('phase')=='complete' and journal.get('version')==version(project)==request.get('version'):
                atomic(base/'status.json',{'state':'complete','version':version(project),'backup':journal.get('backup'),'finished_at':time.time()})
            else:
                atomic(base/'status.json',{'state':'failed','error':'interrupted_update','rolled_back':False,'finished_at':time.time()})
            return
        if recover_only or status.get('state')!='queued' or not request:return
        def progress(state,**extra):atomic(base/'status.json',{'state':state,'version':request['version'],'started_at':request['requested_at'],**extra})
        try:
            if sys.platform!='linux' or os.geteuid()==0:raise UpdateError('unsupported_host')
            installed=verify_install(project)
            if version_key(request['version'])<=version_key(installed['version']):raise UpdateError('check_required')
            if shutil.disk_usage(project).free<space_required(project,installed['files']):raise UpdateError('disk_space')
            work=base/('stage-'+request['id']);work.mkdir(mode=0o700)
            progress('downloading');rows=fetch_release(project,request,work)
            # Never claim an existing unowned file (configuration) even if a future manifest includes it.
            for name in set(rows)|{'SOURCE_MANIFEST.json'}:
                path=safe_path(project,name)
                if path.exists() and name not in installed['files']:raise UpdateError('source_data_conflict')
            progress('dependencies')
            environment=base/('env-'+request['id'])
            command(sys.executable,'-m','venv',str(environment),timeout=120)
            python=str(environment/'bin/python')
            command(python,'-m','pip','install','--disable-pip-version-check','-r',str(work/'source/linux/requirements.txt'),timeout=1800)
            command(python,'-m','pip','check',timeout=60)
            command(python,'-B','-c',"import sys;sys.path.insert(0,sys.argv[1]);import panel_server,device_manager,openai,mcp,pychromecast",str(work/'source/app'),timeout=60)
            # Recheck source immediately before downtime, including changes made during download.
            installed=verify_install(project)
            if shutil.disk_usage(project).free<space_required(project,installed['files']):raise UpdateError('disk_space')
            backup=apply_release(project,work,rows,installed,environment,request,progress)
            try:copy_file(project/'app/release_updates.py',base/'runner.py')
            except OSError:pass  # The compatible previous stdlib runner remains usable.
            progress('complete',backup=backup,finished_at=time.time())
            cached=read(base/'check.json');cached['available']=False;atomic(base/'check.json',cached)
        except Exception as error:
            journal=read(base/'transaction.json');rolled=journal.get('phase') in ('rolled_back','recovered')
            code=error.code if isinstance(error,UpdateError) else 'update_failed'
            if journal.get('phase')=='installing':code='rollback_failed'
            progress('failed',error=code,rolled_back=rolled,finished_at=time.time(),**({'backup':journal['backup']} if journal.get('backup') else {}))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('action',choices=('status','check','install','worker','recover','record'))
    parser.add_argument('--prereleases',action='store_true');parser.add_argument('--version')
    args=parser.parse_args();project=args.project.resolve()
    try:
        if args.action in ('worker','recover'):worker(project,recover_only=args.action=='recover');return
        if args.action=='record':record_install(project);return
        if args.action=='check':result=check(project,args.prereleases)
        elif args.action=='install':
            if not args.version:raise UpdateError('check_required')
            result=request_update(project,args.version)
        else:result=public_state(project)
        print(json.dumps(result,indent=2))
    except UpdateError as error:print(json.dumps({'error':error.code}),file=sys.stderr);raise SystemExit(1)

if __name__=='__main__':main()
