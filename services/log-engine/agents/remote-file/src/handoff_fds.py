"""Read-only bridge for scoped open generations during the migration window."""
import array,json,os,socket,stat
def request(sockpath,k):
    if not sockpath.is_socket():return None
    with socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET) as sock:
        sock.settimeout(1)
        try:sock.connect(str(sockpath))
        except (FileNotFoundError,ConnectionRefusedError):return None
        sock.send(json.dumps(k).encode());reply,control,flags,_=sock.recvmsg(16,socket.CMSG_SPACE(array.array('i').itemsize))
    fds=array.array('i')
    for level,kind,data in control:
        if level==socket.SOL_SOCKET and kind==socket.SCM_RIGHTS:fds.frombytes(data[:len(data)//fds.itemsize*fds.itemsize])
    try:
        if reply==b'absent' and not fds:return None
        if reply!=b'file' or flags&socket.MSG_CTRUNC or len(fds)!=1:raise ValueError('invalid handoff descriptor')
        st=os.fstat(fds[0])
        if not stat.S_ISREG(st.st_mode) or '%s:%s'%(st.st_dev,st.st_ino)!=k[2]:raise ValueError('handoff source identity changed')
        # Reopen the verified fd so seeking cannot share an offset with the former/live reader.
        return open('/proc/self/fd/%d'%fds[0],'rb')
    finally:
        for fd in fds:os.close(fd)
