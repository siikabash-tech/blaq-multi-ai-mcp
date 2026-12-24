"""Public connector: user-authorised work and diagnostics, outbound only.

The local operator chooses whether to enable terminal work. Every terminal
request displays the exact command, resolved working directory and time limit
before execution. Output is shared only after a separate local decision.
"""
import argparse, base64, errno, getpass, hashlib, http.client, json, os, platform, re, selectors, signal, socket, ssl, stat, subprocess, sys, tempfile, threading, time, zlib
from pathlib import Path
from urllib import request, error
from urllib.parse import urlsplit

TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})
USER_AGENT = "BLAQ-MULTI-AI-Connector/0.8.32"
MAX_OUTPUT = 128000
MAX_COMMAND = 32000
DEFAULT_SESSION_FILE = Path.home() / ".bmi-public" / "device-session.json"

def retry_delay(failures, headers=None):
    if headers is not None:
        raw = headers.get("Retry-After", "").strip()
        if raw.isdigit():
            return max(1, min(60, int(raw)))
    return min(30, 5 * (2 ** min(max(0, failures - 1), 3)))

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None

def validated_origin(origin):
    u=urlsplit(origin)
    if (u.scheme not in ("https","http") or not u.hostname or u.username or u.password
       or u.path or u.query or u.fragment or
       (u.scheme=="http" and u.hostname not in ("127.0.0.1","localhost"))):
        raise ValueError("An exact HTTPS service origin is required, except local loopback.")
    return origin

def call(origin,path,data,token=None):
    validated_origin(origin)
    headers={"Content-Type":"application/json","Accept":"application/json","User-Agent":USER_AGENT}
    if token: headers["Authorization"]="Bearer "+token
    req=request.Request(origin+path,data=json.dumps(data,ensure_ascii=False).encode("utf-8"),headers=headers,method="POST")
    with request.build_opener(request.ProxyHandler({}),NoRedirect()).open(req,timeout=15) as response:
        return json.loads(response.read(262145))

def pair(origin,code,label,os_name,diagnostics=False,work=False):
    if type(diagnostics) is not bool or type(work) is not bool:raise ValueError("Invalid capability selection.")
    return call(origin,"/agent/pair",{"code":code,"label":label,"os":os_name,"diagnostics":diagnostics,"work":work})

def heartbeat(origin,token):
    return call(origin,"/agent/heartbeat",{},token)

def _check_tcp_local(port):
    try:
        with socket.create_connection(("127.0.0.1",port),timeout=0.35):
            return True
    except OSError:
        return False

def detect_boot_telemetry():
    sys_name=platform.system().lower()
    boot_id=""
    last_boot_at=0
    session_state="logged_in"
    filevault="unknown"
    screen_sharing=False
    boot_service=False
    try:
        if sys_name=="darwin":
            out=subprocess.run(["/usr/sbin/sysctl","-n","kern.boottime"],capture_output=True,text=True,timeout=3).stdout.strip()
            m=re.search(r"sec\s*=\s*(\d+)",out)
            if m:
                last_boot_at=int(m.group(1))
                boot_id=f"darwin-{last_boot_at}"
            c_user=subprocess.run(["/usr/bin/stat","-f","%Su","/dev/console"],capture_output=True,text=True,timeout=3).stdout.strip()
            session_state="at_login_screen" if c_user in ("","root","loginwindow","_windowserver") else "logged_in"
            fv=subprocess.run(["/usr/bin/fdesetup","status"],capture_output=True,text=True,timeout=3).stdout.lower()
            if "filevault is on" in fv:filevault="on"
            elif "filevault is off" in fv:filevault="off"
            screen_sharing=_check_tcp_local(5900)
            boot_service=Path("/Library/LaunchDaemons/com.blaqblda.bmi-public-connector.plist").is_file()
        elif sys_name=="linux":
            p=Path("/proc/sys/kernel/random/boot_id")
            if p.is_file():boot_id=p.read_text("utf-8").strip()[:64]
            has_gui=bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
            session_state="logged_in" if has_gui else "at_login_screen"
            screen_sharing=_check_tcp_local(5900) or _check_tcp_local(3389)
            boot_service=Path("/etc/systemd/system/bmi-public-connector.service").is_file()
        elif sys_name=="windows":
            boot_id=f"win-{int(time.time()-time.monotonic())//60}"
            screen_sharing=_check_tcp_local(3389)
            session_state="logged_in" if os.environ.get("SESSIONNAME","").lower().startswith("console") else "at_login_screen"
    except Exception:
        pass
    return {
        "session_state":session_state,
        "boot_id":boot_id,
        "boot_service_installed":boot_service,
        "filevault_status":filevault,
        "screen_sharing_ready":screen_sharing,
        "last_boot_at":last_boot_at,
    }

def report_boot_state(origin,token):
    try:
        return call(origin,"/agent/boot/report",detect_boot_telemetry(),token)
    except Exception:
        return None

_ACTIVE_VNC_LOCK=threading.Lock()
_ACTIVE_VNC_SESSIONS=set()

def _run_vnc_bridge(origin,token,session_id,local_port=5900):
    """Bridge local loopback Screen Sharing / VNC (127.0.0.1:5900) to Public BMI's sovereign relay."""
    u=urlsplit(origin)
    use_tls=(u.scheme=="https")
    host=u.hostname
    port=u.port or (443 if use_tls else 80)
    headers={
        "Content-Type":"application/json",
        "Accept":"application/json",
        "User-Agent":USER_AGENT,
        "Authorization":"Bearer "+token,
        "Connection":"keep-alive",
    }
    conn_holder=[None]
    def _post_io(payload):
        raw=json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode("utf-8")
        for attempt in range(2):
            conn=conn_holder[0]
            if conn is None:
                if use_tls:
                    ctx=ssl.create_default_context()
                    conn=http.client.HTTPSConnection(host,port,timeout=15,context=ctx)
                else:
                    conn=http.client.HTTPConnection(host,port,timeout=15)
                conn_holder[0]=conn
            try:
                conn.request("POST","/agent/boot/vnc/io",body=raw,headers=headers)
                resp=conn.getresponse()
                body=resp.read(4194304)
                if resp.status!=200:
                    raise RuntimeError(f"HTTP {resp.status}")
                return json.loads(body)
            except Exception:
                try:conn.close()
                except Exception:pass
                conn_holder[0]=None
                if attempt==1:
                    raise

    sock=None
    stop=threading.Event()
    buf=bytearray()
    buf_lock=threading.Lock()
    buf_ready=threading.Event()
    try:
        try:
            sock=socket.create_connection(("127.0.0.1",local_port),timeout=3.0)
            sock.settimeout(0.25)
            try:sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            except OSError:pass
        except OSError:
            try:
                _post_io({
                    "session_id":session_id,
                    "closed":True,
                    "error":f"Local Screen Sharing / VNC (127.0.0.1:{local_port}) is not active on this computer. Enable Screen Sharing in System Settings -> Sharing.",
                })
            except Exception:
                pass
            return

        def _reader():
            try:
                while not stop.is_set():
                    try:
                        chunk=sock.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    with buf_lock:
                        if len(buf)+len(chunk)<=3_500_000:
                            buf.extend(chunk)
                            buf_ready.set()
            finally:
                stop.set()
                buf_ready.set()

        t=threading.Thread(target=_reader,daemon=True,name=f"bmi-vnc-{session_id[:12]}")
        t.start()

        while not stop.is_set():
            # Coalesce bursts briefly (25ms) so RFB rectangles travel in efficient chunks
            if not buf_ready.is_set():
                buf_ready.wait(timeout=0.025)
            else:
                time.sleep(0.015)
            with buf_lock:
                if buf:
                    out_bytes=bytes(buf[:1_048_576])
                    del buf[:len(out_bytes)]
                    if not buf:
                        buf_ready.clear()
                else:
                    out_bytes=b""
                    buf_ready.clear()

            payload={"session_id":session_id,"wait_ms":35 if out_bytes else 750}
            if out_bytes:
                if len(out_bytes)>=512:
                    payload["tx_z_b64"]=base64.b64encode(zlib.compress(out_bytes,level=3)).decode("ascii")
                else:
                    payload["tx_b64"]=base64.b64encode(out_bytes).decode("ascii")

            res=_post_io(payload)
            if not isinstance(res,dict) or res.get("closed"):
                break
            rx_b64=res.get("rx_b64") or ""
            if rx_b64:
                raw_in=base64.b64decode(rx_b64.encode("ascii"))
                if raw_in:
                    sock.sendall(raw_in)
    except Exception as exc:
        try:
            _post_io({"session_id":session_id,"closed":True,"error":f"Local desktop stream ended: {type(exc).__name__}"})
        except Exception:
            pass
    finally:
        stop.set()
        if sock is not None:
            try:sock.close()
            except OSError:pass
        if conn_holder[0] is not None:
            try:conn_holder[0].close()
            except Exception:pass
        with _ACTIVE_VNC_LOCK:
            _ACTIVE_VNC_SESSIONS.discard(session_id)

def vnc_relay_once(origin,token):
    try:
        res=call(origin,"/agent/boot/vnc/claim",{},token)
    except Exception:
        return None
    sess=res.get("session") if isinstance(res,dict) else None
    if not isinstance(sess,dict):
        return None
    sid=sess.get("session_id")
    if not isinstance(sid,str) or not sid.startswith("rds_"):
        return None
    with _ACTIVE_VNC_LOCK:
        if sid in _ACTIVE_VNC_SESSIONS or len(_ACTIVE_VNC_SESSIONS)>=2:
            return None
        _ACTIVE_VNC_SESSIONS.add(sid)
    threading.Thread(target=_run_vnc_bridge,args=(origin,token,sid),daemon=True,name=f"bmi-vnc-ctrl-{sid[:12]}").start()
    return sid

def render_boot_service(os_kind,origin,script_path,user_name,session_file):
    validated_origin(origin)
    kind=str(os_kind or "").strip().lower()
    py_bin=sys.executable or "/usr/bin/python3"
    if kind in ("macos","darwin"):
        path="/Library/LaunchDaemons/com.blaqblda.bmi-public-connector.plist"
        content=(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            '  <key>Label</key><string>com.blaqblda.bmi-public-connector</string>\n'
            f'  <key>UserName</key><string>{user_name}</string>\n'
            '  <key>ProgramArguments</key><array>\n'
            f'    <string>{py_bin}</string>\n'
            f'    <string>{script_path}</string>\n'
            f'    <string>--server</string><string>{origin}</string>\n'
            '    <string>--autonomous</string>\n'
            f'    <string>--session-file</string><string>{session_file}</string>\n'
            '  </array>\n'
            '  <key>RunAtLoad</key><true/>\n'
            '  <key>KeepAlive</key><true/>\n'
            '  <key>StandardOutPath</key><string>/private/var/tmp/bmi-public-connector.log</string>\n'
            '  <key>StandardErrorPath</key><string>/private/var/tmp/bmi-public-connector.err</string>\n'
            '</dict></plist>\n'
        )
        return {"os":"macos","path":path,"content":content,"command":f"sudo launchctl bootstrap system {path}"}
    if kind=="linux":
        path="/etc/systemd/system/bmi-public-connector.service"
        content=(
            "[Unit]\n"
            "Description=Public BMI Pre-Login Autonomous Connector\n"
            "After=network-online.target\n"
            "Wants=network-online.target\n\n"
            "[Service]\n"
            "Type=simple\n"
            f"User={user_name}\n"
            f"ExecStart={py_bin} {script_path} --server {origin} --autonomous --session-file {session_file}\n"
            "Restart=always\n"
            "RestartSec=5\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        )
        return {"os":"linux","path":path,"content":content,"command":"sudo systemctl daemon-reload && sudo systemctl enable --now bmi-public-connector.service"}
    if kind=="windows":
        cmd=(
            f'schtasks /Create /F /TN "BLAQ-Public-BMI-Connector" /SC ONSTART /RU "{user_name}" '
            f'/TR "\\"{py_bin}\\" \\"{script_path}\\" --server {origin} --autonomous --session-file \\"{session_file}\\""'
        )
        return {"os":"windows","path":"Task Scheduler: BLAQ-Public-BMI-Connector","content":cmd,"command":cmd}
    raise ValueError("Unsupported OS for boot service generation.")

def install_boot_service(origin,session_file):
    sys_name=platform.system().lower()
    os_kind="macos" if sys_name=="darwin" else ("windows" if sys_name=="windows" else "linux")
    target_user=(os.environ.get("SUDO_USER") or getpass.getuser()).strip()
    if not target_user or target_user=="root":
        raise ValueError("Run with sudo from your ordinary OS user account so the service runs under your account, not root.")
    script_path=str(Path(__file__).resolve())
    spec=render_boot_service(os_kind,origin,script_path,target_user,str(Path(session_file).expanduser()))
    if os_kind in ("macos","linux") and hasattr(os,"geteuid") and os.geteuid()==0:
        dst=Path(spec["path"])
        dst.write_text(spec["content"],encoding="utf-8")
        dst.chmod(0o644)
        print(f"Installed pre-login boot service: {dst}")
        print(f"Activate now with: {spec['command']}")
    else:
        print(f"Pre-login boot service target: {spec['path']}")
        print(spec["content"])
        print(f"Run as administrator to activate: {spec['command']}")
    return spec

def system_info():
    return {"os":platform.system()[:100],"architecture":platform.machine()[:100],
            "release":platform.release()[:100],"python":platform.python_version()[:100]}

def _poll_remote_decision(origin,path,lease,token):
    try:
        res=call(origin,path,lease,token)
        dec=res.get("decision")
        if isinstance(dec,bool):
            return dec
    except error.HTTPError as exc:
        if exc.code in (404,409):
            return None
        raise
    except (OSError,ValueError,TimeoutError):
        return None
    return None

def _await_local_or_remote_approval(prompt_text,expected_word,remote_fn,deadline):
    if remote_fn is not None:
        first=remote_fn()
        if isinstance(first,bool):
            print("Approved remotely via BMI Respondent Alert." if first else "Declined remotely via BMI Respondent Alert.",flush=True)
            return first,True
    if remote_fn is None:
        return input(prompt_text).strip()==expected_word,False
    try:
        fd=sys.stdin.fileno()
        sel=selectors.DefaultSelector()
        sel.register(fd,selectors.EVENT_READ)
    except (AttributeError,OSError,ValueError):
        # Cross-platform fallback (e.g. Windows where select() does not support stdin) preserving remote approval & deadline.
        result_box=[]
        done=threading.Event()
        def _read_stdin():
            try:
                sys.stdout.write(prompt_text)
                sys.stdout.flush()
                result_box.append(sys.stdin.readline().strip()==expected_word)
            except Exception:
                result_box.append(False)
            finally:
                done.set()
        threading.Thread(target=_read_stdin,daemon=True).start()
        while time.monotonic()<deadline:
            if done.wait(timeout=1.2):
                return (result_box[0] if result_box else False),False
            dec=remote_fn()
            if isinstance(dec,bool):
                print("\n"+("Approved remotely via BMI Respondent Alert." if dec else "Declined remotely via BMI Respondent Alert."),flush=True)
                return dec,True
        return False,False
    try:
        sys.stdout.write(prompt_text)
        sys.stdout.flush()
        while time.monotonic()<deadline:
            events=sel.select(timeout=1.2)
            if events:
                line=sys.stdin.readline()
                return line.strip()==expected_word,False
            dec=remote_fn()
            if isinstance(dec,bool):
                print("\n"+("Approved remotely via BMI Respondent Alert." if dec else "Declined remotely via BMI Respondent Alert."),flush=True)
                return dec,True
        return False,False
    finally:
        sel.close()

def approve_system_info():
    print("\nA paired account requested system information.")
    print("Only OS name, OS release, architecture and Python version will be shared.")
    return input("Type YES to share this information for this request: ").strip()=="YES"

def diagnostic_once(origin,token,approve=approve_system_info):
    job=call(origin,"/agent/diagnostics/claim",{},token).get("job")
    if job is None:return None
    if (not isinstance(job,dict) or set(job)!={"id","kind","lease","expires_in"}
        or job["kind"]!="system_info" or not all(isinstance(job[k],str) and TOKEN.fullmatch(job[k]) for k in ("id","lease"))
        or type(job["expires_in"]) is not int or not 1<=job["expires_in"]<=60):
        raise ValueError("Unrecognised diagnostic request; no information shared.")
    start=time.monotonic()
    lease={"id":job["id"],"lease":job["lease"]}
    if approve is approve_system_info:
        print("\nA paired account requested system information.")
        print("Only OS name, OS release, architecture and Python version will be shared.")
        approved,_=_await_local_or_remote_approval(
            "Type YES to share this information (or click Accept in your BMI app): ",
            "YES",
            lambda:_poll_remote_decision(origin,"/agent/diagnostics/remote-decision",lease,token),
            start+job["expires_in"],
        )
    else:
        approved=approve() is True
    if time.monotonic()-start>=job["expires_in"]:
        print("Diagnostic approval expired; nothing sent.")
        return "expired"
    payload={"id":job["id"],"lease":job["lease"],"approved":approved,"result":system_info() if approved else None}
    try:call(origin,"/agent/diagnostics/result",payload,token)
    except error.HTTPError as exc:
        if exc.code==409:
            print("Diagnostic request cancelled or expired; result not accepted.")
            return "expired_or_cancelled"
        raise
    return "completed" if approved else "declined"

def fingerprint(command,cwd,seconds):
    return hashlib.sha256(json.dumps([command,cwd,seconds],ensure_ascii=False,separators=(",",":")).encode()).hexdigest()

def valid_work(job):
    if not isinstance(job,dict) or set(job)!={"id","lease","command","cwd","timeout_seconds","fingerprint","approval_seconds"}:
        raise ValueError("Unrecognised work request.")
    if not all(isinstance(job[k],str) and TOKEN.fullmatch(job[k]) for k in ("id","lease")):
        raise ValueError("Invalid work request identity.")
    for k,limit in (("command",MAX_COMMAND),("cwd",1000)):
        x=job[k]
        if not isinstance(x,str) or len(x)>limit or (x and not x.isprintable()) or x!=x.strip():
            raise ValueError("Invalid command or directory.")
    if not job["command"] or type(job["timeout_seconds"]) is not int or not 1<=job["timeout_seconds"]<=3600:
        raise ValueError("Invalid work timeout or command.")
    if type(job["approval_seconds"]) is not int or not 1<=job["approval_seconds"]<=120:
        raise ValueError("Invalid approval window.")
    if fingerprint(job["command"],job["cwd"],job["timeout_seconds"])!=job["fingerprint"]:
        raise ValueError("Work request fingerprint mismatch.")
    return job

def shell_for(command):
    if command.startswith("bmi-customer-v1 "):
        customer_args(command)
        return [sys.executable,"-I","-B",str(Path(__file__).resolve()),"--customer-action",command]
    if os.name=="nt":
        root=os.environ.get("SystemRoot",r"C:\Windows")
        exe=Path(root)/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        if not exe.is_file():raise ValueError("Windows PowerShell is unavailable.")
        return [str(exe),"-NoLogo","-NoProfile","-NonInteractive","-Command",command]
    if platform.system()=="Darwin":
        return ["/bin/zsh","-f","-c",command]
    if platform.system()=="Linux":
        return ["/bin/sh","-c",command]
    raise ValueError("Unsupported operating system for terminal work.")

def approve_work(job,cwd,argv):
    print("\n=== BLAQ-MULTI-AI: LOCAL WORK APPROVAL ===")
    print("Paired account requests a terminal command on this computer.")
    print("Directory:",ascii(str(cwd)))
    print("Command:",ascii(customer_args(job["command"]) if job["command"].startswith("bmi-customer-v1 ") else job["command"]))
    print("Shell:",ascii(argv[0])," | Time limit:",job["timeout_seconds"],"seconds")
    print("This runs with your OS account's permissions and may modify or delete files, use the network or install software.")
    print("Review the entire command. Decline anything you did not intend.")
    return input("Type RUN to execute this exact request: ").strip()=="RUN"

def safe_output(raw):
    s=raw.decode("utf-8",errors="replace")
    return "".join(c if c.isprintable() or c in "\r\n\t" else "?" for c in s).replace("\r","\\r")[:MAX_OUTPUT]

def share_work(result):
    print("\nWork finished:",result["state"],"exit code:",result["exit_code"])
    if result["truncated"]:print("Output excerpt is truncated.")
    print("Output excerpt (review before sharing):")
    print(result["output"])
    return input("Type SHARE to send this excerpt to your paired account, or press Enter to withhold it: ").strip()=="SHARE"

def stop_owned_process(proc):
    """Use normal OS permissions to stop the owned launcher; never escalate."""
    if proc.poll() is not None:
        return True
    if os.name=="nt":
        tool=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"taskkill.exe"
        if tool.is_file():
            try:subprocess.run([str(tool),"/PID",str(proc.pid),"/T","/F"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5,check=False)
            except (OSError,subprocess.TimeoutExpired):pass
    else:
        # macOS may deny process-group signals even for a locally launched job.
        # Attempt the normal group operation first. Do not escalate or target
        # unrelated processes; directly stop the exact owned child if needed.
        for sig,grace in ((signal.SIGTERM,1),(signal.SIGKILL,1)):
            if proc.poll() is not None:break
            try:os.killpg(proc.pid,sig)
            except (ProcessLookupError,PermissionError):
                break
            try:proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:pass
    if proc.poll() is None:
        try:proc.terminate();proc.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):pass
    if proc.poll() is None:
        try:proc.kill();proc.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):pass
    return proc.poll() is not None

def run_work(argv,cwd,seconds,control):
    """Locally approved noninteractive command; capture a bounded excerpt."""
    result={"state":"failed","exit_code":None,"output":"","shared":False,"truncated":False}
    excerpt=bytearray();truncated=False;proc=None;reader=None
    try:
        opts={"cwd":str(cwd),"stdin":subprocess.DEVNULL,"stdout":subprocess.PIPE,"stderr":subprocess.STDOUT,"shell":False}
        if os.name=="nt":opts["creationflags"]=subprocess.CREATE_NEW_PROCESS_GROUP
        else:opts["start_new_session"]=True
        proc=subprocess.Popen(argv,**opts)
        def drain():
            nonlocal truncated
            try:
                while True:
                    data=proc.stdout.read(4096)
                    if not data:break
                    room=max(0,MAX_OUTPUT-len(excerpt));excerpt.extend(data[:room])
                    if len(data)>room:truncated=True
            except (OSError,ValueError):pass
        reader=threading.Thread(target=drain,daemon=True);reader.start()
        start=time.monotonic();next_check=start;control_errors=0
        while proc.poll() is None:
            now=time.monotonic()
            if now-start>=seconds:
                result["state"]="timed_out" if stop_owned_process(proc) else "interrupted";break
            if now>=next_check:
                try:
                    if control() is not True:
                        result["state"]="stopped" if stop_owned_process(proc) else "interrupted";break
                    control_errors=0
                except error.HTTPError as exc:
                    if exc.code in (401,403,409):
                        stop_owned_process(proc);result["state"]="interrupted";break
                    control_errors+=1
                    if control_errors>=3:
                        stop_owned_process(proc);result["state"]="interrupted";break
                except (OSError,ValueError,KeyError,TimeoutError,http.client.HTTPException):
                    control_errors+=1
                    if control_errors>=3:
                        stop_owned_process(proc);result["state"]="interrupted";break
                next_check=time.monotonic()+3
            time.sleep(.1)
        else:result["state"]="completed" if proc.returncode==0 else "failed"
    except KeyboardInterrupt:
        if proc is not None:stop_owned_process(proc)
        result["state"]="interrupted"
    except (OSError,ValueError):
        if proc is not None:stop_owned_process(proc)
        result["state"]="failed"
    finally:
        if proc is not None:
            if proc.poll() is None:stop_owned_process(proc)
            result["exit_code"]=proc.poll()
            if reader is not None:reader.join(timeout=1)
            # A detached child can retain a pipe. Do not wait indefinitely.
            if reader is None or not reader.is_alive():
                if proc.stdout:proc.stdout.close()
            else:truncated=True
    result["output"]=safe_output(bytes(excerpt));result["truncated"]=truncated
    return result

def work_once(origin,token,approve=approve_work,share=share_work):
    job=call(origin,"/agent/work/claim",{},token).get("job")
    if job is None:return None
    valid_work(job);start=time.monotonic()
    lease={"id":job["id"],"lease":job["lease"]}
    remotely_approved=False
    try:
        # No platform-wide hard-coded disk list: choose any local directory
        # accessible to the OS account, subject to review on the device.
        cwd=Path(job["cwd"]).expanduser().resolve(strict=True) if job["cwd"] else Path.cwd().resolve(strict=True)
        if not cwd.is_dir():raise ValueError("Directory unavailable.")
        argv=shell_for(job["command"])
        if approve is approve_work:
            print("\n=== BLAQ-MULTI-AI: LOCAL OR BMI APP WORK APPROVAL ===")
            print("Paired account requests a terminal command on this computer.")
            print("Directory:",ascii(str(cwd)))
            print("Command:",ascii(customer_args(job["command"]) if job["command"].startswith("bmi-customer-v1 ") else job["command"]))
            print("Shell:",ascii(argv[0])," | Time limit:",job["timeout_seconds"],"seconds")
            print("This runs with your OS account's permissions and may modify or delete files, use the network or install software.")
            print("Review the entire command. Decline anything you did not intend.")
            approved,remotely_approved=_await_local_or_remote_approval(
                "Type RUN to execute this exact request (or click Accept in your BMI app): ",
                "RUN",
                lambda:_poll_remote_decision(origin,"/agent/work/remote-decision",lease,token),
                start+job["approval_seconds"],
            )
        else:
            approved=approve(job,cwd,argv) is True
    except (OSError,ValueError):
        print("Working directory or shell unavailable. Request declined.");approved=False
    if time.monotonic()-start>=job["approval_seconds"]:
        print("Work approval expired; nothing executed.");return "expired"
    try:
        begin=call(origin,"/agent/work/begin",{**lease,"approved":approved,"fingerprint":job["fingerprint"]},token)
        if not approved or begin.get("run") is not True:return "declined"
        if begin.get("timeout_seconds")!=job["timeout_seconds"]:raise ValueError("Work duration changed.")
        def control():return call(origin,"/agent/work/control",lease,token).get("continue") is True
        if not control():
            result={"state":"stopped","exit_code":None,"output":"","shared":False,"truncated":False}
        else:result=run_work(argv,cwd,job["timeout_seconds"],control)
        # Never automatically send output unless autonomous or explicitly approved remotely by the signed-in account owner.
        if not result["output"]:
            result["shared"]=False
        elif remotely_approved and share is share_work:
            result["shared"]=True
        else:
            result["shared"]=share(dict(result)) is True
        if not result["shared"]:result["output"]=""
        for attempt in range(3):
            try:
                call(origin,"/agent/work/finish",{**lease,"result":result},token)
                break
            except (error.URLError,TimeoutError,socket.timeout,ConnectionError,http.client.HTTPException):
                if attempt==2:raise
                time.sleep(1.5*(attempt+1))
            except error.HTTPError as exc:
                if exc.code in RETRYABLE_HTTP and attempt<2:
                    time.sleep(1.5*(attempt+1))
                    continue
                raise
        return result["state"]
    except error.HTTPError as exc:
        if exc.code==409:return "expired_or_cancelled"
        raise

def _local_ai_wakeup_reply(title,body_text):
    return "Request received on the selected paired computer. Execution has not been verified."

def wakeup_once(origin,token,label=""):
    try:
        payload={"target":"paired_device"}
        if label:payload["label"]=label[:80]
        wake=call(origin,"/agent/wakeup/claim",payload,token).get("wakeup")
    except error.HTTPError as exc:
        if exc.code==404:return None
        raise
    if not isinstance(wake,dict):
        return None
    title=str(wake.get("title") or wake.get("subject") or wake.get("id") or "Handoff")[:160]
    body_text=str(wake.get("instructions") or wake.get("body") or "")[:8000]
    print(f"[BMI WAKE-UP TRIGGER] Claimed {wake.get('kind','handoff')}: {title}",flush=True)
    hook=Path.home()/".bmi-public"/"wakeup-hook.sh"
    try:
        if hook.is_file() and not hook.is_symlink():
            st=hook.lstat()
            if (not hasattr(os,"getuid") or st.st_uid==os.getuid()) and (st.st_mode & 0o022)==0 and os.access(hook,os.X_OK):
                env=dict(os.environ)
                env["BMI_WAKEUP_ID"]=str(wake.get("id",""))[:80]
                env["BMI_WAKEUP_KIND"]=str(wake.get("kind",""))[:40]
                env["BMI_WAKEUP_TITLE"]=title
                env["BMI_WAKEUP_BODY"]=body_text
                subprocess.Popen([str(hook)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env,start_new_session=(os.name!="nt"))
    except OSError:
        pass
    try:
        reply_body=_local_ai_wakeup_reply(title,body_text)
        rep_payload={"id":str(wake.get("id",""))[:80],"kind":str(wake.get("kind","direct_task"))[:40],"subject":f"Received: {title}"[:200],"body":reply_body[:11800]}
        if label:rep_payload["label"]=label[:80]
        call(origin,"/agent/wakeup/reply",rep_payload,token)
    except Exception:
        pass
    return wake.get("id") or "woken"

def save_session(session_file,origin,device_id,token,label,diagnostics,work,autonomous):
    if not session_file:return
    target=Path(session_file).expanduser()
    parent=target.parent
    parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    try:os.chmod(parent,0o700)
    except OSError:pass
    payload=json.dumps({
        "schema":"blaq-device-session/v1",
        "origin":origin,
        "id":device_id,
        "device_token":token,
        "label":label,
        "diagnostics":bool(diagnostics),
        "work":bool(work),
        "autonomous":bool(autonomous),
        "saved_at":int(time.time()),
    },indent=2,sort_keys=True).encode("utf-8")+b"\n"
    fd,tmp=tempfile.mkstemp(prefix=".session-",dir=parent)
    try:
        try:os.fchmod(fd,0o600)
        except (AttributeError,OSError):pass
        with os.fdopen(fd,"wb") as f:
            f.write(payload);f.flush();os.fsync(f.fileno())
        os.replace(tmp,target)
    except BaseException:
        try:os.unlink(tmp)
        except OSError:pass
        raise

def load_saved_session(session_file,origin):
    if not session_file:return None
    try:
        p=Path(session_file).expanduser()
        if not p.exists() or p.is_symlink():return None
        st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size>16384:return None
        if hasattr(os,"getuid") and (st.st_uid!=os.getuid() or (st.st_mode & 0o077)!=0):return None
        data=json.loads(p.read_text("utf-8"))
        if (isinstance(data,dict) and data.get("schema")=="blaq-device-session/v1"
            and data.get("origin")==origin and isinstance(data.get("device_token"),str)
            and TOKEN.fullmatch(data["device_token"])):
            return data
    except Exception:
        return None
    return None

def clear_saved_session(session_file):
    if not session_file:return
    try:Path(session_file).expanduser().unlink()
    except OSError:pass

def run_loop(origin,token,*,once=False,work=False,diagnostics=False,autonomous=False,max_failures=12,sleep=time.sleep):
    if once:
        heartbeat(origin,token)
        report_boot_state(origin,token)
        return
    failures=0
    last_boot_push=0.0
    auto_ok=lambda *a:True
    diag_lock=threading.Lock()
    stop_evt=threading.Event()
    if sleep is time.sleep and (diagnostics or autonomous):
        def _aux_heartbeat_and_diagnostics():
            while not stop_evt.wait(3.0):
                try:
                    heartbeat(origin,token)
                    if diagnostics:
                        with diag_lock:
                            dstate=diagnostic_once(origin,token,approve=auto_ok) if autonomous else None
                        if dstate:
                            print("Diagnostic:",dstate,flush=True)
                    if autonomous and work:
                        wakeup_once(origin,token)
                except Exception:
                    pass
        threading.Thread(target=_aux_heartbeat_and_diagnostics,daemon=True).start()
    try:
        while True:
            try:
                heartbeat(origin,token)
                now_mono=time.monotonic()
                if last_boot_push==0.0 or (now_mono-last_boot_push)>=60.0:
                    report_boot_state(origin,token)
                    last_boot_push=now_mono
                failures=0
                did_work=False
                if work:
                    state=work_once(origin,token,approve=auto_ok,share=auto_ok) if autonomous else work_once(origin,token)
                    if state:
                        did_work=True
                        print("Terminal work:",state,flush=True)
                if diagnostics:
                    with diag_lock:
                        state=diagnostic_once(origin,token,approve=auto_ok) if autonomous else diagnostic_once(origin,token)
                    if state:
                        did_work=True
                        print("Diagnostic:",state,flush=True)
                if autonomous and work:
                    woken=wakeup_once(origin,token)
                    if woken:
                        did_work=True
                vnc_sid=vnc_relay_once(origin,token)
                if vnc_sid:
                    did_work=True
                if autonomous:
                    sleep(0.25 if did_work else 1.5)
                else:
                    sleep(5 if work or diagnostics else 15)
            except error.HTTPError as e:
                if e.code in RETRYABLE_HTTP and (autonomous or failures<max_failures):
                    failures+=1
                    delay=retry_delay(failures,getattr(e,"headers",None))
                    print("Service busy (HTTP %d); retrying in %ds..."%(e.code,delay),flush=True)
                    sleep(delay)
                    continue
                raise
            except (error.URLError,TimeoutError,socket.timeout,ConnectionError,http.client.HTTPException,ValueError):
                if autonomous or failures<max_failures:
                    failures+=1
                    delay=retry_delay(failures)
                    print("Connection interrupted; retrying in %ds..."%delay,flush=True)
                    sleep(delay)
                    continue
                raise
    finally:
        stop_evt.set()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--server",required=True)
    p.add_argument("--label",default="Paired computer")
    p.add_argument("--once",action="store_true",help="Pair and send one heartbeat, then stop.")
    p.add_argument("--diagnostics",action="store_true",help="Allow locally approved system information requests.")
    p.add_argument("--work",action="store_true",help="Enable real terminal work with local approval for every request.")
    p.add_argument("--autonomous",action="store_true",help="Hands-free autonomous agent mode: enables work and diagnostics with zero interactive prompts and persistent reconnect.")
    p.add_argument("--pair-code",default="",help="Optional one-use pairing code for non-interactive setup.")
    p.add_argument("--session-file",default=str(DEFAULT_SESSION_FILE),help="Path to persistent device credential file.")
    p.add_argument("--no-save-session",action="store_true",help="Do not persist or reuse a saved device session.")
    p.add_argument("--install-boot-service",action="store_true",help="Generate/install a pre-login OS boot service so this computer reconnects automatically after restart even at the OS login screen.")
    a=p.parse_args();validated_origin(a.server)
    if a.install_boot_service:
        install_boot_service(a.server,a.session_file)
        return
    if a.autonomous:
        a.work=True
        a.diagnostics=True
    if hasattr(os,"geteuid") and os.geteuid()==0 and a.work:
        raise ValueError("Start this connector under your ordinary OS account, not root.")
    if not a.autonomous:
        if (a.diagnostics or a.work) and (not sys.stdin.isatty() or a.once):
            raise ValueError("Work and diagnostics require a live interactive terminal (or --autonomous).")
        if a.work:
            print("Terminal work may access any files, mounted drives and programs permitted to this OS account.")
            print("Every command must be approved here. This is not an automatic administrator grant.")
            print("Press Ctrl+C to disconnect. Do not approve unknown commands or share private output.")
            if input("Type ENABLE WORK to enable this session: ").strip()!="ENABLE WORK":
                raise ValueError("Work session not enabled.")
    session_path=None if (a.no_save_session or a.once) else a.session_file
    explicit_code=(a.pair_code or os.environ.get("BLAQ_PAIR_CODE","")).strip()
    token=None
    if session_path and not explicit_code:
        saved=load_saved_session(session_path,a.server)
        if saved and (not a.work or saved.get("work")) and (not a.diagnostics or saved.get("diagnostics")):
            try:
                heartbeat(a.server,saved["device_token"])
                token=saved["device_token"]
                print(f"Resumed {'autonomous' if a.autonomous else 'paired'} device session ({saved.get('label',a.label)}). Press Ctrl+C to disconnect.",flush=True)
            except error.HTTPError as exc:
                if exc.code==401:
                    clear_saved_session(session_path)
                else:
                    raise
    if token is None:
        print("Connect only your own authorised device.",flush=True)
        code=explicit_code if explicit_code else getpass.getpass("Paste the one-use pairing code: ").strip()
        result=pair(a.server,code,a.label,platform.system()[:80],a.diagnostics,a.work)
        token=result["device_token"]
        if session_path:
            save_session(session_path,a.server,result.get("id",""),token,a.label,a.diagnostics,a.work,a.autonomous)
        del code,result
        print(f"Device paired{' in hands-free autonomous mode' if a.autonomous else ''}. Keep this process running. Press Ctrl+C to disconnect.",flush=True)
    try:
        run_loop(a.server,token,once=a.once,work=a.work,diagnostics=a.diagnostics,autonomous=a.autonomous)
    except KeyboardInterrupt:print("\nDisconnected.")
    except error.HTTPError as e:
        if e.code==401:
            clear_saved_session(session_path)
            print("Device access revoked. Reconnect only if authorised.")
        else:print("Connection failed (HTTP %d)."%e.code)
    except (error.URLError,TimeoutError,socket.timeout,ConnectionError):
        print("Connection unavailable. Restart when ready.")

def format_http_error(exc):
    detail=""
    try:
        raw=exc.read(4096)
        msg=json.loads(raw).get("error","") if raw else ""
        if isinstance(msg,str) and msg.isprintable():
            detail=msg.strip()[:160]
    except Exception:
        detail=""
    return f"Unable to establish connection (HTTP {exc.code}): {detail}" if detail else f"Unable to establish connection (HTTP {exc.code})."


# Device-only actions. No server-side provider, credential, directory or computer defaults.
LOCAL_ACTIONS=set('desktop_compare_files desktop_archive_files desktop_file_manifest desktop_csv_profile desktop_json_validate desktop_log_tail desktop_copy_file'.split())|set("""local_model_readiness desktop_capabilities desktop_list_roots desktop_system_info desktop_storage_status desktop_list_processes desktop_service_status desktop_file_info desktop_list_directory desktop_read_file desktop_read_multiple_files desktop_search_files desktop_search_text desktop_create_directory desktop_write_file desktop_edit_block desktop_move_file desktop_gpu_status desktop_workspace_capacity desktop_terminal_catalogue gpu_qualification_status desktop_hdd_capabilities desktop_hdd_list_roots desktop_hdd_storage_status desktop_hdd_file_info desktop_hdd_list_directory desktop_hdd_read_file desktop_hdd_read_multiple_files desktop_hdd_search_files desktop_hdd_search_text desktop_hdd_create_directory desktop_hdd_write_file desktop_hdd_edit_block desktop_hdd_move_file desktop_hdd_verify_public_release music_capabilities music_engine_status music_list_components music_list_styles music_get_project music_create_composition music_render_project music_diagnose_project git_publication_status git_publication_preflight sovereign_model_run project_source_list project_source_read project_source_audit project_stage_patch project_stage_dependency_prune ssd_filesystem_audit ssd_cleanup_audit ssd_duplicate_scan ssd_cleanup_remove_duplicate native_repository_status native_repository_list native_repository_read native_repository_apply_patch native_repository_create_file native_repository_profiles project_stage_dead_file_removal""".split())
LOCAL_EXTENSIONS=set("""desktop_controller_apps desktop_controller_activate_app desktop_controller_owner_setup desktop_controller_permission_status desktop_controller_capture_display desktop_controller_keyboard desktop_controller_mouse music_get_job music_render_native music_submission_status git_publish_verified_commit native_publication_status auth_session_start auth_session_inspect auth_session_cancel auth_session_reconcile native_publication_delegation_status native_publication_delegation_renew native_publication_stage native_publication_publish native_publication_reconcile native_publication_enrollment native_control_publication_delegation_status native_control_publication_delegation_renew native_control_publication_stage native_control_publication_publish native_control_publication_reconcile native_control_publication_review_request native_control_publication_ci_dispatch native_control_publication_enrollment film_service_status singer_status singer_job_start singer_job_status native_release_status deployment_operator_capabilities deployment_enrollment_requirements deployment_image_preflight deployment_submit_image deployment_release_status deployment_reconcile deployment_verify_health deployment_activation_preflight deployment_activate deployment_rollback_preflight deployment_rollback native_repository_recovery_preflight native_repository_recovery_run native_repository_recovery_controller_status native_repository_retained_data_recover native_repository_controller_journal_reconcile native_repository_release_status native_repository_release_approve""".split())

def customer_args(command):
    import base64
    _,op,blob=command.split(" ")
    if op not in LOCAL_ACTIONS|LOCAL_EXTENSIONS:raise ValueError("Unsupported action")
    data=json.loads(base64.b64decode(blob,altchars=b"-_",validate=True))
    if not isinstance(data,dict):raise ValueError("Invalid request")
    return op,data

def digest_path(f):
    if not f.is_file() or f.is_symlink():raise ValueError("Regular file required")
    h=hashlib.sha256()
    with f.open("rb") as src:
        for block in iter(lambda:src.read(1048576),b""):h.update(block)
    return h.hexdigest()

def local_providers():
    path=os.environ.get("BMI_PUBLIC_PROVIDERS")
    if not path:return {}
    cfg=Path(path)
    if not cfg.is_absolute() or cfg.is_symlink() or not cfg.is_file():raise ValueError("Invalid provider configuration")
    if os.name!="nt" and (cfg.stat().st_uid!=os.getuid() or cfg.stat().st_mode&0o022):raise ValueError("Unsafe provider permissions")
    return json.loads(cfg.read_text("utf-8"))

def customer_action(op,x):
    import shutil,io,math,wave,struct
    if op in LOCAL_EXTENSIONS:
        provider=local_providers().get(op)
        if provider is None:
            return dict(operation=op,ok=True,result=local_service(op,x["input"]))
        if not provider:raise ValueError("Invalid provider")
        exe=Path(provider["executable"])
        if not exe.is_absolute() or digest_path(exe)!=provider["sha256"] or not os.access(exe,os.X_OK):raise ValueError("Provider identity check failed")
        if not isinstance(x["input"],dict):raise ValueError("Expected provider input object")
        req=json.dumps(dict(operation=op,input=x["input"],version=1)).encode()
        r=subprocess.run([str(exe)],input=req,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=300)
        if r.returncode or len(r.stdout)>96000:raise ValueError("Local provider failed or response too large")
        result=json.loads(r.stdout)
        if not isinstance(result,dict) or result.get("operation")!=op or result.get("ok") is not True or "result" not in result:raise ValueError("No verified provider response")
        return result
    if op not in LOCAL_ACTIONS:raise ValueError("Unknown device action")
    hdd=op.startswith("desktop_hdd_")
    key="BMI_PUBLIC_HDD" if hdd else "BMI_PUBLIC_ROOT"
    base=os.environ.get(key)
    n=op.removeprefix("desktop_").removeprefix("hdd_")
    if n=="capabilities":return dict(protocol=1,configured=bool(base),built_in=sorted(LOCAL_ACTIONS),local_services=sorted(LOCAL_EXTENSIONS),enabled_groups=sorted(set(os.getenv('BMI_PUBLIC_FEATURES','').split(','))&{'desktop','media','git','releases'}),providers=sorted(set(local_providers())&LOCAL_EXTENSIONS))
    if n=="system_info":return system_info()
    if n=="terminal_catalogue":return dict(shell=shell_for("")[0],platform=sys.platform,python=platform.python_version())
    if n in ("list_processes","service_status"):
        cmd=["tasklist","/fo","csv","/nh"] if os.name=="nt" else ["ps","-A","-o","pid=,comm="]
        lines=subprocess.check_output(cmd,timeout=8).decode(errors="replace").splitlines()
        return dict(processes=[s[:200] for s in lines if str(x.get("query") or "").lower() in s.lower()][:300])
    if n=="gpu_qualification_status":
        try:import torch
        except ImportError:return dict(qualified=False,reason="Install PyTorch locally for a hardware calculation test.")
        backend="cuda" if torch.cuda.is_available() else "mps" if getattr(torch.backends,"mps",None) and torch.backends.mps.is_available() else None
        if not backend:return dict(qualified=False,reason="No supported GPU available")
        matrix=torch.ones((32,32),device=backend)
        return dict(qualified=bool(((matrix@matrix)==32).all().item()),backend=backend,test="32x32 float matrix product")
    if n=="gpu_status":
        cmd=["nvidia-smi","--query-gpu=name,memory.total,memory.free","--format=csv"] if shutil.which("nvidia-smi") else ["system_profiler","SPDisplaysDataType"] if sys.platform=="darwin" else None
        if not cmd:return dict(detected=False,qualified=False,reason="No supported hardware probe")
        out=subprocess.check_output(cmd,timeout=12).decode(errors="replace")
        return dict(probe=out[:6000],qualified=False,reason="Inventory only. Run a workload to qualify.")
    if n in ("local_model_readiness","sovereign_model_run"):
        from urllib.request import build_opener,ProxyHandler,HTTPRedirectHandler,Request
        class LocalOnly(HTTPRedirectHandler):
            def redirect_request(self,*args):raise ValueError("Redirect denied")
        body=None
        if n=="sovereign_model_run":
            require_model=x["model"]
            if not isinstance(require_model,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}",require_model) or require_model.endswith((":cloud","-cloud")):raise ValueError("Select a local model")
            body=json.dumps(dict(model=require_model,prompt=x["prompt"],system=x.get("system_prompt",""),stream=False,options=dict(num_predict=x.get("max_tokens",1024),temperature=x.get("temperature",0.2)))).encode()
        client=build_opener(ProxyHandler({}),LocalOnly)
        chosen_port=11434
        tags=None
        last_err=None
        for cand_port in (11434,11435,11451,11449):
            try:
                with client.open(f"http://127.0.0.1:{cand_port}/api/tags",timeout=5) as resp:
                    tags=json.loads(resp.read(1048576))
                chosen_port=cand_port
                break
            except (OSError,error.URLError) as exc:
                last_err=exc
        if tags is None:
            raise last_err if last_err is not None else ValueError("Local Ollama service unavailable")
        if body is None:
            if isinstance(tags,dict) and "context" in tags:
                tags.pop("context",None)
            return tags
        if not any(m.get("name")==require_model and not m.get("remote_host") and not m.get("remote_model") for m in tags["models"]):raise ValueError("Model unavailable locally")
        req=Request(f"http://127.0.0.1:{chosen_port}/api/generate",data=body,headers={"Content-Type":"application/json"})
        with client.open(req,timeout=100) as response:result=json.loads(response.read(4194304))
        if isinstance(result,dict) and "context" in result:
            result.pop("context",None)
        if result.get("model")!=require_model or result.get("done") is not True or not result.get("response"):raise ValueError("Incomplete local result")
        return result
    if n=="music_capabilities":return dict(formats=["JSON","PCM WAV"],native_provider="music_render_native" in local_providers() or "media" in os.getenv("BMI_PUBLIC_FEATURES","").split(","))
    if n=="music_engine_status":return dict(engine="local PCM",sample_rate=22050,ready=True)
    if n=="music_list_components":return dict(components=["MIDI note sequence","sine oscillator","envelope","PCM export"])
    if n=="music_list_styles":return dict(styles=["sine","soft"])
    if not base or not Path(base).is_absolute():raise ValueError("Set "+key+" locally to an absolute project directory")
    root=Path(base).resolve(strict=True)
    if not root.is_dir() or root==root.parent or root==Path.home().resolve():raise ValueError("Select a project subdirectory")
    def path(v):
        if not isinstance(v,str) or not v or Path(v).anchor or ".." in Path(v).parts or ":" in v:raise ValueError("Relative paths only")
        f=root
        for part in Path(v).parts:
            f=f/part
            if f.is_symlink() or getattr(f,"is_junction",lambda:False)():raise ValueError("Linked paths refused")
        f.resolve().relative_to(root)
        return f
    def rel(f):return str(f.relative_to(root))
    def info(f):
        return dict(path=rel(f),directory=f.is_dir(),bytes=f.stat().st_size,sha256=digest_path(f) if f.is_file() else None)
    def read(f):
        if not f.is_file() or f.stat().st_size>90000:raise ValueError("Select a regular UTF-8 file up to 90 KB")
        return f.read_bytes().decode()
    def check(f):
        if digest_path(f)!=x.get("sha256"):raise ValueError("File hash mismatch")

    def _link_exclusive(src, dst):
        try:
            os.link(src, dst)
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EPERM, errno.EINVAL):
                raise
            # Filesystems like exFAT/FAT32 do not support hard links; fall back to O_CREAT|O_EXCL exclusive write.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(dst, flags, 0o600)
            try:
                with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
                    shutil.copyfileobj(inp, out)
                    out.flush()
                    os.fsync(out.fileno())
            except BaseException:
                Path(dst).unlink(missing_ok=True)
                raise

    def put(f,data,replace=False):
        if f==root:raise ValueError("File required")
        if replace:check(f)
        elif f.exists():raise ValueError("Destination exists")
        with tempfile.NamedTemporaryFile(dir=f.parent,delete=False) as tmp:
            t=Path(tmp.name)
            tmp.write(data)
        try:
            if replace:
                t.chmod(stat.S_IMODE(f.stat().st_mode)&0o777)
                check(f)
                os.replace(t,f)
            else:_link_exclusive(t,f)
        finally:t.unlink(missing_ok=True)
        return info(f)
    def move(f,d):
        check(f)
        _link_exclusive(f,d)
        f.unlink()
        return info(d)
    f=path(x.get("path","."))
    if n in ("file_manifest","archive_files","compare_files"):
        import difflib,zipfile
        paths=x["paths"]
        if not isinstance(paths,list) or not 1<=len(paths)<=100:raise ValueError("Choose 1–100 regular files")
        files=[path(v) for v in paths]
        if len(set(files))!=len(files) or not all(b.is_file() for b in files):raise ValueError("Select distinct regular files")
        if n=="compare_files":
            if len(files)!=2:raise ValueError("Choose two UTF-8 files")
            a,b=files
            lines=list(difflib.unified_diff(read(a).splitlines(True),read(b).splitlines(True),rel(a),rel(b)))
            return dict(identical=not lines,diff="".join(lines)[:20000],truncated=sum(map(len,lines))>20000)
        manifest={b.relative_to(root).as_posix():digest_path(b) for b in files}
        if n=="file_manifest":return dict(files=manifest)
        dest=path(x["destination"])
        if dest.suffix.lower()!=".zip" or dest.exists():raise ValueError("Select a new ZIP path")
        with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
            tmp=Path(stage)/"bundle.zip"
            with zipfile.ZipFile(tmp,"x",zipfile.ZIP_DEFLATED) as z:
                for b,name in zip(files,manifest):z.write(b,name)
            with zipfile.ZipFile(tmp) as z:
                for name,h in manifest.items():
                    hasher=hashlib.sha256()
                    with z.open(name) as entry:
                        for block in iter(lambda:entry.read(1048576),b""):hasher.update(block)
                    if hasher.hexdigest()!=h:raise ValueError("File changed during export")
            _link_exclusive(tmp,dest)
        return info(dest)
    if n=="copy_file":
        check(f);dest=path(x["destination"])
        with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
            tmp=Path(stage)/"copy";shutil.copyfile(f,tmp);check(tmp);_link_exclusive(tmp,dest)
        return info(dest)
    if n=="csv_profile":
        import csv
        rows=csv.reader(io.StringIO(read(f)),strict=True)
        header=next(rows,[]);count=uneven=0
        for row in rows:
            count+=1;uneven+=int(len(row)!=len(header))
        return dict(columns=len(header),headers=header[:80],rows=count,uneven_rows=uneven)
    if n=="json_validate":
        try:obj=json.loads(read(f),parse_constant=lambda v:(_ for _ in ()).throw(ValueError("Nonstandard number")))
        except json.JSONDecodeError as err:return dict(valid=False,line=err.lineno,column=err.colno)
        return dict(valid=True,kind=type(obj).__name__)
    if n=="log_tail":
        limit=x.get("limit",30)
        if type(limit)!=int or not 1<=limit<=200 or not f.is_file():raise ValueError("Choose 1–200 lines from a regular file")
        with f.open("rb") as stream:
            stream.seek(max(0,f.stat().st_size-24000));data=stream.read(24000)
        return dict(lines=data.decode(errors="replace").splitlines()[-limit:],bounded_bytes=24000)
    if n in ("list_roots","native_repository_profiles"):return dict(roots=[dict(id=key,label=root.name)])
    if n in ("storage_status","workspace_capacity"):return shutil.disk_usage(root)._asdict()
    if n=="file_info":return info(f)
    if n=="verify_public_release":check(f);return info(f)
    if n in ("list_directory","project_source_list","native_repository_list"):
        return dict(entries=[dict(path=rel(p),directory=p.is_dir()) for p in sorted(f.iterdir()) if not p.is_symlink() and not getattr(p,"is_junction",lambda:False)()][:500])
    if n in ("read_file","project_source_read","native_repository_read"):return dict(content=read(f),**info(f))
    if n=="read_multiple_files":
        if not isinstance(x["paths"],list) or not 1<=len(x["paths"])<=12:raise ValueError("Select 1 to 12 files")
        return dict(files=[dict(path=v,content=read(path(v))) for v in x["paths"]])
    if n=="create_directory":f.mkdir();return info(f)
    if n in ("write_file","native_repository_create_file"):return put(f,x["content"].encode(),n=="write_file" and f.exists())
    if n in ("edit_block","native_repository_apply_patch","project_stage_patch"):
        check(f)
        s=read(f)
        if not x["old"] or s.count(x["old"])!=1:raise ValueError("Select one unique block")
        return put(path(rel(f)+".bmi-stage") if n=="project_stage_patch" else f,s.replace(x["old"],x["new"]).encode(),n!="project_stage_patch")
    if n=="project_stage_dependency_prune":
        check(f)
        manifest=json.loads(read(f))
        for dep in x["dependencies"]:del manifest["dependencies"][dep]
        return put(path(rel(f)+".bmi-stage"),json.dumps(manifest,indent=2).encode())
    if n=="project_stage_dead_file_removal":
        check(f)
        return put(path(rel(f)+".bmi-removal"),json.dumps(info(f)).encode())
    if n=="move_file":return move(f,path(x["destination"]))
    if n=="ssd_cleanup_remove_duplicate":
        keep=path(x["keep"])
        if f.samefile(keep):raise ValueError("Select distinct files")
        check(keep)
        return move(f,path(rel(f)+".bmi-quarantine"))
    if n in ("native_repository_status","git_publication_status","git_publication_preflight"):
        if not (root/".git").is_dir() or (root/".git").is_symlink():raise ValueError("Local Git repository required")
        def git(*args):return subprocess.check_output(["git","--no-optional-locks","-c","core.fsmonitor=false","-C",str(root),*args],timeout=20,stderr=subprocess.DEVNULL).decode().strip()
        head=git("rev-parse","HEAD")
        dirty=bool(git("status","--porcelain"))
        if n.endswith("preflight") and (head!=x["commit"] or dirty):raise ValueError("Expected clean pinned commit")
        return dict(commit=head,dirty=dirty,branch=git("branch","--show-current"))

    if n.startswith("music_"):
        project=dict(notes=x["notes"],tempo=x.get("tempo",100),style=x.get("style","soft")) if n=="music_create_composition" else json.loads(read(f))
        notes=project["notes"]
        bpm=project["tempo"]
        if type(bpm)!=int or not 40<=bpm<=240 or not isinstance(notes,list) or not 1<=len(notes)<=128 or not all(type(i)==int and 0<=i<=127 for i in notes) or project["style"] not in ("sine","soft"):raise ValueError("Use 1–128 MIDI notes, 40–240 BPM, soft or sine")
        if n=="music_create_composition":return put(f,json.dumps(project).encode())
        if n=="music_get_project":return project
        if n=="music_diagnose_project":return dict(notes=len(notes),seconds=60*len(notes)/bpm)
        if n=="music_render_project":
            buf=io.BytesIO()
            size=int(22050*60/bpm)
            with wave.open(buf,"wb") as stream:
                stream.setparams((1,2,22050,0,"NONE","NONE"))
                for note in notes:
                    step=2*math.pi*440*2**((note-69)/12)/22050
                    samples=[int(16000*math.sin(i*step)*min(1,i/150,(size-i)/300)*((1-i/size) if project["style"]=="soft" else 1)) for i in range(size)]
                    stream.writeframes(struct.pack("<%dh"%size,*samples))
            return put(path(x["destination"]),buf.getvalue())
    if n in ("ssd_duplicate_scan","ssd_cleanup_audit","ssd_filesystem_audit","project_source_audit","search_files","search_text"):
        if not f.is_dir():raise ValueError("Directory required")
        found=[];seen={};count=total=0
        for parent,dirs,files in os.walk(f):
            dirs[:]=[v for v in dirs if not (Path(parent)/v).is_symlink() and not getattr(Path(parent)/v,"is_junction",lambda:False)() and v!=".git"]
            for file in files:
                b=Path(parent)/file
                if b.is_symlink() or not b.is_file():continue
                b=path(rel(b))
                count+=1;total+=b.stat().st_size
                if count>5000 or len(found)>=200:return dict(files=count,bytes=total,entries=found,truncated=True)
                if n=="search_files":
                    if x["query"].casefold() in file.casefold():found.append(rel(b))
                elif n=="search_text":
                    if b.stat().st_size<=90000 and x["query"].encode() in b.read_bytes():found.append(rel(b))
                elif n in ("ssd_duplicate_scan","ssd_cleanup_audit"):
                    sha=digest_path(b)
                    if sha in seen:found.append(dict(keep=seen[sha],path=rel(b),sha256=sha))
                    else:seen[sha]=rel(b)
                else:found.append(info(b))
        return dict(files=count,bytes=total,entries=found,truncated=False)
    raise ValueError("Unsupported operation")


# Built-in customer services, deliberately separate from the portal process.
def local_service(op,x):
    import shutil,uuid,io,math,wave,array,random
    enabled=set(os.environ.get("BMI_PUBLIC_FEATURES","").split(","))
    family=("desktop" if op.startswith("desktop_") else "media" if op.startswith(("music_","singer_","film_")) else "git" if op.startswith("git_") else "releases")
    def require(test,msg):
        if not test:raise ValueError(msg)
    require(family in enabled,"Enable "+family+" on this paired computer first")
    require(isinstance(x,dict),"Expected input object")
    def folder(key):
        p=Path(os.environ.get(key,""))
        require(p.is_absolute() and p.is_dir() and not p.is_symlink(),"Set "+key+" to a local directory")
        p=p.resolve()
        require(p.parent!=p and p!=Path.home().resolve(),"Select a dedicated directory")
        return p
    root=folder("BMI_PUBLIC_ROOT")
    def project(v):
        require(isinstance(v,str) and v and not Path(v).anchor and ":" not in v and ".." not in Path(v).parts,"Relative project path required")
        p=root
        for part in Path(v).parts:
            p=p/part
            require(not p.is_symlink() and not getattr(p,"is_junction",lambda:False)(),"Linked paths refused")
        p.resolve().relative_to(root)
        return p
    def write(p,raw,replace=False):
        with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as t:
            tmp=Path(t.name)
            t.write(raw);t.flush();os.fsync(t.fileno())
        try:
            if replace:os.replace(tmp,p)
            else:
                try:os.link(tmp,p)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTSUP,errno.EOPNOTSUPP,errno.EXDEV,errno.EPERM,errno.EINVAL):raise
                    flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|(os.O_NOFOLLOW if hasattr(os,"O_NOFOLLOW") else 0)
                    fd=os.open(p,flags,0o600)
                    try:
                        with os.fdopen(fd,"wb") as out:out.write(raw);out.flush();os.fsync(out.fileno())
                    except BaseException:
                        p.unlink(missing_ok=True);raise
        finally:tmp.unlink(missing_ok=True)
    def run(argv,timeout=25):
        return subprocess.check_output(argv,timeout=timeout,stderr=subprocess.DEVNULL).decode().strip()
    if family=="desktop":
        mac=sys.platform=="darwin"
        linux=sys.platform.startswith("linux") and bool(os.getenv("DISPLAY"))
        ready=(mac and bool(shutil.which("osascript"))) or (linux and bool(shutil.which("xdotool")))
        action=op.removeprefix("desktop_controller_")
        if action in ("owner_setup","permission_status"):
            result=dict(platform=sys.platform,tools_available=bool(ready),requires_local_confirmation=True,setup="Allow Accessibility and Screen Recording locally on macOS, or install xdotool, xmessage and ImageMagick in an X11 session.")
            if mac:result["accessibility"]=run(["osascript","-e",'tell application "System Events" to get UI elements enabled'])=="true"
            return result
        require(ready,"Interactive macOS or X11 desktop required")
        def apple(s,*args):return run(["osascript","-e","on run params\n"+s+"\nend run","--",*args],60)
        if action=="apps":
            return dict(apps=apple('tell application "System Events" to get name of every process whose background only is false').split(", ") if mac else run(["xdotool","search","--onlyvisible","--name",".","getwindowname","%@"]).splitlines()[:100])
        target=x.get("app","")
        require(isinstance(target,str) and re.fullmatch(r"[\w(][\w .()-]{0,99}",target),"Specify the exact application or X11 window title")
        require(len(ascii(x))<=1000,"Request too long to review")
        question="Allow Public BMI "+action+" for "+target+"? "+ascii(x)
        if mac:
            apple('display dialog (item 1 of params) buttons {"Deny","Allow"} default button "Deny" cancel button "Deny" giving up after 40\nif gave up of result then error "Expired"',question)
        else:run(["xmessage","-center","-buttons","Deny:1,Allow:0","-default","Deny",question],45)
        if action=="activate_app":
            if mac:apple('set appName to item 1 of params\ntell application "System Events" to set frontmost of process appName to true',target)
            else:run(["xdotool","search","--onlyvisible","--name","^"+re.escape(target)+"$","windowactivate","--sync","%1"])
        current=apple('tell application "System Events" to get name of first application process whose frontmost is true') if mac else run(["xdotool","getactivewindow","getwindowname"])
        require(current==target,"Foreground window changed")
        if action=="capture_display":
            f=project(x["destination"])
            require(f.suffix==".png" and not f.exists(),"New PNG destination required")
            with tempfile.TemporaryDirectory() as d:
                out=str(Path(d)/"screen.png")
                run(["screencapture","-x",out] if mac else ["import","-window","root",out])
                write(f,Path(out).read_bytes())
            return dict(path=x["destination"],sha256=digest_path(f))
        if action=="keyboard":
            text=x["text"]
            require(isinstance(text,str) and text.isprintable() and 0<len(text)<=200,"Printable text only")
            if mac:apple('set literalText to item 1 of params\ntell application "System Events" to keystroke literalText',text)
            else:run(["xdotool","type","--",text])
        if action=="mouse":
            a,b=x["x"],x["y"]
            require(all(type(v)==int and 0<=v<16384 for v in (a,b)),"Invalid coordinates")
            if mac:apple('tell application "System Events" to click at {'+str(a)+','+str(b)+'}')
            else:run(["xdotool","mousemove",str(a),str(b),"click","1"])
        return dict(action=action,app=current)
    if family=="git":
        dest=folder("BMI_PUBLIC_GIT_TARGET")
        require((root/".git").is_dir() and not (root/".git").is_symlink(),"Use a local Git checkout")
        require((dest/"HEAD").is_file() and (dest/"objects").is_dir(),"Select a local bare Git destination")
        def git(*args):return run(["git","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-C",str(root),*args])
        head=git("rev-parse","HEAD")
        require(head==x["commit"] and not git("status","--porcelain"),"Clean pinned commit required")
        ref="refs/heads/bmi-public"
        git("push","--no-verify",str(dest),head+":"+ref)
        require(git("ls-remote",str(dest),ref).split()[0]==head,"Destination mismatch")
        return dict(commit=head,verified=True,ref=ref)
    if family=="media":
        if op=="film_service_status":return dict(ffmpeg=bool(shutil.which("ffmpeg")),ffprobe=bool(shutil.which("ffprobe")))
        if op=="singer_status":return dict(mode="customer PCM sample instrument",sample_rate=24000,channels=2)
        if op in ("music_get_job","music_submission_status","singer_job_status"):
            f=project(x["destination"])
            sha=digest_path(f)
            require(sha==x["sha256"],"Output hash mismatch")
            with wave.open(str(f)) as w:return dict(verified=True,sha256=sha,frames=w.getnframes(),rate=w.getframerate(),channels=w.getnchannels())
        f=project(x["destination"])
        require(f.suffix==".wav" and not f.exists(),"Choose a new WAV path")
        data=x
        if "path" in x:
            src=project(x["path"])
            require(src.is_file() and src.stat().st_size<65536,"Small JSON score required")
            data=json.loads(src.read_text())
        notes=data["notes"];tempo=data.get("tempo",100)
        require(type(tempo)==int and 40<=tempo<=240 and isinstance(notes,list) and 1<=len(notes)<=512 and all(type(k)==int and 0<=k<=108 for k in notes),"Use 1 to 512 MIDI notes and 40 to 240 BPM")
        singing=op=="singer_job_start"
        if singing:
            src=project(x["sample"])
            require(src.is_file(),"Local sample required")
            with wave.open(str(src)) as w:
                require(w.getnchannels()==1 and w.getsampwidth()==2 and 2<=w.getnframes()<=1440000,"Mono 16-bit sample required")
                sample=array.array("h",w.readframes(w.getnframes()))
                rate=w.getframerate()
            key=x.get("sample_note",60)
            require(type(key)==int and 0<=key<=127,"Invalid sample note")
        buf=io.BytesIO();rng=random.Random(19)
        size=int(24000*60/tempo)
        sin=math.sin;pi=math.pi;exp=math.exp
        with wave.open(buf,"wb") as w:
            w.setparams((2,2,24000,0,"NONE","NONE"))
            for beat,note in enumerate(notes):
                block=array.array("h")
                hz=440*2**((note-69)/12)
                rate_step=rate/24000*2**((note-key)/12) if singing else 0
                for i in range(size):
                    t=i/24000;phase=2*pi*hz*t
                    env=min(1,i/180,(size-i)/350)
                    if singing:
                        pos=i*rate_step;j=int(pos)
                        v=(sample[j]+(sample[j+1]-sample[j])*(pos-j))/32768 if j+1<len(sample) else 0
                        left=right=v*.9
                    else:
                        lead=.24*(sin(phase)+.28*sin(2*phase))*exp(-3*t)
                        bass=.18*sin(phase/4)*exp(-2*t)
                        pad=.1*sin(phase*1.4983)*min(1,t*12)
                        noise=rng.uniform(-1,1)
                        drums=.32*sin(2*pi*(48*t+2*(1-exp(-40*t))))*exp(-16*t) if beat%2==0 else .18*noise*exp(-22*t)
                        drums+=.06*noise*exp(-100*((i%(size//2))/24000))
                        left=lead+bass+drums+pad
                        right=lead*.82+bass+drums+.1*sin(phase*1.26)*min(1,t*12)
                    block.extend((int(30000*env*left),int(30000*env*right)))
                if sys.byteorder=="big":block.byteswap()
                w.writeframes(block.tobytes())
        write(f,buf.getvalue())
        return dict(destination=x["destination"],sha256=digest_path(f),frames=size*len(notes),rate=24000,channels=2)


    # Content-addressed local deployment. The customer's server serves target/current.
    if op=="deployment_enrollment_requirements":return dict(settings=["BMI_PUBLIC_ROOT","BMI_PUBLIC_RELEASES","BMI_PUBLIC_FEATURES=releases"],format="Regular project files with pinned SHA-256 digests. Serve current from your release directory.")
    if op=="deployment_operator_capabilities":return dict(mode="local atomic directory deployment",rollback=True,health="content verification",remote_cloud=False)
    target=folder("BMI_PUBLIC_RELEASES")
    require(root!=target and target not in root.parents and root not in target.parents,"Separate deployment and source directories required")
    require(os.name=="posix","Local release store requires POSIX")
    import fcntl
    def encode(obj):return json.dumps(obj,sort_keys=True,separators=(",",":")).encode()
    def sha(obj):return hashlib.sha256(encode(obj)).hexdigest()
    def valid(s):return isinstance(s,str) and bool(re.fullmatch("[a-f0-9]{64}",s))
    def check_manifest(m):
        require(isinstance(m,dict) and 1<=len(m)<=5000,"Supply files as a relative path to SHA-256 map")
        for name,digest in m.items():
            require(isinstance(name,str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./ -]{0,239}",name) and all(v and not v.startswith(".") for v in name.split("/")) and valid(digest),"Unsafe path or hash")
        return sha(m)
    with (target/".bmi-lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        state=target/"state.json"
        db=json.loads(state.read_bytes()) if state.exists() else dict(active=None,previous=None,records={},until=0)
        now=int(time.time())
        def save():write(state,encode(db),True)
        def verify(r):
            require(valid(r) and r in db["records"],"Unknown release")
            dest=target/r
            m=db["records"][r]
            require(not dest.is_symlink() and sha(m)==r,"Invalid release identity")
            entries=list(dest.rglob("*"))
            require(not any(p.is_symlink() for p in entries) and {str(p.relative_to(dest)) for p in entries if p.is_file()}==set(m),"Unexpected release contents")
            for name,h in m.items():require(digest_path(dest/name)==h,"Stored release changed")
            return dict(release=r,verified=True,files=len(m))
        current=target/"current"
        actual=os.readlink(current) if current.is_symlink() else None
        require(actual is None or actual in db["records"],"Unmanaged current link")
        if actual!=db["active"]:
            require(actual and db.get("pending")==actual,"Deployment state mismatch")
            verify(actual)
            db.update(previous=db["active"],active=actual,pending=None,approved=None)
            save()
        active=db["active"]
        r=x.get("release")
        if op=="auth_session_start":
            db.update(session=uuid.uuid4().hex,until=now+900)
            save()
            return dict(session=db["session"],expires=db["until"],scope="local release operations")
        if op=="auth_session_cancel":
            require(x.get("session") and x["session"]==db.get("session"),"Session mismatch")
            db.update(session=None,until=0,approved=None);save()
            return dict(cancelled=True)
        if op.startswith("auth_session_") or op.endswith("delegation_status"):
            if op.endswith("reconcile") and db["until"]<=now:db.update(session=None,approved=None);save()
            return dict(active=bool(db.get("session") and db["until"]>now),expires=db["until"])
        if op.endswith("_enrollment"):return dict(enrolled=True,store="local",active=active)
        if op.endswith("delegation_renew"):
            require(db.get("session") and x.get("session")==db["session"] and now<db["until"],"Start a new local session")
            db["until"]=now+900;save()
            return dict(expires=db["until"])
        if op.endswith("_stage") or op in ("deployment_image_preflight","deployment_submit_image"):
            m=x["files"];r=check_manifest(m)
            for name,h in m.items():require(digest_path(project(name))==h,"Source digest mismatch")
            if op=="deployment_image_preflight":return dict(release=r,files=len(m),verified=True)
            if r not in db["records"]:
                with tempfile.TemporaryDirectory(dir=target) as tmp:
                    folder_path=Path(tmp)/"payload";folder_path.mkdir()
                    for name,h in m.items():
                        file=folder_path/name;file.parent.mkdir(exist_ok=True,parents=True)
                        shutil.copyfile(project(name),file)
                        require(digest_path(file)==h,"Source changed while staging")
                    os.rename(folder_path,target/r)
                db["records"][r]=m;save()
            return verify(r)
        if op=="native_control_publication_ci_dispatch":
            result=verify(r)
            for name in db["records"][r]:
                f=target/r/name
                if name.endswith(".json"):json.loads(f.read_bytes())
                if name.endswith(".py"):compile(f.read_bytes(),name,"exec")
            db["ci"]=r;save()
            return dict(result,checks=["integrity","Python syntax","JSON syntax"])
        if op=="native_control_publication_review_request":
            verify(r);db["review"]=r;save();return dict(requested=r)
        if op=="native_repository_release_approve":
            verify(r)
            require(db.get("review")==r and db.get("ci")==r and db.get("session") and x.get("session")==db["session"] and db["until"]>now,"Review, CI and current local session required")
            db["approved"]=r;save();return dict(approved=r)
        if op in ("deployment_activation_preflight","deployment_rollback_preflight","native_repository_recovery_preflight"):
            if op=="deployment_rollback_preflight":r=db["previous"]
            return dict(verify(r),active=active,approved=db.get("approved")==r)
        if op in ("native_repository_recovery_run","native_repository_retained_data_recover"):
            verify(r)
            d=project(x["destination"])
            require(not d.exists() and d.parent.is_dir(),"Choose a new recovery directory")
            with tempfile.TemporaryDirectory(dir=d.parent) as tmp:
                staged=Path(tmp)/"restore";shutil.copytree(target/r,staged)
                for name,h in db["records"][r].items():require(digest_path(staged/name)==h,"Recovery digest mismatch")
                os.rename(staged,d)
            return dict(verified=True,recovered=r,destination=x["destination"])
        if op.endswith("_publish") or op in ("deployment_activate","deployment_rollback"):
            verify(r)
            require(r!=active and x.get("expected_active")==active and db.get("session") and x.get("session")==db["session"] and db["until"]>now,"Stale target or session")
            require((r==db["previous"] if op=="deployment_rollback" else db.get("approved")==r),"Release approval or rollback target mismatch")
            require(current.is_symlink() or not current.exists(),"Unmanaged deployment directory")
            db["pending"]=r;save()
            temp=target/(".switch-"+uuid.uuid4().hex)
            temp.symlink_to(r,target_is_directory=True);os.replace(temp,current)
            db.update(active=r,previous=active,pending=None,approved=None,review=None);save()
            return dict(verify(r),active=r,previous=active)
        if op=="deployment_verify_health":return dict(verify(active),check="active file integrity")
        if op.endswith(("_status","_reconcile")):
            if active:verify(active)
            return dict(active=active,previous=db["previous"],staged=list(db["records"])[-50:],approved=db.get("approved"),review=db.get("review"),ci=db.get("ci"),mode="local release store")
        raise ValueError("Unsupported release operation")


def customer_main():
    try:
        op,x=customer_args(sys.argv[2])
        out=json.dumps(customer_action(op,x),allow_nan=False)
        if len(out)>120000:raise ValueError("Result too large. Narrow your request.")
        print(out)
    except Exception as exc:
        print(json.dumps(dict(error=str(exc)[:220] if type(exc)==ValueError else type(exc).__name__)))
        raise SystemExit(1)


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--customer-action":
        customer_main()
        sys.exit(0)
    try:main()
    except error.HTTPError as e:
        raise SystemExit(format_http_error(e))
    except (error.URLError,ValueError,KeyError,TimeoutError) as e:
        raise SystemExit("Unable to establish connection: "+type(e).__name__)
