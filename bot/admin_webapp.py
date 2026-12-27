"""Полноценная защищённая админ-панель Telegram WebApp."""
from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time

from aiohttp import web
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from bot.config import ADMIN_PASSWORD, WEBAPP_HOST, WEBAPP_PORT, WEBAPP_URL, OWNER_ID
from bot.storage import flush_data
from bot.userdb import (
    flush_logs,
    list_users,
    get_user,
    find_user,
    set_role,
    set_blocked,
    role as user_role,
    all_user_ids,
    admin_business_chat_list,
    business_chat_messages,
    business_chat_get,
    business_chat_list_for_connection,
    business_chat_accounts,
    save_business_message,
    private_chat_list,
    private_chat_messages,
    save_private_message,
    ticket_list,
    ticket_get,
    ticket_messages,
)
from bot.backup import run_backup, list_backups

log = logging.getLogger("admin_webapp")

HTML = r"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Keroner1k — Admin</title>
<style>
:root{color-scheme:dark;--bg:#0d1117;--panel:#161b22;--border:#30363d;--muted:#8b949e;--accent:#58a6ff;--green:#3fb950;--red:#f85149;--hover:#21262d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:#e6edf3;font:14px/1.45 system-ui,-apple-system,sans-serif}
header{padding:12px 18px;background:var(--panel);border-bottom:1px solid var(--border);position:sticky;top:0;z-index:5;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header b{font-size:16px}
main{padding:14px;max-width:1280px;margin:auto}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:14px}
.tabs button{font:inherit;border:1px solid var(--border);border-radius:8px;padding:8px 14px;background:var(--panel);color:#e6edf3;cursor:pointer}
.tabs button.active,.primary{background:#1f6feb;border-color:#1f6feb;color:#fff}
.tabs button:hover{background:var(--hover)}
button,input,textarea,select{font:inherit;border:1px solid var(--border);border-radius:8px;padding:9px 12px;background:#0d1117;color:#e6edf3}
button{cursor:pointer;background:var(--panel)}button:hover{background:var(--hover)}
button.danger{border-color:var(--red);color:var(--red)}button.danger:hover{background:#3d1214}
.layout3{display:grid;grid-template-columns:minmax(200px,24%) minmax(200px,28%) 1fr;gap:12px}
.layout2{display:grid;grid-template-columns:minmax(240px,36%) 1fr;gap:12px}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:12px;min-width:0}
.panel>b,.panel>h3{display:block;margin:0 0 10px;font-size:13px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.list{max-height:62vh;overflow:auto}
.item{padding:10px 12px;border-bottom:1px solid var(--border);cursor:pointer;overflow-wrap:anywhere}
.item:hover{background:var(--hover)}.item.selected{background:#1c2d41;border-left:3px solid var(--accent)}
.item.header{cursor:default;background:#0d1117;font-weight:600;color:var(--muted);font-size:12px;text-transform:uppercase}
.item.header:hover{background:#0d1117}
.small{color:var(--muted);font-size:12px}
.messages{height:48vh;overflow:auto;display:flex;flex-direction:column;gap:8px;padding:8px;background:#0d1117;border-radius:8px;border:1px solid var(--border)}
.bubble{padding:8px 12px;border-radius:12px;background:#21262d;max-width:90%;white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
.out{align-self:flex-end;background:#1f3a5f}.in{align-self:flex-start}
.send{display:flex;gap:8px;margin-top:10px}.send input,.send textarea{flex:1;min-width:0}
.hidden{display:none}.error{padding:16px;color:var(--red)}.ok{color:var(--green)}
.empty{padding:24px;text-align:center;color:var(--muted)}
.form-row{display:flex;flex-direction:column;gap:4px;margin-bottom:12px}
.form-row label{font-size:12px;color:var(--muted)}
.form-row input,.form-row textarea,.form-row select{width:100%}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.card{background:#0d1117;border:1px solid var(--border);border-radius:10px;padding:14px;margin-bottom:10px}
.card h4{margin:0 0 8px;font-size:15px}
.stat{display:inline-block;min-width:90px;margin:4px 8px 4px 0}
.stat b{display:block;font-size:20px;color:var(--accent)}
.stat span{font-size:11px;color:var(--muted)}
.search{width:100%;margin-bottom:10px}
@media(max-width:960px){.layout3,.layout2{grid-template-columns:1fr}.list{max-height:28vh}.messages{height:36vh}}
</style></head><body>
<header>
  <b>Keroner1k · Админ-панель</b>
  <span id="who" class="small"></span>
</header>
<main>
  <div id="status" class="error">Введите пароль администратора.</div>
  <section id="login">
    <form id="loginform" class="send" style="max-width:420px">
      <input id="password" type="password" placeholder="Пароль администратора" autocomplete="current-password">
      <button class="primary">Войти</button>
    </form>
  </section>
  <section id="app" class="hidden">
    <div class="tabs">
      <button class="active" data-tab="accounts">Аккаунты</button>
      <button data-tab="users">Пользователи</button>
      <button data-tab="broadcast">Рассылка</button>
      <button data-tab="tickets">Тикеты</button>
      <button data-tab="system">Система</button>
      <button id="refresh">🔄</button>
    </div>

    <div id="tab-accounts" class="layout3">
      <div class="panel"><h3>Аккаунты</h3><div id="accountlist" class="list"></div></div>
      <div class="panel"><h3 id="chatListTitle">Чаты</h3><div id="chatlist" class="list"><div class="empty">Выберите аккаунт</div></div></div>
      <div class="panel">
        <h3 id="chatTitle">Переписка</h3>
        <div id="messages" class="messages"></div>
        <form id="sendform" class="send">
          <input id="message" placeholder="Сообщение…" autocomplete="off">
          <button class="primary">Отправить</button>
        </form>
      </div>
    </div>

    <div id="tab-users" class="layout2 hidden">
      <div class="panel">
        <h3>Пользователи</h3>
        <input class="search" id="userSearch" placeholder="Поиск: ID или @username">
        <div id="userlist" class="list"></div>
      </div>
      <div class="panel">
        <div id="userDetail"><div class="empty">Выберите пользователя</div></div>
        <div id="userChats" class="hidden">
          <h3 style="margin-top:16px">Чаты этого пользователя</h3>
          <div id="userChatList" class="list" style="max-height:30vh"></div>
          <div id="userMessages" class="messages" style="height:28vh;margin-top:8px"></div>
          <form id="userSendForm" class="send">
            <input id="userMessage" placeholder="Написать в ЛС бота…">
            <button class="primary">В ЛС</button>
          </form>
        </div>
      </div>
    </div>

    <div id="tab-broadcast" class="hidden">
      <div class="panel" style="max-width:640px">
        <h3>Рассылка всем пользователям</h3>
        <div class="form-row"><label>Текст сообщения</label><textarea id="bcText" rows="5" placeholder="Текст рассылки…"></textarea></div>
        <div class="form-row"><label>URL изображения (необязательно)</label><input id="bcPhoto" placeholder="https://example.com/image.jpg"></div>
        <div class="form-row"><label>Текст кнопки (необязательно)</label><input id="bcBtnText" placeholder="Открыть"></div>
        <div class="form-row"><label>Ссылка кнопки (необязательно)</label><input id="bcBtnUrl" placeholder="https://t.me/…"></div>
        <div class="actions">
          <button class="primary" id="bcSend">📣 Отправить рассылку</button>
        </div>
        <div id="bcResult" class="small" style="margin-top:12px"></div>
      </div>
    </div>

    <div id="tab-tickets" class="hidden">
      <div class="layout2">
        <div class="panel"><h3>Тикеты поддержки</h3><div id="ticketlist" class="list"></div></div>
        <div class="panel"><div id="ticketDetail"><div class="empty">Выберите тикет</div></div></div>
      </div>
    </div>

    <div id="tab-system" class="hidden">
      <div class="panel" style="max-width:720px">
        <h3>Система</h3>
        <div class="card">
          <h4>🌐 WebApp URL</h4>
          <div class="form-row"><label>Текущий публичный адрес (кнопка в /admin бота)</label>
            <input id="webappUrl" readonly>
          </div>
          <div class="small">Чтобы сменить URL: запиши новый в <code>.env</code> → <code>WEBAPP_URL=…</code> и перезапусти бота. Кнопка в ЛС обновится сама.</div>
        </div>
        <div class="card">
          <h4>💾 Бэкапы</h4>
          <div class="actions">
            <button class="primary" id="doBackup">Сделать бэкап сейчас</button>
          </div>
          <div id="backupList" class="list" style="max-height:40vh;margin-top:10px"></div>
        </div>
        <div class="card">
          <h4>📊 Статистика</h4>
          <div id="stats"></div>
        </div>
      </div>
    </div>
  </section>
</main>
<script>
let adminPassword=sessionStorage.getItem('adminPassword')||'';
let selected=null, selectedAccount=null, selectedUser=null, tab='accounts';

async function api(path,opts={}){
  const r=await fetch(path,{...opts,headers:{'Content-Type':'application/json','X-Admin-Password':adminPassword,...(opts.headers||{})}});
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw Error(d.error||('Ошибка '+r.status));
  return d;
}
function fail(e){const s=document.getElementById('status');s.textContent=e.message;s.classList.remove('hidden')}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtTime(ts){if(!ts)return '—';return new Date(ts*1000).toLocaleString()}

async function start(){
  try{
    const a=await api('/api/auth');
    document.getElementById('status').classList.add('hidden');
    document.getElementById('login').classList.add('hidden');
    document.getElementById('app').classList.remove('hidden');
    document.getElementById('who').textContent=a.name+' · '+a.role;
    await loadAccounts();
  }catch(e){
    sessionStorage.removeItem('adminPassword');adminPassword='';
    document.getElementById('login').classList.remove('hidden');fail(e);
  }
}
document.getElementById('loginform').onsubmit=e=>{
  e.preventDefault();
  adminPassword=document.getElementById('password').value;
  sessionStorage.setItem('adminPassword',adminPassword);
  start();
};

async function loadAccounts(){
  const d=await api('/api/accounts');
  const el=document.getElementById('accountlist');
  el.innerHTML='';
  const accounts=d.accounts||[];
  if(!accounts.length){el.innerHTML='<div class="empty">Нет аккаунтов с сохранёнными чатами</div>';return}
  const biz=accounts.filter(a=>a.kind!=='private');
  const priv=accounts.find(a=>a.kind==='private');
  if(biz.length){
    const h=document.createElement('div');h.className='item header';h.textContent='Business · '+biz.length;el.append(h);
    biz.forEach(acc=>{
      const x=document.createElement('div');
      x.className='item'+(selectedAccount&&selectedAccount.key===acc.key?' selected':'');
      const un=acc.username?('@'+acc.username):'';
      x.innerHTML=`<b>${esc(acc.name||'Аккаунт')}</b> ${esc(un)}<div class="small">ID ${acc.owner_id} · ${acc.chat_count} чатов</div>`;
      x.onclick=()=>selectAccount(acc);el.append(x);
    });
  }
  if(priv){
    const h=document.createElement('div');h.className='item header';h.textContent='Личные с ботом';el.append(h);
    const x=document.createElement('div');
    x.className='item'+(selectedAccount&&selectedAccount.key===priv.key?' selected':'');
    x.innerHTML=`<b>Диалоги с ботом</b><div class="small">${priv.chat_count} чатов</div>`;
    x.onclick=()=>selectAccount(priv);el.append(x);
  }
}
async function selectAccount(acc){
  selectedAccount=acc;selected=null;
  document.getElementById('chatTitle').textContent='Переписка';
  document.getElementById('messages').innerHTML='';
  document.getElementById('chatListTitle').textContent=acc.kind==='private'?'Личные чаты':'Чаты · '+(acc.name||'');
  await loadAccounts();
  await loadChatsForAccount(acc);
}
async function loadChatsForAccount(acc){
  const el=document.getElementById('chatlist');
  el.innerHTML='<div class="empty">Загрузка…</div>';
  try{
    let url=acc.kind==='private'?'/api/chats?kind=private':`/api/chats?kind=business&owner_id=${acc.owner_id}&connection_id=${encodeURIComponent(acc.connection_id||'')}`;
    const d=await api(url);
    const chats=d.chats||[];
    el.innerHTML='';
    if(!chats.length){el.innerHTML='<div class="empty">Нет чатов</div>';return}
    chats.forEach(c=>{
      const x=document.createElement('div');
      x.className='item'+(selected&&selected.chat_id===c.chat_id&&(selected.connection_id||'')===(c.connection_id||'')?' selected':'');
      const icon=c.kind==='private'?'👤':'💬';
      const un=c.username?('@'+c.username):'';
      x.innerHTML=`<b>${icon} ${esc(c.title||c.chat_id)}</b><div class="small">${esc(un)} · ${c.chat_id}</div>`;
      x.onclick=()=>openChat(c);el.append(x);
    });
  }catch(e){el.innerHTML=`<div class="empty">${esc(e.message)}</div>`}
}
async function openChat(c){
  selected=c;
  document.getElementById('chatTitle').textContent=(c.title||'')+' · '+c.chat_id;
  await loadMessages();
  if(selectedAccount)await loadChatsForAccount(selectedAccount);
}
async function loadMessages(){
  if(!selected)return;
  const d=await api(`/api/messages?owner_id=${selected.owner_id}&chat_id=${selected.chat_id}&connection_id=${encodeURIComponent(selected.connection_id||'')}&kind=${selected.kind||'business'}`);
  const el=document.getElementById('messages');el.innerHTML='';
  (d.messages||[]).forEach(m=>{
    const b=document.createElement('div');
    b.className='bubble '+(m.outgoing?'out':'in');
    b.textContent=(m.sender?m.sender+': ':'')+m.body;
    const t=document.createElement('div');t.className='small';t.textContent=fmtTime(m.created);
    b.append(t);el.append(b);
  });
  el.scrollTop=el.scrollHeight;
}
document.getElementById('sendform').onsubmit=async e=>{
  e.preventDefault();if(!selected)return;
  const input=document.getElementById('message'),text=input.value.trim();if(!text)return;
  try{await api('/api/send',{method:'POST',body:JSON.stringify({...selected,text})});input.value='';await loadMessages()}
  catch(err){alert(err.message)}
};

async function loadUsers(q=''){
  const d=await api('/api/users'+(q?'?q='+encodeURIComponent(q):''));
  const el=document.getElementById('userlist');el.innerHTML='';
  (d.users||[]).forEach(u=>{
    const x=document.createElement('div');
    x.className='item'+(selectedUser&&selectedUser.user_id===u.user_id?' selected':'');
    x.innerHTML=`<b>${esc(u.first_name||'—')}</b> ${esc(u.username||'')}<div class="small">ID ${u.user_id} · ${esc(u.role)} · ${esc(u.status)}</div>`;
    x.onclick=()=>selectUser(u);el.append(x);
  });
  if(!(d.users||[]).length)el.innerHTML='<div class="empty">Никого не найдено</div>';
}
document.getElementById('userSearch').oninput=e=>{
  clearTimeout(window._usT);
  window._usT=setTimeout(()=>loadUsers(e.target.value.trim()),300);
};
async function selectUser(u){
  selectedUser=u;
  await loadUsers(document.getElementById('userSearch').value.trim());
  const d=await api('/api/user/'+u.user_id);
  const user=d.user;
  const el=document.getElementById('userDetail');
  el.innerHTML=`
    <div class="card">
      <h4>${esc(user.first_name||'Без имени')} ${esc(user.username||'')}</h4>
      <div class="small">ID <code>${user.user_id}</code> · роль: <b>${esc(user.role)}</b> · ${esc(user.status)}</div>
      <div class="small">Активность: ${fmtTime(user.last_active)} · бот: ${user.bot_enabled?'вкл':'выкл'} · блок: ${user.blocked?'да':'нет'}</div>
      <div class="actions" style="margin-top:12px">
        <select id="roleSelect">
          <option value="обычный">обычный</option>
          <option value="премиум">премиум</option>
          <option value="модератор">модератор</option>
          <option value="администратор">администратор</option>
        </select>
        <button id="btnRole" class="primary">Сменить роль</button>
        <button id="btnBlock" class="danger">${user.blocked?'Разблокировать':'Заблокировать'}</button>
      </div>
    </div>`;
  document.getElementById('roleSelect').value=user.role||'обычный';
  document.getElementById('btnRole').onclick=async()=>{
    try{
      await api('/api/user/'+user.user_id+'/role',{method:'POST',body:JSON.stringify({role:document.getElementById('roleSelect').value})});
      selectUser({user_id:user.user_id});
    }catch(e){alert(e.message)}
  };
  document.getElementById('btnBlock').onclick=async()=>{
    try{
      await api('/api/user/'+user.user_id+'/block',{method:'POST',body:JSON.stringify({blocked:!user.blocked})});
      selectUser({user_id:user.user_id});
    }catch(e){alert(e.message)}
  };
  document.getElementById('userChats').classList.remove('hidden');
  const chats=d.chats||[];
  const cl=document.getElementById('userChatList');cl.innerHTML='';
  if(!chats.length)cl.innerHTML='<div class="empty">Нет сохранённых чатов</div>';
  chats.forEach(c=>{
    const x=document.createElement('div');x.className='item';
    const icon=c.kind==='private'?'👤':'💬';
    x.innerHTML=`<b>${icon} ${esc(c.title||c.chat_id)}</b><div class="small">${c.kind} · ${c.chat_id}</div>`;
    x.onclick=async()=>{
      selected={...c};
      const md=await api(`/api/messages?owner_id=${c.owner_id}&chat_id=${c.chat_id}&connection_id=${encodeURIComponent(c.connection_id||'')}&kind=${c.kind}`);
      const mel=document.getElementById('userMessages');mel.innerHTML='';
      (md.messages||[]).forEach(m=>{
        const b=document.createElement('div');b.className='bubble '+(m.outgoing?'out':'in');
        b.textContent=(m.sender?m.sender+': ':'')+m.body;
        const t=document.createElement('div');t.className='small';t.textContent=fmtTime(m.created);b.append(t);mel.append(b);
      });
      mel.scrollTop=mel.scrollHeight;
    };
    cl.append(x);
  });
  document.getElementById('userMessages').innerHTML='';
}
document.getElementById('userSendForm').onsubmit=async e=>{
  e.preventDefault();
  if(!selectedUser)return;
  const input=document.getElementById('userMessage'),text=input.value.trim();if(!text)return;
  try{
    await api('/api/dm',{method:'POST',body:JSON.stringify({user_id:selectedUser.user_id,text})});
    input.value='';
    alert('Отправлено в ЛС');
  }catch(err){alert(err.message)}
};

document.getElementById('bcSend').onclick=async()=>{
  const text=document.getElementById('bcText').value.trim();
  if(!text){alert('Введите текст');return}
  const photo=document.getElementById('bcPhoto').value.trim();
  const btn_text=document.getElementById('bcBtnText').value.trim();
  const btn_url=document.getElementById('bcBtnUrl').value.trim();
  if(!confirm('Отправить рассылку всем пользователям?'))return;
  const res=document.getElementById('bcResult');
  res.textContent='Отправка…';
  try{
    const d=await api('/api/broadcast',{method:'POST',body:JSON.stringify({text,photo,btn_text,btn_url})});
    res.innerHTML=`<span class="ok">Готово.</span> Доставлено: ${d.ok}, ошибок: ${d.fail}, всего: ${d.total}`;
  }catch(e){res.textContent=e.message}
};

async function loadTickets(){
  const d=await api('/api/tickets');
  const el=document.getElementById('ticketlist');el.innerHTML='';
  (d.tickets||[]).forEach(t=>{
    const x=document.createElement('div');x.className='item';
    const st={'open':'🆕','in_progress':'🟡','closed':'✅'}[t.status]||t.status;
    x.innerHTML=`<b>${st} #${t.id}</b><div class="small">user ${t.user_id} · ${esc((t.body||'').slice(0,60))}</div>`;
    x.onclick=()=>openTicket(t.id);el.append(x);
  });
  if(!(d.tickets||[]).length)el.innerHTML='<div class="empty">Тикетов нет</div>';
}
async function openTicket(id){
  const d=await api('/api/tickets/'+id);
  const t=d.ticket;
  const el=document.getElementById('ticketDetail');
  let hist='';
  (d.messages||[]).forEach(m=>{
    hist+=`<div class="bubble ${m.sender_id===t.user_id?'in':'out'}" style="margin-bottom:6px">${esc(m.body)}<div class="small">${fmtTime(m.created)}</div></div>`;
  });
  el.innerHTML=`
    <div class="card">
      <h4>Тикет #${t.id} · ${esc(t.status)}</h4>
      <div class="small">От user ${t.user_id} · ${fmtTime(t.created)}</div>
      <p style="margin:10px 0;white-space:pre-wrap">${esc(t.body)}</p>
    </div>
    <div class="messages" style="height:30vh">${hist||'<div class="empty">Нет сообщений</div>'}</div>
    <form id="ticketReply" class="send">
      <input id="ticketText" placeholder="Ответ пользователю…">
      <button class="primary">Ответить</button>
    </form>`;
  document.getElementById('ticketReply').onsubmit=async e=>{
    e.preventDefault();
    const text=document.getElementById('ticketText').value.trim();if(!text)return;
    try{
      await api('/api/tickets/'+id+'/reply',{method:'POST',body:JSON.stringify({text})});
      openTicket(id);
    }catch(err){alert(err.message)}
  };
}

async function loadSystem(){
  const d=await api('/api/system');
  document.getElementById('webappUrl').value=d.webapp_url||'(не задан)';
  document.getElementById('stats').innerHTML=`
    <span class="stat"><b>${d.users}</b><span>пользователей</span></span>
    <span class="stat"><b>${d.business_chats}</b><span>business-чатов</span></span>
    <span class="stat"><b>${d.private_chats}</b><span>личных чатов</span></span>
    <span class="stat"><b>${d.tickets_open}</b><span>открытых тикетов</span></span>`;
  const bl=document.getElementById('backupList');bl.innerHTML='';
  (d.backups||[]).forEach(b=>{
    const x=document.createElement('div');x.className='item';x.style.cursor='default';
    x.innerHTML=`<b>${esc(b.name)}</b><div class="small">${fmtTime(b.mtime)} · ${(b.size/1024).toFixed(1)} KB · ${esc((b.files||[]).join(', '))}</div>`;
    bl.append(x);
  });
  if(!(d.backups||[]).length)bl.innerHTML='<div class="empty">Бэкапов пока нет</div>';
}
document.getElementById('doBackup').onclick=async()=>{
  try{await api('/api/backup',{method:'POST'});await loadSystem();alert('Бэкап создан')}
  catch(e){alert(e.message)}
};

document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=async()=>{
  tab=b.dataset.tab;
  document.querySelectorAll('[data-tab]').forEach(x=>x.classList.toggle('active',x===b));
  ['accounts','users','broadcast','tickets','system'].forEach(t=>{
    document.getElementById('tab-'+t).classList.toggle('hidden',t!==tab);
  });
  if(tab==='users')await loadUsers();
  if(tab==='tickets')await loadTickets();
  if(tab==='system')await loadSystem();
});
document.getElementById('refresh').onclick=async()=>{
  if(tab==='accounts'){await loadAccounts();if(selectedAccount)await loadChatsForAccount(selectedAccount);if(selected)await loadMessages()}
  else if(tab==='users')await loadUsers(document.getElementById('userSearch').value.trim());
  else if(tab==='tickets')await loadTickets();
  else if(tab==='system')await loadSystem();
};
setInterval(()=>{if(tab==='accounts'&&selected)loadMessages().catch(()=>{})},8000);
start();
</script></body></html>"""


def _admin(request: web.Request):
    supplied = request.headers.get("X-Admin-Password", "")
    if not ADMIN_PASSWORD:
        raise web.HTTPServiceUnavailable(
            text='{"error":"Задайте ADMIN_PASSWORD в .env и перезапустите бота."}',
            content_type="application/json",
        )
    if not supplied or not hmac.compare_digest(supplied, ADMIN_PASSWORD):
        raise web.HTTPUnauthorized(
            text='{"error":"Неверный пароль администратора."}',
            content_type="application/json",
        )
    return True


def create_app(bot):
    app = web.Application(client_max_size=2 * 1024 * 1024)

    async def index(_request):
        return web.Response(text=HTML, content_type="text/html")

    async def auth(request):
        _admin(request)
        return web.json_response({"name": "Администратор", "role": "владелец"})

    async def accounts(request):
        _admin(request)
        rows, _ = admin_business_chat_list(0, 20000)
        groups = {}
        for r in rows:
            key = f"{r['owner_id']}:{r['connection_id']}"
            if key not in groups:
                groups[key] = {
                    "key": key,
                    "kind": "business",
                    "owner_id": int(r["owner_id"]),
                    "connection_id": r["connection_id"] or "",
                    "name": r["account_name"] or str(r["owner_id"]),
                    "username": (r["account_username"] or "").lstrip("@"),
                    "chat_count": 0,
                    "last_message": 0,
                }
            groups[key]["chat_count"] += 1
            lm = r["last_message"] or 0
            if lm > groups[key]["last_message"]:
                groups[key]["last_message"] = lm

        for g in groups.values():
            cid = g["connection_id"]
            if not cid:
                continue
            try:
                conn = await bot.get_business_connection(cid)
                u = conn.user
                g["name"] = u.full_name or u.username or str(u.id)
                g["username"] = u.username or ""
            except Exception:
                pass

        account_list = sorted(groups.values(), key=lambda x: x["last_message"], reverse=True)
        priv_rows = private_chat_list(10000)
        if priv_rows:
            account_list.append({
                "key": "private",
                "kind": "private",
                "owner_id": 0,
                "connection_id": "",
                "name": "Личные чаты с ботом",
                "username": "",
                "chat_count": len(priv_rows),
                "last_message": max((r["last_message"] or 0) for r in priv_rows),
            })
        return web.json_response({"accounts": account_list})

    async def chats(request):
        _admin(request)
        kind = request.query.get("kind", "")
        try:
            owner_id = int(request.query.get("owner_id", 0) or 0)
        except ValueError:
            owner_id = 0
        connection_id = request.query.get("connection_id", "")
        chats_out = []

        if kind == "private":
            for r in private_chat_list(10000):
                chats_out.append({
                    "kind": "private",
                    "owner_id": int(r["user_id"]),
                    "chat_id": int(r["user_id"]),
                    "connection_id": "",
                    "title": "Личный чат · " + (r["first_name"] or str(r["user_id"])),
                    "username": (r["username"] or "").lstrip("@"),
                    "last_message": r["last_message"],
                })
        elif kind == "business" and owner_id and connection_id:
            rows, _ = business_chat_list_for_connection(owner_id, connection_id, 0, 10000)
            for r in rows:
                chats_out.append({
                    "kind": "business",
                    "owner_id": int(r["owner_id"]),
                    "chat_id": int(r["chat_id"]),
                    "connection_id": r["connection_id"] or "",
                    "title": r["title"] or str(r["chat_id"]),
                    "username": r["username"] or "",
                    "last_message": r["last_message"],
                })
        else:
            rows, _ = admin_business_chat_list(0, 10000)
            for r in rows:
                chats_out.append(dict(r, kind="business"))
            for r in private_chat_list(5000):
                chats_out.append({
                    "kind": "private",
                    "owner_id": int(r["user_id"]),
                    "chat_id": int(r["user_id"]),
                    "connection_id": "",
                    "title": "Личный · " + (r["first_name"] or str(r["user_id"])),
                    "username": r["username"] or "",
                    "last_message": r["last_message"],
                })

        chats_out.sort(key=lambda x: x.get("last_message") or 0, reverse=True)
        return web.json_response({"chats": chats_out})

    async def messages(request):
        _admin(request)
        try:
            owner = int(request.query["owner_id"])
            chat = int(request.query["chat_id"])
            kind = request.query.get("kind", "business")
            cid = request.query.get("connection_id", "")
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"Некорректный чат"}', content_type="application/json")
        if kind == "private":
            rows = private_chat_messages(owner, 300)
        else:
            if not business_chat_get(owner, chat, cid):
                raise web.HTTPForbidden(text='{"error":"Чат не найден"}', content_type="application/json")
            rows = business_chat_messages(owner, chat, cid, 300)
        return web.json_response({"messages": [dict(r) for r in rows]})

    async def send(request):
        _admin(request)
        data = await request.json()
        try:
            owner = int(data.get("owner_id", 0))
            chat = int(data["chat_id"])
            cid = str(data.get("connection_id", ""))
            text = str(data["text"]).strip()
            kind = data.get("kind", "business")
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"Некорректные данные"}', content_type="application/json")
        if not text or len(text) > 4096:
            raise web.HTTPBadRequest(text='{"error":"Текст пустой или слишком длинный"}', content_type="application/json")
        if kind == "private":
            await bot.send_message(chat_id=owner, text=text)
            try:
                save_private_message(owner, True, "Администратор", text)
            except Exception:
                pass
        else:
            if not business_chat_get(owner, chat, cid):
                raise web.HTTPForbidden(text='{"error":"Отправка недоступна"}', content_type="application/json")
            conn = await bot.get_business_connection(cid)
            if not conn.is_enabled or conn.user.id != owner:
                raise web.HTTPForbidden(text='{"error":"Подключение неактивно"}', content_type="application/json")
            sent = await bot.send_message(chat_id=chat, text=text, business_connection_id=cid)
            save_business_message(owner, chat, cid, sent.message_id, True, "Администратор", text)
        return web.json_response({"ok": True})

    async def users(request):
        _admin(request)
        q = (request.query.get("q") or "").strip()
        if q:
            u = find_user(q)
            rows = [u] if u else []
            total = len(rows)
        else:
            rows, total = list_users(0, 500)
        return web.json_response({
            "total": total,
            "users": [
                {
                    "user_id": r["user_id"],
                    "username": r["username"],
                    "first_name": r["first_name"],
                    "role": r["role"],
                    "status": r["status"],
                    "bot_enabled": r["bot_enabled"],
                    "blocked": r["blocked"],
                    "last_active": r["last_active"],
                }
                for r in rows if r
            ],
        })

    async def user_detail(request):
        _admin(request)
        try:
            uid = int(request.match_info["uid"])
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"bad id"}', content_type="application/json")
        u = get_user(uid)
        if not u:
            raise web.HTTPNotFound(text='{"error":"Пользователь не найден"}', content_type="application/json")
        chats_out = []
        priv = private_chat_messages(uid, 1)
        if priv:
            chats_out.append({
                "kind": "private",
                "owner_id": uid,
                "chat_id": uid,
                "connection_id": "",
                "title": "ЛС с ботом",
            })
        try:
            accounts = business_chat_accounts(uid)
            for acc in accounts:
                rows, _ = business_chat_list_for_connection(uid, acc["connection_id"], 0, 500)
                for r in rows:
                    chats_out.append({
                        "kind": "business",
                        "owner_id": uid,
                        "chat_id": int(r["chat_id"]),
                        "connection_id": r["connection_id"] or "",
                        "title": r["title"] or str(r["chat_id"]),
                    })
        except Exception:
            pass
        return web.json_response({
            "user": {
                "user_id": u["user_id"],
                "username": u["username"],
                "first_name": u["first_name"],
                "role": user_role(uid),
                "status": u["status"],
                "bot_enabled": u["bot_enabled"],
                "blocked": u["blocked"],
                "last_active": u["last_active"],
                "premium_until": u["premium_until"] if "premium_until" in u.keys() else None,
            },
            "chats": chats_out,
        })

    async def user_role_set(request):
        _admin(request)
        uid = int(request.match_info["uid"])
        data = await request.json()
        new_role = str(data.get("role", "обычный"))
        allowed = {"обычный", "премиум", "модератор", "администратор"}
        if new_role not in allowed:
            raise web.HTTPBadRequest(text='{"error":"Недопустимая роль"}', content_type="application/json")
        set_role(uid, new_role)
        return web.json_response({"ok": True, "role": new_role})

    async def user_block(request):
        _admin(request)
        uid = int(request.match_info["uid"])
        data = await request.json()
        blocked = bool(data.get("blocked"))
        if uid == OWNER_ID:
            raise web.HTTPForbidden(text='{"error":"Нельзя блокировать владельца"}', content_type="application/json")
        set_blocked(uid, blocked)
        return web.json_response({"ok": True, "blocked": blocked})

    async def dm(request):
        _admin(request)
        data = await request.json()
        try:
            uid = int(data["user_id"])
            text = str(data["text"]).strip()
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"bad data"}', content_type="application/json")
        if not text or len(text) > 4096:
            raise web.HTTPBadRequest(text='{"error":"Пустой или слишком длинный текст"}', content_type="application/json")
        await bot.send_message(chat_id=uid, text=text)
        try:
            save_private_message(uid, True, "Администратор", text)
        except Exception:
            pass
        return web.json_response({"ok": True})

    async def broadcast(request):
        _admin(request)
        data = await request.json()
        text = str(data.get("text") or "").strip()
        photo = str(data.get("photo") or "").strip()
        btn_text = str(data.get("btn_text") or "").strip()
        btn_url = str(data.get("btn_url") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text='{"error":"Нужен текст"}', content_type="application/json")
        if len(text) > 4000:
            raise web.HTTPBadRequest(text='{"error":"Текст слишком длинный"}', content_type="application/json")

        markup = None
        if btn_text and btn_url:
            if not re.match(r"^https?://", btn_url, re.I):
                raise web.HTTPBadRequest(
                    text='{"error":"Ссылка кнопки должна начинаться с http:// или https://"}',
                    content_type="application/json",
                )
            markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=btn_text[:64], url=btn_url)]
            ])

        ids = list(all_user_ids())
        ok = fail = 0
        for uid in ids:
            try:
                if photo and re.match(r"^https?://", photo, re.I):
                    await bot.send_photo(uid, photo, caption=text, reply_markup=markup)
                else:
                    await bot.send_message(uid, text, reply_markup=markup)
                ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        return web.json_response({"ok": ok, "fail": fail, "total": len(ids)})

    async def tickets(request):
        _admin(request)
        rows, total = ticket_list(0, 100)
        return web.json_response({"total": total, "tickets": [dict(r) for r in rows]})

    async def ticket_detail(request):
        _admin(request)
        tid = int(request.match_info["tid"])
        t = ticket_get(tid)
        if not t:
            raise web.HTTPNotFound(text='{"error":"Тикет не найден"}', content_type="application/json")
        msgs = ticket_messages(tid)
        return web.json_response({"ticket": dict(t), "messages": [dict(m) for m in msgs]})

    async def ticket_reply(request):
        _admin(request)
        tid = int(request.match_info["tid"])
        data = await request.json()
        text = str(data.get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(text='{"error":"Пустой ответ"}', content_type="application/json")
        t = ticket_get(tid)
        if not t:
            raise web.HTTPNotFound(text='{"error":"Тикет не найден"}', content_type="application/json")
        from bot.userdb import add_ticket_message
        await bot.send_message(
            t["user_id"],
            ("Поддержка · тикет #%s:\n\n%s") % (tid, text),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Ответить", callback_data=f"ticket:user_reply:{tid}")]
            ]),
        )
        add_ticket_message(tid, OWNER_ID or 0, text[:3000])
        return web.json_response({"ok": True})

    async def system(request):
        _admin(request)
        from bot.userdb import conn as db_conn
        flush_logs()
        with db_conn() as c:
            users_n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            biz_n = c.execute("SELECT COUNT(*) FROM business_chats").fetchone()[0]
            priv_n = c.execute("SELECT COUNT(DISTINCT user_id) FROM private_messages").fetchone()[0]
            t_open = c.execute("SELECT COUNT(*) FROM tickets WHERE status!='closed'").fetchone()[0]
        return web.json_response({
            "webapp_url": WEBAPP_URL or "",
            "users": users_n,
            "business_chats": biz_n,
            "private_chats": priv_n,
            "tickets_open": t_open,
            "backups": list_backups(15),
        })

    async def backup_now(request):
        _admin(request)
        flush_logs()
        flush_data()
        path = await asyncio.to_thread(run_backup, "manual")
        if not path:
            raise web.HTTPInternalServerError(text='{"error":"Бэкап не создан"}', content_type="application/json")
        return web.json_response({"ok": True, "path": str(path)})

    app.router.add_get("/", index)
    app.router.add_get("/api/auth", auth)
    app.router.add_get("/api/accounts", accounts)
    app.router.add_get("/api/chats", chats)
    app.router.add_get("/api/messages", messages)
    app.router.add_post("/api/send", send)
    app.router.add_get("/api/users", users)
    app.router.add_get("/api/user/{uid}", user_detail)
    app.router.add_post("/api/user/{uid}/role", user_role_set)
    app.router.add_post("/api/user/{uid}/block", user_block)
    app.router.add_post("/api/dm", dm)
    app.router.add_post("/api/broadcast", broadcast)
    app.router.add_get("/api/tickets", tickets)
    app.router.add_get("/api/tickets/{tid}", ticket_detail)
    app.router.add_post("/api/tickets/{tid}/reply", ticket_reply)
    app.router.add_get("/api/system", system)
    app.router.add_post("/api/backup", backup_now)
    return app


async def start_server(bot):
    runner = web.AppRunner(create_app(bot))
    await runner.setup()
    site = web.TCPSite(runner, WEBAPP_HOST, WEBAPP_PORT)
    await site.start()
    log.info("Admin WebApp listening on %s:%s", WEBAPP_HOST, WEBAPP_PORT)
    return runner
