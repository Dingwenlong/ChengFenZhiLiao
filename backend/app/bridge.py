"""Private JSON-lines boundary. Only the Electron parent owns stdin."""
from backend.app.service import Service
import json
import os
import sys
import threading
import traceback
from contextlib import contextmanager
from pathlib import Path
from backend.storage import portable_config
from backend.integrations import voices
from backend.app.validation import safe_error


def data_dir():
    return Path(os.environ.get('CALL_DESK_DATA') or (Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'CustomerCallDesk')).resolve()


@contextmanager
def exclusive_data(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'desktop.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError('此数据目录已有工作台在运行。请关闭另一个工作台后再试。') from None
        yield


def report_error(exc):
    # Include call frames, keeping exception messages (which may carry customer
    # input or upstream credentials) out of diagnostic output.
    print('Traceback (most recent call last):',file=sys.stderr)
    traceback.print_tb(exc.__traceback__,file=sys.stderr)
    print(type(exc).__name__,file=sys.stderr,flush=True)


def main():
    if getattr(sys,'frozen',False) and sys.argv[1:] == ['--build-info']:
        print((Path(sys._MEIPASS) / "release-id.json").read_text(encoding="utf-8"))
        return 0
    # On Windows, first loading the native audio runtimes from a background thread
    # can wait on the CRT stdin lock while the command loop blocks in readline.
    for module in ('numpy','sherpa_onnx'):
        try:__import__(module)
        except ModuleNotFoundError as exc:
            if exc.name!=module:raise
    # Some desktop/PyInstaller hosts select a legacy console encoding for pipes.
    for stream in (sys.stdin,sys.stdout):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    output_lock=threading.Lock()
    def send(payload):
        with output_lock:
            sys.stdout.write(json.dumps(payload,ensure_ascii=False,allow_nan=False)+'\n');sys.stdout.flush()
    def event(name,message):
        payload={'event':name,'message':message}
        if name=='handoff':
            payload['call_id']=svc.active
        send(payload)
    folder=data_dir()
    # Resolve the workspace before choosing the sidecar's private working directory.
    model_path=voices.model_dir().resolve()
    if os.name=='nt' and model_path.is_dir():
        os.chdir(model_path)
    try:
        with exclusive_data(folder):
            svc=Service(folder,event,portable_path=portable_config.config_path())
            turn_slot=threading.BoundedSemaphore(1)
            sample_slots=threading.BoundedSemaphore(2)
            def run_turn(req,slot):
                try:
                    result=svc.call(req['op'],req.get('args',{}))
                    send({'id':req['id'],'ok':True,'result':result})
                except Exception as exc:
                    report_error(exc)
                    send({'id':req.get('id'),'ok':False,'error':safe_error(exc)})
                finally: slot.release()
            try:
                for line in sys.stdin:
                    ident=None
                    try:
                        request=json.loads(line);ident=request.get('id')
                        if request.get('op')=='_rtc_event':
                            media=svc.rtc_session
                            if media and media.session_id==request.get('sessionId'):
                                media.accept(request.get('message',{}))
                            continue
                        if request.get('op') in ('voice_sample','article_file','article_try','sim_utter','sim_utter_audio') or (request.get('op')=='article_demo_turn' and svc.demo_model):
                            slot=sample_slots if request.get('op')=='voice_sample' else turn_slot
                            if not slot.acquire(blocking=False):raise ValueError('请等待上一次语音或文字处理完成。')
                            threading.Thread(target=run_turn,args=(request,slot),daemon=True).start()
                            continue
                        result=svc.call(request.get('op'),request.get('args',{}))
                        send({'id':ident,'ok':True,'result':result})
                    except Exception as exc:
                        report_error(exc)
                        send({'id':ident,'ok':False,'error':safe_error(exc)})
                    if svc.closed:break
            finally:
                if not svc.closed:
                    try:svc.call('shutdown',{'force':True})
                    except Exception as exc:report_error(exc)
    except (ValueError,RuntimeError,OSError) as exc:
        report_error(exc)
        send({'event':'fatal','message':safe_error(exc)});return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
