"""On-demand publication to a single configured viewer."""
import json
import os
from pathlib import Path
import re
import threading
import time
import requests
from access24 import key

_busy=threading.Lock()


def send(text):
    chat=os.getenv('TELEGRAM_CHAT_ID','').strip()
    token=os.getenv('TELEGRAM_BOT_TOKEN','')
    if not chat.isdigit() or not token:
        raise ValueError('private chat required')
    r=requests.post('https://api.telegram.org/bot'+token+'/sendMessage',
                    json=dict(chat_id=chat,text=text,parse_mode='HTML',
                              protect_content=True,disable_web_page_preview=True),
                    timeout=12,allow_redirects=False)
    if r.status_code!=200 or not r.json().get('ok'):
        raise RuntimeError('telegram')


def deliver(root,initial=False):
    if not _busy.acquire(blocking=False):
        return
    try:
        base=os.getenv('SKALPEL24_URL','').rstrip('/')
        if not re.fullmatch(r'https://[a-z0-9-]+[.]onrender[.]com',base):
            return
        marker=root/'panel24.sent'
        stamp=key('receipt')+' '+base
        if initial and marker.exists() and marker.read_text()==stamp:
            return
        if initial:
            send('SKALPEL V24 · приватний термінал\n'+base+'\nКод входу\n<code>'+
                 key('viewer')+'</code>\nДля оновлення досліджень надішли /v24. Не пересилай код.')
            marker.write_text(stamp)
            print('ACCESS24_SENT',flush=True)
            return
        path=root/'research24.json'
        if not path.exists():
            send('Дослідження V24 ще обчислюються. Повтори /v24 пізніше.')
            return
        body=json.loads(path.read_text())
        data={k:body[k] for k in ('utc','fx','research','status','fee')}
        if (root/'screen24.json').exists():
            data['screen']=json.loads((root/'screen24.json').read_text())
        r=requests.post(base+'/publish',headers={'Authorization':'Bearer '+key('upload')},
                        json=data,timeout=(8,95),allow_redirects=False)
        if r.status_code!=204:
            raise RuntimeError('upload')
        send('Звіт V24 оновлено · '+base+'\nПісля сну сервісу повтори /v24.')
        print('REPORT24_SENT',flush=True)
    except Exception as exc:
        print('DELIVERY24_ERROR',type(exc).__name__,flush=True)
    finally:
        _busy.release()


def start(root,initial=False):
    threading.Thread(target=deliver,args=(Path(root),initial),daemon=True,name='delivery24').start()


def command(msg):
    chat=msg.get('chat',{})
    if (chat.get('type')=='private' and str(chat.get('id'))==os.getenv('TELEGRAM_CHAT_ID','').strip()
            and chat.get('id')==msg.get('from',{}).get('id') and 0<=time.time()-msg.get('date',0)<120):
        start('/data' if Path('/data').is_dir() else Path(__file__).parent)
