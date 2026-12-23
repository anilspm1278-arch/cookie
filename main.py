from flask import Flask, request, jsonify, Response
from curl_cffi import requests as creq
import re, json, uuid, time, os, html

app = Flask(__name__)
STORE = {}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


# ---------------- COOKIE HELPERS ----------------

def sanitize_cookie(raw):
    raw = raw.strip()
    # Cookie-Editor JSON array support
    if raw.startswith("["):
        try:
            arr = json.loads(raw)
            parts = []
            for c in arr:
                if isinstance(c, dict) and "name" in c and "value" in c:
                    parts.append(f"{c['name']}={c['value']}")
            return "; ".join(parts)
        except Exception:
            pass
    raw = raw.replace("\r", " ").replace("\n", " ").replace('"', "").replace("'", "")
    return re.sub(r"\s+", " ", raw).strip()


def parse_cookies(s):
    out = {}
    for item in s.split(";"):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
            k, v = k.strip(), v.strip()
            if k:
                out[k] = v
    return out


def make_session(cookies):
    sess = creq.Session(impersonate="chrome")
    try:
        sess.cookies.update(cookies)
    except Exception:
        for k, v in cookies.items():
            sess.cookies.set(k, v, domain=".facebook.com")
    return sess


# ---------------- TOKEN & PAGE SCRAPING ----------------

def get_meta_tokens(sess, cookies):
    """
    fb_dtsg, lsd, jazoest, spin, req nikaalo.
    Pehle www.facebook.com, phir mbasic, phir business.
    """
    urls = [
        "https://www.facebook.com/",
        "https://mbasic.facebook.com/",
        "https://business.facebook.com/",
    ]
    dtsg, lsd, source, logged_in = None, None, None, False

    for url in urls:
        try:
            r = sess.get(url, timeout=25, allow_redirects=True)
            final_url = str(r.url).lower()
            txt = r.text or ""

            if "login" in final_url or "checkpoint" in final_url:
                continue

            # DTSG patterns
            for pat in (
                r'"DTSGInitialData",\[\],\{[^{}]*"token":"([^"]+)"',
                r'name="fb_dtsg"\s+value="([^"]+)"',
                r'"fb_dtsg":"([^"]+)"',
                r'fb_dtsg=([A-Za-z0-9:_-]+)',
            ):
                m = re.search(pat, txt)
                if m:
                    dtsg = html.unescape(m.group(1))
                    break

            if not dtsg:
                continue

            # LSD patterns
            for pat in (
                r'"LSD",\[\],\{[^{}]*"token":"([^"]+)"',
                r'name="lsd"\s+value="([^"]+)"',
                r'"lsd":"([^"]+)"',
            ):
                m = re.search(pat, txt)
                if m:
                    lsd = html.unescape(m.group(1))
                    break

            source = url
            logged_in = True
            break
        except Exception:
            continue

    if not dtsg:
        return None, None, None, None, None, False

    jazoest = "2" + str(sum(ord(c) for c in dtsg))
    m = re.search(r'jazoest=(\d+)', dtsg + " ")
    return dtsg, lsd, jazoest, source, logged_in


def safe_json(resp):
    if resp is None:
        return None
    try:
        txt = resp.text.strip()
        if txt.startswith("for (;;);"):
            txt = txt[9:]
        return json.loads(txt)
    except Exception:
        return None


def biz_post(sess, url, data, referer="https://business.facebook.com/"):
    headers = {
        "user-agent": UA,
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/x-www-form-urlencoded",
        "origin": "https://business.facebook.com",
        "referer": referer,
        "x-fb-lsd": data.get("lsd", ""),
    }
    try:
        r = sess.post(url, data=data, headers=headers, timeout=25)
        return safe_json(r)
    except Exception:
        return None


def extract_page_ids_from_html(html_text):
    found = {}
    patterns = [
        r'/pages/[^/"\'<>]+/(\d{5,})',
        r'"page_id"\s*:\s*"(\d{5,})"',
        r'"pageID"\s*:\s*"(\d{5,})"',
        r'profile\.php\?id=(\d{5,})',
        r'"delegate_page_id"\s*:\s*"(\d{5,})"',
    ]
    for pat in patterns:
        for m in re.finditer(pat, html_text or ""):
            pid = m.group(1)
            if pid not in found:
                found[pid] = {"id": pid, "name": "", "source": "html", "token": None}
    return found


def collect_pages(sess, dtsg, lsd, jazoest, uid):
    pages = {}

    def add(pid, name="", src="", token=None):
        pid = str(pid)
        if not pid.isdigit() or pid == str(uid):
            return
        if pid not in pages:
            pages[pid] = {"id": pid, "name": name, "source": src, "token": token}
        else:
            if name and not pages[pid]["name"]:
                pages[pid]["name"] = name
            if token and not pages[pid]["token"]:
                pages[pid]["token"] = token

    # 1) Business Manager page list
    payload = {
        "fb_dtsg": dtsg, "jazoest": jazoest, "lsd": lsd or "",
        "__a": "1", "__req": "1", "__user": str(uid), "av": "0",
    }
    pd = biz_post(sess, "https://business.facebook.com/business/biz_tools/get_page_id_list", payload)
    if isinstance(pd, dict):
        for k in ("payload", "data", "page_ids", "pages"):
            v = pd.get(k)
            if isinstance(v, list):
                for p in v:
                    if isinstance(p, dict):
                        pid = p.get("page_id") or p.get("id")
                        nm = p.get("name") or p.get("page_name") or ""
                        tk = p.get("access_token") or p.get("token")
                        if pid:
                            add(pid, nm, "business", tk)
                    else:
                        add(p, "", "business")
                break
            if isinstance(v, dict):
                for pid, val in v.items():
                    nm = val.get("name", "") if isinstance(val, dict) else ""
                    add(pid, nm, "business")
                break

    # 2) Personal pages HTML scrape (www + mbasic + select)
    scrape_urls = [
        ("https://www.facebook.com/pages/?category=your_pages", "personal_www"),
        ("https://mbasic.facebook.com/pages/?category=your_pages", "personal_mbasic"),
        ("https://business.facebook.com/select/", "biz_select"),
        ("https://www.facebook.com/bookmarks/pages", "bookmarks"),
    ]
    for url, src in scrape_urls:
        try:
            r = sess.get(url, timeout=20, allow_redirects=True)
            if r.status_code == 200:
                found = extract_page_ids_from_html(r.text)
                for pid, info in found.items():
                    add(pid, info["name"], src, info["token"])
                # token embedded near page id?
                for m in re.finditer(r'"access_token"\s*:\s*"(EAAB[A-Za-z0-9]+)"', r.text):
                    pass
        except Exception:
            continue

    # 3) www / me page scrape (page links)
    for url in ("https://www.facebook.com/me", "https://www.facebook.com/"):
        try:
            r = sess.get(url, timeout=20)
            if r.status_code == 200:
                for pid, info in extract_page_ids_from_html(r.text).items():
                    add(pid, info["name"], "profile_html")
        except Exception:
            continue

    return pages


def fetch_page_token(sess, dtsg, lsd, jazoest, uid, pid):
    payload = {
        "page_id": str(pid),
        "fb_dtsg": dtsg,
        "jazoest": jazoest,
        "lsd": lsd or "",
        "__a": "1",
        "__req": "1",
        "__user": str(uid),
        "av": "0",
    }
    data = biz_post(sess, "https://business.facebook.com/business/biz_tools/get_page_access_token", payload)
    if isinstance(data, dict):
        for k in ("access_token", "token", "page_access_token", "data"):
            v = data.get(k)
            if isinstance(v, str) and v.startswith("EAA"):
                return v
            if isinstance(v, dict):
                for kk in ("access_token", "token"):
                    if kk in v and isinstance(v[kk], str):
                        return v[kk]

    # Fallback GraphQL query
    gql_url = "https://www.facebook.com/api/graphql/"
    gql_payload = {
        "fb_dtsg": dtsg,
        "jazoest": jazoest,
        "lsd": lsd or "",
        "__a": "1",
        "__user": str(uid),
        "q": f"node({pid}){{access_token}}",
    }
    data2 = biz_post(sess, gql_url, gql_payload, referer="https://www.facebook.com/")
    if isinstance(data2, dict):
        s = json.dumps(data2)
        m = re.search(r'(EAA[A-Za-z0-9]{20,})', s)
        if m:
            return m.group(1)
    return None


def verify_token(sess, token):
    try:
        r = sess.get(
            f"https://graph.facebook.com/me?access_token={token}&fields=id,name",
            timeout=15,
        )
        d = r.json()
        return ("error" not in d), d
    except Exception as e:
        return False, {"error": str(e)}


# ---------------- NEW DARK UI ----------------

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FB Cookie Studio — Main to Page Token</title>
<style>
  :root{
    --bg:#0b1020; --bg2:#10172e; --card:#131b36; --line:#24315a;
    --txt:#e8eeff; --muted:#8ea0c9; --cyan:#22d3ee; --violet:#8b5cf6;
    --green:#22c55e; --red:#ef4444; --amber:#f59e0b;
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    font-family: ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
    background:
      radial-gradient(900px 500px at 10% -10%, rgba(139,92,246,.25), transparent 60%),
      radial-gradient(800px 500px at 100% 0%, rgba(34,211,238,.2), transparent 55%),
      var(--bg);
    color:var(--txt); min-height:100vh; padding:18px 14px 50px;
  }
  .wrap{max-width:1120px;margin:0 auto}
  .top{
    display:flex;align-items:center;justify-content:space-between;gap:12px;
    padding:14px 18px;border:1px solid var(--line);border-radius:16px;
    background:linear-gradient(180deg,rgba(255,255,255,.04),rgba(255,255,255,.01));
    backdrop-filter:blur(10px); margin-bottom:18px;
  }
  .brand{display:flex;align-items:center;gap:12px}
  .logo{
    width:42px;height:42px;border-radius:12px;display:grid;place-items:center;
    background:linear-gradient(135deg,var(--violet),var(--cyan));
    font-size:22px;box-shadow:0 8px 24px rgba(34,211,238,.25);
  }
  .brand h1{font-size:18px;letter-spacing:.2px}
  .brand p{font-size:12px;color:var(--muted);margin-top:2px}
  .pill{
    font-size:11px;padding:6px 10px;border-radius:999px;border:1px solid var(--line);
    color:var(--muted);background:rgba(255,255,255,.03)
  }

  .grid{display:grid;grid-template-columns:1.1fr .9fr;gap:16px}
  @media(max-width:860px){.grid{grid-template-columns:1fr}}

  .card{
    background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,.015));
    border:1px solid var(--line);border-radius:16px;padding:18px;
  }
  .card h2{font-size:14px;color:#cfe0ff;margin-bottom:10px;display:flex;align-items:center;gap:8px}
  .hint{font-size:12px;color:var(--muted);line-height:1.5;margin-bottom:12px}

  textarea{
    width:100%;min-height:170px;padding:14px;border-radius:12px;
    border:1px solid var(--line);background:#0a1126;color:#dbe7ff;
    font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;
    outline:none;resize:vertical;
  }
  textarea:focus{border-color:var(--cyan);box-shadow:0 0 0 3px rgba(34,211,238,.12)}

  .row{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px}
  .btn{
    border:none;cursor:pointer;font-weight:700;font-size:13.5px;
    padding:12px 18px;border-radius:12px;color:#04121f;
    background:linear-gradient(135deg,#22d3ee,#8b5cf6);
    transition:.15s transform,.15s box-shadow;
  }
  .btn:hover{transform:translateY(-1px);box-shadow:0 10px 24px rgba(34,211,238,.25)}
  .btn:disabled{opacity:.55;cursor:not-allowed;transform:none}
  .btn.ghost{
    background:rgba(255,255,255,.06);color:#dbe7ff;border:1px solid var(--line);
  }
  .btn.small{padding:8px 12px;font-size:12px;border-radius:10px}

  .status{
    margin-top:12px;padding:11px 14px;border-radius:12px;font-size:13px;
    display:none;border:1px solid transparent;
  }
  .status.on{display:block}
  .status.load{background:rgba(245,158,11,.12);border-color:rgba(245,158,11,.35);color:#fbbf24}
  .status.err{background:rgba(239,68,68,.12);border-color:rgba(239,68,68,.35);color:#fca5a5}
  .status.ok{background:rgba(34,197,94,.12);border-color:rgba(34,197,94,.35);color:#86efac}

  .steps{list-style:none;display:grid;gap:10px}
  .steps li{
    display:flex;gap:10px;align-items:flex-start;font-size:12.5px;color:#c7d6f8;
    background:rgba(255,255,255,.025);border:1px solid var(--line);
    padding:10px 12px;border-radius:12px;
  }
  .dot{
    min-width:22px;height:22px;border-radius:7px;display:grid;place-items:center;
    background:rgba(34,211,238,.15);color:var(--cyan);font-weight:800;font-size:11px;
  }

  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0}
  @media(max-width:700px){.stats{grid-template-columns:repeat(2,1fr)}}
  .stat{
    background:var(--card);border:1px solid var(--line);border-radius:14px;
    padding:14px;
  }
  .stat .k{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}
  .stat .v{font-size:20px;font-weight:800;margin-top:6px;color:#fff}

  .toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
  .search{
    flex:1;min-width:180px;padding:10px 12px;border-radius:10px;
    border:1px solid var(--line);background:#0a1126;color:#dbe7ff;font-size:13px;outline:none;
  }
  .search:focus{border-color:var(--cyan)}

  .tbl-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:14px}
  table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:760px}
  th,td{padding:11px 12px;text-align:left;border-bottom:1px solid rgba(255,255,255,.06)}
  th{background:#0e1630;color:#9fb3dc;font-size:11px;text-transform:uppercase;letter-spacing:.5px}
  tr:hover td{background:rgba(255,255,255,.02)}
  code{
    background:#081022;border:1px solid #1c2a4d;padding:3px 7px;border-radius:7px;
    font-size:11.5px;color:#bfe9ff;word-break:break-all;
  }
  .tok{max-width:360px;display:inline-block;white-space:normal}
  .badge{font-size:10.5px;font-weight:800;padding:4px 8px;border-radius:999px}
  .badge.v{background:rgba(34,197,94,.15);color:#86efac;border:1px solid rgba(34,197,94,.35)}
  .badge.x{background:rgba(239,68,68,.15);color:#fca5a5;border:1px solid rgba(239,68,68,.35)}
  .src{font-size:10.5px;color:var(--muted);background:rgba(255,255,255,.04);
       border:1px solid var(--line);padding:3px 7px;border-radius:999px}
  .iconbtn{
    background:rgba(255,255,255,.07);border:1px solid var(--line);color:#dbe7ff;
    border-radius:8px;padding:5px 8px;cursor:pointer;font-size:11px;
  }
  .iconbtn:hover{border-color:var(--cyan);color:#fff}
  .hide{display:none!important}
  .foot{text-align:center;color:var(--muted);font-size:11.5px;margin-top:22px}
</style>
</head>
<body>
<div class="wrap">

  <div class="top">
    <div class="brand">
      <div class="logo">🍪</div>
      <div>
        <h1>FB Cookie Studio</h1>
        <p>Main ID Cookie → Personal + Business Page Tokens</p>
      </div>
    </div>
    <span class="pill">Dark Dashboard v2</span>
  </div>

  <div class="grid">
    <!-- LEFT: INPUT -->
    <div class="card">
      <h2>🔐 Main ID Cookie Input</h2>
      <p class="hint">
        Raw cookie string paste karo (<code>c_user=...; xs=...; datr=...; sb=...; fr=...</code>)
        ya Cookie-Editor ka JSON export bhi chalega.
      </p>
      <textarea id="ck" placeholder="c_user=1234567890; xs=12%3Aabc...; datr=...; sb=...; fr=..."></textarea>

      <div class="row">
        <button class="btn" id="go">⚡ Extract Page Tokens</button>
        <button class="btn ghost" id="clr">Clear</button>
      </div>

      <div id="st" class="status"></div>
    </div>

    <!-- RIGHT: INFO -->
    <div class="card">
      <h2>🧭 Ye Tool Kya Karta Hai</h2>
      <ul class="steps">
        <li><span class="dot">1</span><div>Cookie se <b>c_user</b> aur <b>xs</b> verify karta hai + <b>fb_dtsg</b> token nikaalta hai.</div></li>
        <li><span class="dot">2</span><div><b>Business Manager</b> aur <b>Personal Pages</b> dono jagah se Page IDs collect karta hai.</div></li>
        <li><span class="dot">3</span><div>Har Page ID ka <b>EAA... access token</b> (page cookie) nikaal kar Graph API se verify karta hai.</div></li>
        <li><span class="dot">4</span><div>Sirf <b>usi ID</b> ke admin pages milenge jinka cookie diya hai.</div></li>
      </ul>
      <p class="hint" style="margin-top:12px">
        ⚠️ Agar Render IP par Facebook challenge de raha ho to <code>fb_dtsg</code> nahi milega — fresh cookie ya residential IP/proxy try karo.
      </p>
    </div>
  </div>

  <!-- RESULTS -->
  <div id="res" class="hide" style="margin-top:18px">
    <div class="stats">
      <div class="stat"><div class="k">Main UID</div><div class="v" id="s_uid">-</div></div>
      <div class="stat"><div class="k">Total Pages</div><div class="v" id="s_tot">0</div></div>
      <div class="stat"><div class="k">Valid Tokens</div><div class="v" id="s_ok" style="color:#86efac">0</div></div>
      <div class="stat"><div class="k">Failed</div><div class="v" id="s_bad" style="color:#fca5a5">0</div></div>
    </div>

    <div class="card">
      <h2>📄 Extracted Page Cookies (Tokens)</h2>
      <div class="toolbar">
        <input id="q" class="search" placeholder="Search page ID, name ya token...">
        <button class="btn ghost small" id="copyAll">📋 Copy All Tokens</button>
        <a id="dl" class="btn ghost small hide" style="text-decoration:none">⬇ Download JSON</a>
      </div>

      <div class="tbl-wrap">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Page ID</th>
              <th>Name</th>
              <th>Source</th>
              <th>Status</th>
              <th>Page Cookie / Token</th>
              <th>Copy</th>
            </tr>
          </thead>
          <tbody id="tb"></tbody>
        </table>
      </div>
    </div>
  </div>

  <div class="foot">Cookies sensitive hoti hain — kisi ke saath share na karein.</div>
</div>

<script>
const go=document.getElementById('go'),clr=document.getElementById('clr'),
      st=document.getElementById('st'),res=document.getElementById('res'),
      tb=document.getElementById('tb'),q=document.getElementById('q'),
      dl=document.getElementById('dl'),copyAll=document.getElementById('copyAll');

let DATA=[];

function setStatus(msg,type){
  st.textContent=msg;
  st.className='status on '+type;
}

function render(){
  const term=(q.value||'').toLowerCase().trim();
  tb.innerHTML='';
  let count=0;
  DATA.forEach((p,i)=>{
    const hay=`${p.page_id} ${p.name} ${p.page_token||''} ${p.source||''}`.toLowerCase();
    if(term && !hay.includes(term)) return;
    count++;
    const badge=p.valid
      ? '<span class="badge v">✓ VALID</span>'
      : '<span class="badge x">✗ FAILED</span>';
    const tok=p.page_token
      ? `<code class="tok">${p.page_token}</code>`
      : '<span style="color:#8ea0c9">—</span>';
    const copyBtn=p.page_token
      ? `<button class="iconbtn" data-t="${p.page_token}">Copy</button>`
      : '';
    tb.insertAdjacentHTML('beforeend',
      `<tr>
        <td>${count}</td>
        <td><code>${p.page_id}</code></td>
        <td>${p.name||'-'}</td>
        <td><span class="src">${p.source||'-'}</span></td>
        <td>${badge}</td>
        <td>${tok}</td>
        <td>${copyBtn}</td>
      </tr>`);
  });

  tb.querySelectorAll('button[data-t]').forEach(b=>{
    b.onclick=()=>{
      navigator.clipboard.writeText(b.dataset.t);
      const old=b.textContent; b.textContent='✓'; 
      setTimeout(()=>b.textContent=old,1000);
    };
  });
}

q.addEventListener('input',render);

copyAll.onclick=()=>{
  const toks=DATA.filter(p=>p.page_token).map(p=>`${p.page_id}|${p.page_token}`).join('\\n');
  if(!toks){setStatus('Koi token nahi hai copy karne ko','err');return}
  navigator.clipboard.writeText(toks);
  copyAll.textContent='✓ Copied';
  setTimeout(()=>copyAll.textContent='📋 Copy All Tokens',1200);
};

clr.onclick=()=>{
  document.getElementById('ck').value='';
  st.className='status';
  res.classList.add('hide');
};

go.onclick=async()=>{
  const ck=document.getElementById('ck').value.trim();
  if(!ck){setStatus('❌ Cookie daalo pehle','err');return}

  go.disabled=true; go.textContent='⏳ Extracting...';
  setStatus('⏳ Facebook se tokens aur pages nikaal raha hoon...','load');
  res.classList.add('hide');

  try{
    const r=await fetch('/extract',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({cookie:ck})
    });
    const d=await r.json();

    if(!d.ok){
      setStatus('❌ '+(d.error||'Error'),'err');
      return;
    }

    setStatus('✅ Extraction complete!','ok');
    DATA=d.pages||[];

    document.getElementById('s_uid').textContent=d.main_uid;
    document.getElementById('s_tot').textContent=d.total_pages;
    document.getElementById('s_ok').textContent=d.valid_pages;
    document.getElementById('s_bad').textContent=d.total_pages-d.valid_pages;

    dl.href='/download/'+d.download_id;
    dl.classList.remove('hide');

    render();
    res.classList.remove('hide');
  }catch(e){
    setStatus('❌ Network error: '+e.message,'err');
  }finally{
    go.disabled=false; go.textContent='⚡ Extract Page Tokens';
  }
};
</script>
</body>
</html>
"""


# ---------------- ROUTES ----------------

@app.route("/")
def home():
    return Response(HTML, mimetype="text/html")


@app.route("/extract", methods=["POST"])
def extract():
    data = request.get_json(silent=True) or {}
    raw = sanitize_cookie(data.get("cookie") or "")
    if not raw:
        return jsonify({"ok": False, "error": "Cookie khali hai"}), 400

    cookies = parse_cookies(raw)
    uid = cookies.get("c_user")
    if not uid or "xs" not in cookies:
        return jsonify({"ok": False, "error": "c_user ya xs missing — poori cookie string daalo"}), 400

    sess = make_session(cookies)
    dtsg, lsd, jazoest, source, logged = get_meta_tokens(sess, cookies)
    if not dtsg:
        return jsonify({
            "ok": False,
            "error": "fb_dtsg nahi mila — cookie expired hai ya Facebook server IP block kar raha hai. Fresh cookie try karo."
        }), 401

    pages_map = collect_pages(sess, dtsg, lsd, jazoest, uid)
    if not pages_map:
        return jsonify({
            "ok": False,
            "error": "Koi page nahi mila — is ID par koi personal/business page admin nahi hai ya scrape block hua."
        }), 400

    results = []
    for pid, meta in pages_map.items():
        tok = meta.get("token")
        if not tok:
            tok = fetch_page_token(sess, dtsg, lsd, jazoest, uid, pid)

        valid, info = (False, {})
        if tok:
            valid, info = verify_token(sess, tok)

        results.append({
            "page_id": pid,
            "name": info.get("name") or meta.get("name") or "-",
            "source": meta.get("source") or "unknown",
            "page_token": tok,
            "valid": valid,
        })

    dl_id = uuid.uuid4().hex[:12]
    STORE[dl_id] = {
        "main_uid": uid,
        "token_source": source,
        "total_pages": len(results),
        "valid_pages": sum(1 for p in results if p["valid"]),
        "pages": results,
        "_ts": time.time(),
    }
    cutoff = time.time() - 600
    for k in list(STORE):
        if STORE[k].get("_ts", 0) < cutoff:
            STORE.pop(k, None)

    return jsonify({
        "ok": True,
        "main_uid": uid,
        "token_source": source,
        "total_pages": len(results),
        "valid_pages": sum(1 for p in results if p["valid"]),
        "pages": results,
        "download_id": dl_id,
    })


@app.route("/download/<dl_id>")
def download(dl_id):
    item = STORE.get(dl_id)
    if not item:
        return jsonify({"error": "Expired ya invalid link"}), 404
    clean = {k: v for k, v in item.items() if k != "_ts"}
    payload = json.dumps(clean, indent=2, ensure_ascii=False)
    return Response(
        payload,
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="fb_pages_{item["main_uid"]}.json"'}
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok", "time": time.time()})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
