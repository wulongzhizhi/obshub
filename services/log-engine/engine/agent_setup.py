"""Generate runnable collector commands with the operator's selected network and file scope."""
import hashlib
import json
import os
import re
import ssl
import shlex
from pathlib import Path,PurePosixPath,PureWindowsPath
import collector
import logdata

SCHEMA=""


def tls_profile(network, explicit_url):
    root = Path(os.environ.get("RD_STATE_DIR", Path(__file__).resolve().parent/"state"))
    profile = root/("collector-"+network)/"profile.json"
    try:
        saved = json.loads(profile.read_text())
        saved_origin = collector.base_url(saved["origin"])
    except FileNotFoundError:
        return explicit_url, ""
    except (KeyError, ValueError, TypeError, OSError):
        if explicit_url:
            return explicit_url, ""
        raise
    if explicit_url and collector.base_url(explicit_url) != saved_origin:
        return explicit_url, ""
    if not saved_origin.startswith("https://"):
        raise ValueError("TLS profile requires HTTPS")
    cert = saved["ca_certificate"]
    if not isinstance(cert,str) or len(cert)>65536 or not re.fullmatch(
        r"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*", cert
    ):
        raise ValueError("expected a single PEM certificate")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=cert)
    supplied_der = ssl.PEM_cert_to_DER_cert(cert)
    if supplied_der not in context.get_ca_certs(binary_form=True):
        raise ValueError("expected a CA certificate")
    return saved_origin, cert


def dispatch(db,method,path,query,body,actor):
    if path!="/rd/agent-setup":return None
    if not actor or actor["role"]!="admin":return 403,{"error":"需要管理权限"}
    if method!="POST":return 405,{"error":"需要 POST"}
    platform=body.get("platform","linux");network=body.get("network","local")
    if platform not in ("linux","macos","windows") or network not in ("local","private","public"):
        return 400,{"error":"请选择平台与网络"}
    name={"local":"RD_COLLECT_LOCAL_URL","private":"RD_COLLECT_PRIVATE_URL","public":"RD_COLLECT_PUBLIC_URL"}[network]
    origin=os.environ.get(name,"http://127.0.0.1:18681" if network=="local" else "")
    certificate=""
    if origin:
        try:origin=collector.base_url(origin)
        except ValueError:return 400,{"error":"采集地址须为有效的 HTTPS 或本机回环地址"}
    if network=="public" or (network=="private" and not origin):
        try:
            origin,certificate=tls_profile(network,origin)
        except (KeyError,TypeError,ValueError,OSError):
            return 409,{"error":("私网" if network=="private" else "公网")+"采集 TLS 配置无效"}
    if not origin:return 409,{"error":"服务端尚未配置 "+name}
    if network!="local" and not origin.startswith("https://"):
        return 400,{"error":"内网与公网采集入口要求 HTTPS"}
    agent=body.get("agent_id")
    if type(agent) is not int or agent<=0:return 400,{"error":"请选择已登记的 Agent 编号"}
    where,args=logdata.scope_clause(actor,"a")
    if not db.execute("SELECT a.id FROM ops_agents a WHERE a.id=? AND "+where,[agent,*args]).fetchone():
        return 404,{"error":"节点不存在或不可访问"}
    directory=body.get("directory")
    if not isinstance(directory,str) or len(directory)>512 or any(ord(c)<32 for c in directory):
        return 400,{"error":"需要本机允许采集的绝对目录"}
    flavor=PureWindowsPath if platform=="windows" else PurePosixPath
    folder=flavor(directory)
    if not folder.is_absolute() or folder.parent==folder or ".." in folder.parts:
        return 400,{"error":"请选择不含父级跳转的专用绝对目录"}
    if platform=="windows" and (folder.drive.startswith(("\\\\?\\","\\\\.\\")) or
        any(part.endswith((" ",".")) or any(ch in '<>:"|?*' for ch in part)
            for part in folder.parts[1:])):
        return 400,{"error":"请选择有效的 Windows 日志目录"}
    args=(["py","-3"] if platform=="windows" else ["python3"])+["rd_collector.py","--base-url",origin,"--agent-id",str(agent),
        "--token-file","agent.token","--state","collector-cursor.json","--allow-dir",directory]
    if certificate:
        args.extend(["--ca-file","collector-ca.pem"])
    if platform=="windows":
        command="& "+" ".join("'"+v.replace("'","''")+"'" for v in args)
    else:command=shlex.join(args)
    prepare="在 Agent 管理页下载 rd_collector.py，将节点令牌保存至当前工作目录的 agent.token。"
    prepare+=("请使用 Windows ACL 将文件读取权限制为当前账号、系统和管理员。" if platform=="windows" else "将令牌文件权限设为 0600。")
    result={"platform":platform,"network":network,"command":command,"preparation":prepare,"args":args}
    if certificate:
        der=ssl.PEM_cert_to_DER_cert(certificate)
        result.update(ca_certificate=certificate,ca_sha256=hashlib.sha256(der).hexdigest())
        result["preparation"]+=" 在同一目录保存下载的 collector-ca.pem，由此进程校验"+("私网" if network=="private" else "公网")+"入口的 TLS 证书。"
    return 200,result
