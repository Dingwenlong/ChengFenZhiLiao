"""Per-call connection to the bundled Agents SDK worker. No dialing capabilities."""
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import uuid


def _question_for_model(text, name):
    if name and len(name.strip()) >= 2:
        text = text.replace(name.strip(), '该客户')
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[邮箱]', text)
    text = re.sub(r'(?<!\d)(?:(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}|\d[\d -]{10,}\d[Xx]?)(?!\d)', '[号码]', text)
    return text


class AgentWorker:
    def __init__(self, mode, key=None, provider='openai'):
        if mode not in ('fixture', 'live'):
            raise ValueError('无效的 SDK 模型模式。')
        if provider not in ('ark','openai'):
            raise ValueError('文字模型服务无效。')
        if mode == 'live' and not (key or '').strip():
            raise ValueError('请在设备设置填写本通文字模型服务的 API Key。')
        worker = Path(os.environ.get('CALL_DESK_SDK_WORKER') or Path(__file__).parent/'electron'/'agents-worker.mjs').resolve()
        node = os.environ.get('CALL_DESK_SDK_NODE') or shutil.which('node')
        if not worker.is_file() or not node:
            raise RuntimeError('未找到成分知了的 Agents SDK 运行组件，请检查发行目录。')
        env = {k:v for k,v in os.environ.items() if k.upper() in {
            'PATH','SYSTEMROOT','COMSPEC','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA',
            'HTTPS_PROXY','HTTP_PROXY','NO_PROXY','OPENAI_AGENT_MODEL'}}
        env['ELECTRON_RUN_AS_NODE'] = '1'
        env['OPENAI_AGENTS_DISABLE_TRACING'] = '1'
        if mode == 'live':
            env['CALL_DESK_MODEL_PROVIDER'] = provider
            env['ARK_API_KEY' if provider=='ark' else 'OPENAI_API_KEY'] = key.strip()
        self.mode = mode
        self.closed = threading.Event()
        self.responses = queue.Queue()
        self.serial = threading.Lock()
        self.process = subprocess.Popen([node, str(worker)], env=env, shell=False,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            encoding='utf-8',errors='strict',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        threading.Thread(target=self._read,daemon=True).start()

    def _read(self):
        try:
            with self.process.stdout as stream:
                for line in stream:
                    self.responses.put(json.loads(line))
        except (ValueError, OSError):
            pass
        finally:
            self.responses.put(None)

    def decide(self, question, current, rows, needs, name=''):
        if self.closed.is_set():
            raise RuntimeError('本通 SDK 已停止。')
        allowed = ('product_id','product_name','version','topic','rank','needs')
        request = {'id':uuid.uuid4().hex,'mode':self.mode,'question':_question_for_model(question,name),
                   'activeProductId':current,'rows':[{k:r[k] for k in allowed} for r in rows],
                   'profileTags':list(needs)}
        with self.serial:
            try:
                self.process.stdin.write(json.dumps(request, ensure_ascii=True)+'\n')
                self.process.stdin.flush()
                result=self.responses.get(timeout=37)
            except (BrokenPipeError,ValueError,OSError,queue.Empty):
                self.stop()
                raise RuntimeError('单通智能体响应超时或已断开，请人工接手。') from None
            if not result or result.get('id')!=request['id'] or not result.get('ok') or self.closed.is_set():
                self.stop()
                raise RuntimeError('单通智能体未完成本轮判断，请检查模型权限或网络并人工接手。')
            if not isinstance(result.get('decision'),dict):
                raise RuntimeError('单通智能体返回了无效结果，请人工接手。')
            return result

    def stop(self):
        if self.closed.is_set(): return
        self.closed.set()
        self.responses.put(None)
        if self.process.poll() is None:
            try: self.process.kill()
            except OSError: pass
        try: self.process.stdin.close()
        except OSError: pass
        try: self.process.wait(timeout=1)
        except subprocess.TimeoutExpired: pass
