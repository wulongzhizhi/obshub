"""Per-store snapshot copies on the local MinIO or an explicitly allowed native OSS endpoint."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat as fstat
import time

import logdata

ENDPOINT="http://127.0.0.1:18724"
PROFILE=Path(__file__).resolve().parent/"state"/"minio"/"credentials.json"
EXECUTOR_MAX_SIZE = 8 * 1024 * 1024
SCHEMA="""
CREATE TABLE IF NOT EXISTS rdobj_repos(store_id INTEGER PRIMARY KEY,repository TEXT NOT NULL,endpoint TEXT NOT NULL,
bucket TEXT NOT NULL,prefix TEXT NOT NULL,chunk_mib INTEGER NOT NULL,updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rdobj_copies(id INTEGER PRIMARY KEY,store_id INTEGER NOT NULL,snapshot_id INTEGER NOT NULL,
repository TEXT NOT NULL,bucket VARCHAR(63) NOT NULL,object_key VARCHAR(512) NOT NULL,size INTEGER NOT NULL,sha256 TEXT NOT NULL,
etag TEXT NOT NULL,version TEXT,chunk_mib INTEGER NOT NULL,created INTEGER NOT NULL, UNIQUE(bucket,object_key));
CREATE TABLE IF NOT EXISTS rdobj_destinations(copy_id INTEGER PRIMARY KEY REFERENCES rdobj_copies(id),endpoint TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rdobj_write_receipts(copy_id INTEGER PRIMARY KEY REFERENCES rdobj_copies(id), request_id TEXT NOT NULL);
"""


def checked(pattern,value,label):
    if not isinstance(value,str) or not re.fullmatch(pattern,value):
        logdata.fail(label+"无效")
    return value


def configure(db,actor,data):
    logdata.require_admin(actor)
    sid=logdata.visible_store(db,actor,data.get("store_id"))["id"]
    if set(data)-{"store_id","repository","endpoint","bucket","prefix","chunk_mib"}:
        logdata.fail("仓库配置仅接受名称、受控端点、Bucket、前缀和分块大小")
    endpoint=data.get("endpoint",ENDPOINT)
    name=checked(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}",data.get("repository"),"仓库名称")
    bucket=checked(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]",data.get("bucket"),"Bucket")
    prefix=checked(r"[A-Za-z0-9_-]{1,50}(?:/[A-Za-z0-9_-]{1,50}){0,5}",data.get("prefix"),"对象前缀")
    authorize_destination(endpoint,bucket,prefix)
    chunk=logdata.integer(data.get("chunk_mib",5),"分块 MiB",5,64)
    db.execute("INSERT INTO rdobj_repos VALUES(?,?,?,?,?,?,?) ON CONFLICT(store_id) DO UPDATE SET "
               "repository=excluded.repository,endpoint=excluded.endpoint,bucket=excluded.bucket,prefix=excluded.prefix,"
               "chunk_mib=excluded.chunk_mib,updated=excluded.updated",(sid,name,endpoint,bucket,prefix,chunk,int(time.time())))
    return {"store_id":sid,"repository":name,"endpoint":endpoint,"bucket":bucket,"prefix":prefix,"chunk_mib":chunk,"credential_mode":"deployment-profile"}


def visible_object(db,actor,oid):
    ident=logdata.integer(oid,"对象编号")
    where,args=logdata.scope_clause(actor)
    # A freshly updated read-only MCP worker can serve old MinIO rows before the console has installed new tables.
    tables=(getattr(db,"dialect",None)=="mysql" or
            db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rdobj_destinations'").fetchone())
    select=("SELECT c.*,coalesce(d.endpoint,?) AS endpoint FROM rdobj_copies c LEFT JOIN rdobj_destinations d ON d.copy_id=c.id"
            if tables else "SELECT c.*,? AS endpoint FROM rdobj_copies c")
    row=db.execute(select+" JOIN rdlog_stores s ON s.id=c.store_id WHERE c.id=? AND "+where,(ENDPOINT,ident,*args)).fetchone()
    if not row:logdata.fail("对象不存在或无权访问",404)
    return row


def scoped_list(db,actor,query,copies=False):
    where,args=logdata.scope_clause(actor)
    if query.get("store_id"):
        sid=logdata.visible_store(db,actor,query["store_id"])["id"]
        where+=" AND s.id=?";args.append(sid)
    if copies:
        sql="SELECT c.*,coalesce(d.endpoint,?) AS endpoint FROM rdobj_copies c LEFT JOIN rdobj_destinations d ON d.copy_id=c.id"
        args=[ENDPOINT,*args]
    else:
        sql="SELECT c.* FROM rdobj_repos c"
    result=[]
    for row in db.execute(sql+" JOIN rdlog_stores s ON s.id=c.store_id WHERE "+where+" ORDER BY c.store_id"
                          +(",c.id" if copies else ""),args):
        result.append({**dict(row),"provider":"minio" if row["endpoint"]==ENDPOINT else "aliyun-oss"})
    return {"items":result}


def private_json(path):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as file:
            info=os.fstat(file.fileno())
            if not fstat.S_ISREG(info.st_mode) or info.st_mode&0o077 or info.st_size>65536:
                logdata.fail("对象存储部署配置类型或权限无效",503)
            value=json.loads(file.read(65537))
            if not isinstance(value,dict):raise ValueError()
            return value
    except (OSError,ValueError,UnicodeError):
        logdata.fail("对象存储部署配置不可用",503)


def oss_profile_file():
    return Path(os.environ.get("RD_OSS_PROFILES_FILE",Path(__file__).resolve().parent/"state/oss/profiles.json"))


def oss_readiness():
    file=oss_profile_file()
    result={"allowlist":"未配置","vendor_profiles":0,"usable_destinations":0,"loopback_profiles":0}
    if not file.exists():return result
    try:
        profiles=private_json(file).get("profiles")
        if not isinstance(profiles,list) or len(profiles)>30:raise ValueError()
        result["allowlist"]="已读取"
        for profile in profiles:
            if not isinstance(profile,dict):raise ValueError()
            if profile.get("loopback_test") is True:
                result["loopback_profiles"]+=1
                continue
            result["vendor_profiles"]+=1
            buckets=profile.get("buckets")
            if not isinstance(buckets,dict):raise ValueError()
            if not buckets:raise ValueError()
            for bucket,paths in buckets.items():
                checked(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]",bucket,"Bucket")
                if not isinstance(paths,list) or not paths:raise ValueError()
                for prefix in paths:
                    checked(r"[A-Za-z0-9_-]{1,50}(?:/[A-Za-z0-9_-]{1,50}){0,5}",prefix,"对象前缀")
                    cfg=authorize_destination(profile.get("endpoint"),bucket,prefix)
                    if not cfg:raise ValueError()
                    if "executor_socket" in cfg:
                        executor_socket_path(cfg)
                        result["usable_destinations"] += 1
                        continue
                    cred=private_json(Path(cfg["credentials_file"]))
                    if (all(isinstance(cred.get(k),str) and cred[k].strip() for k in ("access_key_id","access_key_secret"))
                        and (cred.get("security_token") is None or isinstance(cred["security_token"],str))):
                        result["usable_destinations"]+=1
                    else:raise ValueError()
    except (logdata.Problem,ValueError,TypeError):
        result["allowlist"]="存在无效配置"
    return result


def authorize_destination(endpoint,bucket,prefix):
    if endpoint==ENDPOINT:
        if not re.fullmatch(r"rd-[a-z0-9][a-z0-9-]{0,57}[a-z0-9]",bucket):logdata.fail("本机 Bucket 须使用 rd- 前缀")
        return None
    if not isinstance(endpoint,str) or len(endpoint)>250:logdata.fail("端点无效")
    file=oss_profile_file()
    if not file.exists():logdata.fail("端点未获部署者授权")
    profiles=private_json(file).get("profiles")
    if not isinstance(profiles,list) or len(profiles)>30:logdata.fail("对象存储部署配置无效",503)
    matches=[p for p in profiles if isinstance(p,dict) and p.get("endpoint")==endpoint]
    if len(matches)!=1:logdata.fail("端点未获部署者唯一授权")
    spec=matches[0]
    region=checked(r"[a-z0-9-]{2,45}",spec.get("region"),"OSS 地域")
    local=spec.get("loopback_test") is True
    if local:
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}",endpoint) or not 0<int(endpoint.rsplit(":",1)[1])<65536:
            logdata.fail("本机协议验收端点无效",503)
    elif endpoint not in {f"https://oss-{region}.aliyuncs.com",f"https://oss-{region}-internal.aliyuncs.com"}:
        logdata.fail("OSS 端点与批准的地域不符",503)
    buckets=spec.get("buckets")
    roots=buckets.get(bucket) if isinstance(buckets,dict) else None
    if not isinstance(roots,list) or not any(isinstance(root,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,50}(?:/[A-Za-z0-9_-]{1,50}){0,5}",root)
            and (prefix==root or prefix.startswith(root+"/")) for root in roots):
        logdata.fail("Bucket 或前缀未获部署者授权",403)
    if "executor_socket" in spec:
        if local or "credentials_file" in spec:
            logdata.fail("OSS 执行器必须独立使用厂商端点",503)
        path=spec["executor_socket"]
        if not isinstance(path,str) or not Path(path).is_absolute():
            logdata.fail("OSS 执行器套接字路径无效",503)
    else:
        credential=spec.get("credentials_file")
        if not isinstance(credential,str) or not Path(credential).is_absolute():logdata.fail("OSS 凭据文件路径无效",503)
    return spec


def client():
    try:
        from minio import Minio
        import urllib3
        cfg=private_json(PROFILE)
        pool=urllib3.PoolManager(timeout=urllib3.Timeout(connect=3,read=12),retries=urllib3.Retry(1,backoff_factor=.15))
        return Minio(ENDPOINT.removeprefix("http://"),cfg["access_key"],cfg["secret_key"],secure=False,region="us-east-1",http_client=pool)
    except (OSError,KeyError,ValueError,ImportError):
        logdata.fail("对象存储配置暂不可用",503)


@contextlib.contextmanager
def remote_call():
    try:
        yield
    except logdata.Problem:
        raise
    except Exception as exc:
        from minio.error import MinioException
        from urllib3.exceptions import HTTPError
        if isinstance(exc,(MinioException,HTTPError,OSError)):
            logdata.fail("对象存储未确认请求",502)
        raise


def read_object(api,bucket,key,size,version=None):
    stat=api.stat_object(bucket,key,version_id=version)
    if stat.size!=size or (version and stat.version_id!=version):logdata.fail("对象大小或版本不符",409)
    reader=api.get_object(bucket,key,version_id=version)
    digest=hashlib.sha256();received=0
    try:
        for block in reader.stream(512*1024):
            received+=len(block)
            if received>size:logdata.fail("对象长度发生变化",409)
            digest.update(block)
    finally:
        reader.close();reader.release_conn()
    if received!=size:logdata.fail("对象读取不完整",502)
    return digest.hexdigest(),received,stat.etag


def read_saved(db,actor,oid):
    row=visible_object(db,actor,oid)
    receipts={}
    if row["endpoint"]==ENDPOINT:
        with remote_call():digest,n,etag=read_object(client(),row["bucket"],row["object_key"],row["size"],row["version"])
    else:
        prefix=row["object_key"].rsplit("/s"+str(row["store_id"])+"/",1)[0]
        spec=authorize_destination(row["endpoint"],row["bucket"],prefix)
        with oss_backend(spec) as native:
            digest,n,etag=native.read(row["bucket"],row["object_key"],row["size"],row["version"],row["sha256"])
            receipts=dict(native.receipts)
        if (getattr(db, "dialect", None) == "mysql" or
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rdobj_write_receipts'").fetchone()):
            saved=db.execute("SELECT request_id FROM rdobj_write_receipts WHERE copy_id=?",(row["id"],)).fetchone()
            if saved:receipts["write"]=saved[0]
    if digest!=row["sha256"] or etag!=row["etag"]:
        logdata.fail("对象内容或 ETag 已变化",409)
    return {**dict(row),"provider":"minio" if row["endpoint"]==ENDPOINT else "aliyun-oss","verified":True,"received_bytes":n, **({"request_ids":receipts} if receipts else {})}


def archive(db,actor,data):
    import vault
    logdata.require_admin(actor)
    try:snap=vault.require_snapshot(db,actor,data.get("snapshot_id"))
    except vault.Problem as err:logdata.fail(str(err),err.status)
    sid=snap["store_id"]
    repo=db.execute("SELECT * FROM rdobj_repos WHERE store_id=?",(sid,)).fetchone()
    if not repo:logdata.fail("当前日志库尚未设置对象仓库",409)
    filename=checked(r"[a-f0-9]{32}\.jsonl\.gz",snap["filename"],"本地快照文件名")
    endpoint=repo["endpoint"];bucket=repo["bucket"]
    spec=authorize_destination(endpoint,bucket,repo["prefix"])
    # An endpoint-qualified key preserves old copies even when two endpoints serve the same bucket name.
    marker="oss-"+hashlib.sha256(endpoint.encode()).hexdigest()[:24]+"/" if spec else ""
    key=repo["prefix"]+"/s"+str(sid)+"/"+marker+filename
    existing=db.execute("SELECT id FROM rdobj_copies WHERE bucket=? AND object_key=?",(bucket,key)).fetchone()
    if existing:return read_saved(db,actor,existing["id"])
    try:fd=os.open(vault.storage_dir(db)/filename,os.O_RDONLY|os.O_NOFOLLOW)
    except OSError:logdata.fail("本地快照不可用",409)
    receipts={}
    with os.fdopen(fd,"rb") as source,remote_call():
        if os.fstat(source.fileno()).st_size!=snap["size_bytes"] or hashlib.file_digest(source,"sha256").hexdigest()!=snap["sha256"]:
            logdata.fail("本地快照校验失败",409)
        source.seek(0)
        if spec:
            with oss_backend(spec) as native:
                etag,version=native.write(bucket,key,source,snap["size_bytes"],repo["chunk_mib"]*1024*1024,snap["sha256"])
                digest,n,remote_etag=native.read(bucket,key,snap["size_bytes"],version,snap["sha256"])
                receipts=dict(native.receipts)
        else:
            api=client()
            if not api.bucket_exists(bucket):
                from minio.error import S3Error
                try:api.make_bucket(bucket)
                except S3Error as exc:
                    if exc.code!="BucketAlreadyOwnedByYou":raise
            reply=api.put_object(bucket,key,source,length=snap["size_bytes"],content_type="application/gzip",
                part_size=repo["chunk_mib"]*1024*1024,num_parallel_uploads=1,metadata={"rd-sha256":snap["sha256"]})
            digest,n,remote_etag=read_object(api,bucket,key,snap["size_bytes"],reply.version_id)
            etag,version=reply.etag,reply.version_id
    if digest!=snap["sha256"] or remote_etag!=etag:logdata.fail("对象存储回读校验失败",502)
    db.execute("INSERT OR IGNORE INTO rdobj_copies(store_id,snapshot_id,repository,bucket,object_key,size,sha256,etag,version,chunk_mib,created) "
       "VALUES(?,?,?,?,?,?,?,?,?,?,?)",(sid,snap["id"],repo["repository"],bucket,key,n,digest,etag,version,repo["chunk_mib"],int(time.time())))
    row=db.execute("SELECT * FROM rdobj_copies WHERE bucket=? AND object_key=?",(bucket,key)).fetchone()
    db.execute("INSERT OR IGNORE INTO rdobj_destinations(copy_id,endpoint) VALUES(?,?)",(row["id"],endpoint))
    if row["version"]!=version or row["etag"]!=etag:return read_saved(db,actor,row["id"])
    if receipts.get("write"):
        db.execute("INSERT OR IGNORE INTO rdobj_write_receipts VALUES(?,?)",(row["id"],receipts["write"]))
    return {**dict(row),"provider":"aliyun-oss" if spec else "minio","endpoint":endpoint,"verified":True,"received_bytes":n,
            **({"request_ids":receipts} if receipts else {})}


def oss_backend(profile):
    if "executor_socket" in profile:
        return ExecutorOSS(profile)
    return NativeOSS(profile)


def executor_socket_path(profile):
    path = profile.get("executor_socket")
    if not isinstance(path, str) or not os.path.isabs(path) or "\x00" in path:
        logdata.fail("OSS 执行器套接字路径无效", 503)
    try:
        info = os.lstat(path)
    except OSError:
        logdata.fail("OSS 执行器套接字不可用", 503)
    if (not fstat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid()
            or fstat.S_IMODE(info.st_mode) != 0o600):
        logdata.fail("OSS 执行器套接字类型、所有者或权限无效", 503)
    return path


class ExecutorOSS:
    """Use the deployment's private forwarded socket. Each operation owns one connection."""

    def __init__(self, profile):
        self.profile = profile
        self.receipts = {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def exchange(self, op, bucket, key, size, digest, version=None, source=None):
        if type(size) is not int or not 0 <= size <= EXECUTOR_MAX_SIZE:
            logdata.fail("OSS 执行器仅支持不超过 8 MiB 的单个快照", 413)
        request = {"op": op, "bucket": bucket, "key": key, "size": size, "sha256": digest}
        if version is not None:
            request["version"] = version
        header = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(20)
                conn.connect(executor_socket_path(self.profile))
                conn.sendall(header)
                if source is not None:
                    remaining = size
                    while remaining:
                        block = source.read(min(512 * 1024, remaining))
                        if not block:
                            logdata.fail("本地快照长度已变化", 409)
                        conn.sendall(block)
                        remaining -= len(block)
                conn.shutdown(socket.SHUT_WR)
                with conn.makefile("rb") as stream:
                    line = stream.readline(8193)
                    if len(line) > 8192 or not line.endswith(b"\n"):
                        logdata.fail("OSS 执行器响应头无效", 502)
                    reply = json.loads(line)
                    if not isinstance(reply, dict):
                        logdata.fail("OSS 执行器响应无效", 502)
                    if reply.get("ok") is not True:
                        request_id = reply.get("request_id")
                        suffix = ("，请求 ID " + request_id if valid_request_id(request_id) else "")
                        logdata.fail("OSS 执行器未确认请求" + suffix, 502)
                    etag, actual_version = self.check_receipt(reply, op, size, digest, version)
                    actual = hashlib.sha256()
                    remaining = size if op == "read" else 0
                    while remaining:
                        block = stream.read(min(512 * 1024, remaining))
                        if not block:
                            logdata.fail("OSS 执行器回读不完整", 502)
                        actual.update(block)
                        remaining -= len(block)
                    if stream.read(1):
                        logdata.fail("OSS 执行器响应超出预期大小", 502)
                    if op == "read" and actual.hexdigest() != digest:
                        logdata.fail("OSS 对象内容摘要已变化", 409)
                    return etag, actual_version, actual.hexdigest()
        except (OSError, UnicodeError, json.JSONDecodeError) as err:
            raise logdata.Problem(502, "OSS 执行器连接或响应不可用") from err

    def check_receipt(self, reply, op, size, digest, version):
        if type(reply.get("size")) is not int or reply["size"] != size or reply.get("sha256") != digest:
            logdata.fail("OSS 执行器回执的对象大小或摘要不符", 409)
        etag = reply.get("etag")
        if not isinstance(etag, str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,192}', etag.strip('"')):
            logdata.fail("OSS 执行器回执缺少有效 ETag", 502)
        actual_version = reply.get("version")
        if actual_version is not None and (not isinstance(actual_version, str) or
                not re.fullmatch(r"[!-~]{1,1024}", actual_version)):
            logdata.fail("OSS 执行器回执版本无效", 502)
        if version is not None and actual_version != version:
            logdata.fail("OSS 对象回读版本已变化", 409)
        ids = reply.get("request_ids")
        required = ("write",) if op == "put" else ("head", "get")
        if not isinstance(ids, dict) or not all(valid_request_id(ids.get(k)) for k in required):
            logdata.fail("OSS 执行器未返回完整请求编号", 502)
        self.receipts.update({k: ids[k] for k in required})
        return etag.strip('"'), actual_version

    def write(self, bucket, key, source, size, chunk, digest):
        etag, version, _ = self.exchange("put", bucket, key, size, digest, source=source)
        return etag, version

    def read(self, bucket, key, size, version, expected):
        etag, _, digest = self.exchange("read", bucket, key, size, expected, version=version)
        return digest, size, etag


def valid_request_id(identifier):
    return isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,192}", identifier) is not None


class NativeOSS:
    """The deployment profile supplies only local allowlisted access details to the official SDK."""
    def __init__(self,profile):
        self.receipts={}
        try:import alibabacloud_oss_v2 as sdk
        except ImportError:logdata.fail("未安装阿里云 OSS SDK",503)
        self.sdk=sdk
        credentials=private_json(profile["credentials_file"])
        for key in ("access_key_id","access_key_secret"):
            if not isinstance(credentials.get(key),str) or not credentials[key]:logdata.fail("OSS 凭据配置无效",503)
        token=credentials.get("security_token")
        if token is not None and not isinstance(token,str):logdata.fail("OSS 临时凭据配置无效",503)
        import requests
        from alibabacloud_oss_v2.transport.requests_client import RequestsHttpClient
        self.session=requests.Session()
        self.session.trust_env=False
        transport=RequestsHttpClient(session=self.session,connect_timeout=3,readwrite_timeout=20,enabled_redirect=False)
        self.api=sdk.Client(sdk.config.Config(http_client=transport,region=profile["region"],endpoint=profile["endpoint"],signature_version="v4",
             use_path_style=profile.get("loopback_test") is True,enabled_redirect=False,connect_timeout=3,
             readwrite_timeout=20,retry_max_attempts=2,credentials_provider=sdk.credentials.StaticCredentialsProvider(
                 credentials["access_key_id"],credentials["access_key_secret"],token)))

    def __enter__(self):return self

    def __exit__(self,typ,error,tb):
        self.session.close()
        if isinstance(error,self.sdk.exceptions.BaseError):
            logdata.fail("阿里云 OSS 未确认请求",502)
        return False

    def write(self,bucket,key,source,size,chunk,digest):
        sdk=self.sdk
        params={"bucket":bucket,"key":key}
        attributes={"metadata":{"rd-sha256":digest},"content_type":"application/gzip"}
        if size<=chunk:
            result=self.api.put_object(sdk.PutObjectRequest(**params,**attributes,body=source,content_length=size))
        else:
            if (size+chunk-1)//chunk>10000:logdata.fail("对象分片过多，请增大分块",400)
            upload=self.api.initiate_multipart_upload(sdk.InitiateMultipartUploadRequest(**params,**attributes))
            if not upload.upload_id:logdata.fail("OSS 未返回上传标识",502)
            parts=[]
            try:
                while block:=source.read(chunk):
                    number=len(parts)+1
                    part=self.api.upload_part(sdk.UploadPartRequest(**params,upload_id=upload.upload_id,part_number=number,body=block,content_length=len(block)))
                    if not part.etag:logdata.fail("OSS 分片缺少 ETag",502)
                    parts.append(sdk.UploadPart(part_number=number,etag=part.etag))
                result=self.api.complete_multipart_upload(sdk.CompleteMultipartUploadRequest(**params,upload_id=upload.upload_id,
                    complete_multipart_upload=sdk.CompleteMultipartUpload(parts=parts)))
            except Exception:
                with contextlib.suppress(sdk.exceptions.BaseError):
                    self.api.abort_multipart_upload(sdk.AbortMultipartUploadRequest(**params,upload_id=upload.upload_id))
                raise
        if not result.etag:logdata.fail("OSS 对象缺少 ETag",502)
        self.receipt("write",result)
        return result.etag.strip('"'),result.version_id

    def receipt(self,operation,result):
        identifier=result.request_id
        if valid_request_id(identifier):
            self.receipts[operation]=identifier

    def read(self,bucket,key,size,version,expected):
        args={"bucket":bucket,"key":key,"version_id":version}
        head=self.api.head_object(self.sdk.HeadObjectRequest(**args))
        etag=(head.etag or "").strip('"')
        if not etag or head.content_length!=size or (version and head.version_id!=version):
            logdata.fail("OSS 对象版本或长度不符",409)
        if (head.metadata or {}).get("rd-sha256")!=expected:logdata.fail("OSS 对象摘要元数据不符",409)
        reply=self.api.get_object(self.sdk.GetObjectRequest(**args,if_match=head.etag))
        digest=hashlib.sha256();received=0
        with contextlib.closing(reply.body) as stream:
            if (reply.etag or "").strip('"')!=etag or (version and reply.version_id!=version) or reply.content_length!=size:
                logdata.fail("OSS 回读响应版本或 ETag 不符",409)
            for block in stream.iter_bytes(block_size=512*1024):
                received+=len(block)
                if received>size:logdata.fail("OSS 回读对象超出预期大小",409)
                digest.update(block)
        if received!=size:logdata.fail("OSS 对象回读不完整",502)
        self.receipt("head",head)
        self.receipt("get",reply)
        return digest.hexdigest(),received,etag
