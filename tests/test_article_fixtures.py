"""Article tasks and synthetic peripherals shared by integration tests."""
from array import array
import threading

from backend.dialogue.article_book import ArticleBook
from backend.tasks.article_runs import ArticleRuns
from backend.integrations.guided_voice import ASR_RATE, FRAME_MS


def article_tasks(store, contact_ids, *, book=None, runs=None, article=None):
    book = book or ArticleBook(store)
    runs = runs or ArticleRuns(store, book)
    article = article or book.publish('随行杯', '随行杯轻巧便携。标准价 98 元。', 'product')
    checked = runs.check(article['id'], [dict(contact_id=i, params={}) for i in contact_ids])
    if not checked['token']:
        raise AssertionError(checked['issues'])
    return runs.activate(checked['token'])


def allow_sample_contacts(svc, count=2):
    path = svc.folder/'contacts.csv'
    rows = [f'测试客户{i},1380000{i:04d}' for i in range(1, count+1)]
    path.write_text('姓名,手机号\n'+'\n'.join(rows), encoding='utf-8-sig')
    svc.call('import_file', dict(kind='contacts', path=str(path)))
    for i in range(1, count+1):
        svc.call('permission', dict(contact_id=i, permission='allowed', evidence='测试预约',scope='both'))
    return article_tasks(svc.db, range(1, count+1), book=svc.articles, runs=svc.article_runs)


def begin_task(svc, task, mode='manual'):
    qid, person, number, purpose, revision = task
    target = (person, number, purpose)
    return svc.line._start_call(qid, mode, True, revision, expected_target=target)['call_id']


class SyntheticDevice:
    def __init__(self):
        self.callback = None
        self.released = threading.Event()
        self.playbacks = []
        self.active = False

    def query_devices(self, device):
        return {'default_samplerate': ASR_RATE}

    def check_input_settings(self, **_): pass
    def check_output_settings(self, **_): pass

    def RawInputStream(self, callback, **_):
        self.callback = callback
        return self

    def __enter__(self): return self
    def __exit__(self, *_): self.released.set()
    def RawOutputStream(self, **_): return self
    def start(self):
        self.active = True
        self.playbacks.append(bytearray())
    def write(self, frame): self.playbacks[-1].extend(frame)
    def stop(self): self.active = False
    def abort(self): self.active = False
    def close(self): self.active = False

    def remote_utterance(self):
        samples = ASR_RATE * FRAME_MS // 1000
        for volume in [1500] * 10 + [0] * 15:
            self.callback(array('h', [volume] * samples).tobytes(), samples, None, None)
