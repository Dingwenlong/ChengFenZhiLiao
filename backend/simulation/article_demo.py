"""Isolated local article rehearsal workspace."""
import os
from pathlib import Path


def demo_mode(folder):
    if os.getenv('CALL_DESK_SDK_DEMO')!='1': return None
    selected=os.getenv('CALL_DESK_DATA')
    if not selected or Path(selected).resolve()!=folder: return None
    normal=(Path(os.getenv('LOCALAPPDATA') or Path.home())/'CustomerCallDesk').resolve()
    if normal==folder: raise ValueError('模拟工作台必须使用独立的新数据目录。')
    folder.mkdir(parents=True,exist_ok=True)
    marker=folder/'.sdk-demo-workspace'
    if any((folder/name).exists() for name in ('calls.sqlite3','calls-articles.sqlite3')) and not marker.is_file():
        raise ValueError('此目录已有其他工作台数据，请使用独立演示目录。')
    marker.touch(exist_ok=True)
    return 'fixture'


def seed_demo(service):
    service.db._import_rows([
        ['姓名','手机号'], ['林之夏（模拟）','13800000001'], ['周承远（模拟）','13800000002']
    ], '文章演练')
    for contact in service.db.contacts():
        service.db.set_permission(contact['id'],'allowed','本地虚构演示许可','both')
    product=service.articles.publish('轻行随身杯','轻行随身杯便于随身携带。标准价为 98 元。','product',source='演练手册')
    notice=service.articles.publish('到店提醒','{{姓名}}，您的到店预约时间是{{预约时间}}，地点是{{地点}}。','notice',source='演练手册')
    people=service.db.contacts()
    for article,template in ((product,'product'),(notice,'appointment')):
        assistant=next(a for a in service.assistants.list() if a['template']==template)
        rows=[dict(contact_id=p['id'],params={} if template=='product' else
                   {'姓名':p['name'],'预约时间':['周五下午两点','周六上午十点'][i],'地点':'东区门店'})
              for i,p in enumerate(people)]
        service.dispatch.op_task_save(name=article['title']+' · 离线演练',article_id=article['id'],
            article_version=article['version'],assistant_id=assistant['id'],goal=assistant['goal'],
            caller_name='模拟服务中心',recipients=rows)
