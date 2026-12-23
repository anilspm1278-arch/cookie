from flask import Flask, request, jsonify, Response
from curl_cffi import requests as crequests
import re, json, uuid, time, os

app = Flask(__name__)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
STORE = {}


def sanitize_cookie(s):
    s = s.replace("\n", " ").replace("\r", " ").replace('"', "").replace("'", "")
    return re.sub(r"\s+", " ", s).strip()


def parse_cookies(s):
    return {k.strip(): v.strip() for k, v in
            (i.split("=", 1) for i in s.split(";") if "=" in i)}


def get_tokens(cookies):
    """fb_dtsg, lsd, jazoest nikaalo — business pehle, phir www/mbasic"""
    sess = crequests.Session()
    sess.cookies.update(cookies)

    urls = [
        "https://business.facebook.com/",
        "https://www.facebook.com/",
        "https://mbasic.facebook.com/",
    ]

    dtsg_patterns = [
        r'"DTSGInitialData",\[\],\{[^{}]*"token":"([^"]+)"',
        r'name="fb_dtsg"\s+value="([^"]+)"',
        r'"fb_dtsg":"([^"]+)"',
    ]
    lsd_patterns = [
        r'"LSD",\[\],\{[^{}]*"token":"([^"]+)"',
        r'name="lsd"\s+value="([^"]+)"',
        r'"lsd":"([^"]+)"',
    ]

    for url in urls:
        try:
            r = sess.get(url, impersonate="chrome", timeout=25)
            html = r.text

            dtsg = None
            for p in dtsg_patterns:
                m = re.search(p, html)
                if m:
                    dtsg = m.group(1)
                    break

            if not dtsg:
                continue

            lsd = None
            for p in lsd_patterns:
                m = re.search(p, html)
                if m:
                    lsd = m.group(1)
                    break

            jazoest = "2" + str(sum(ord(c) for c in dtsg))
            return sess, dtsg, lsd, jazoest, url

        except Exception:
            continue

    return sess, None, None, None, None


def post_business(sess, url, data):
    headers = {
        "user-agent": UA,
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "content-type": "application/x-www-form-urlencoded",
        "origin": "https://business.facebook.com",
        "referer": "https://business.facebook.com/",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    try:
        r = sess.post(url, data=data, headers=headers,
                      impersonate="chrome", timeout=25)
        return r.json()
    except Exception:
        return None


def get_pages(sess, dtsg, lsd, jazoest, uid):
    payload = {
        "fb_dtsg": dtsg,
        "jazoest": jazoest,
        "lsd": lsd or "",
        "__a": "1",
        "__req": "1",
        "__user": uid,
        "av": "0",
    }
    return post_business(
        sess,
        "https://business.facebook.com/business/biz_tools/get_page_id_list",
        payload,
    )


def get_token(sess, dtsg, lsd, jazoest, uid, pid):
    payload = {
        "page_id": pid,
        "fb_dtsg": dtsg,
        "jazoest": jazoest,
        "lsd": lsd or "",
        "__a": "1",
        "__req": "1",
        "__user": uid,
        "av": "0",
    }
    return post_business(
        sess,
        "https://business.facebook.com/business/biz_tools/get_page_access_token",
        payload,
    )


def verify_token(token):
    try:
        r = crequests.get(
            f"https://graph.facebook.com/me?access_token={token}&fields=id,name",
            impersonate="chrome",
            timeout=15,
        )
        d = r.json()
        return "error" not in d, d
    except Exception as e:
        return False, {"error": str(e)}


HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>FB Cookie Converter</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,sans-serif;background:linear-gradient(135deg,#1e3c72,#2a5298);color:#fff;min-height:100vh;padding:20px}
.c{max-width:1000px;margin:0 auto}
h1{text-align:center;margin-bottom:6px}p{text-align:center;opacity:.8;margin-bottom:24px}
.card{background:rgba(255,255,255,.1);border-radius:12px;padding:22px;margin-bottom:20px;border:1px solid rgba(255,255,255,.15)}
label{display:block;font-weight:600;margin-bottom:8px}
textarea{width:100%;min-height:100px;padding:12px;border-radius:8px;border:1px solid rgba(255,255,255,.3);background:rgba(0,0,0,.3);color:#fff;font-family:monospace;font-size:13px}
button,.dl{margin-top:14px;padding:12px 24px;border-radius:8px;border:none;background:linear-gradient(135deg,#4facfe,#00f2fe);color:#003;font-weight:700;cursor:pointer;display:inline-block;text-decoration:none}
button:disabled{opacity:.6}
.status{margin-top:14px;padding:10px;border-radius:6px;display:none;font-size:14px}
.status.on{display:block}
.err{background:rgba(244,67,54,.25);color:#ff8a80}
.ok{background:rgba(76,175,80,.25);color:#a5d6a7}
.load{background:rgba(255,193,7,.25);color:#ffd54f}
.sum{padding-bottom:14px;margin-bottom:14px;border-bottom:1px solid rgba(255,255,255,.15);font-size:14px}
table{width:100%;border-collapse:collapse;margin-top:12px;font-size:13px}
th,td{padding:10px;text-align:left;border-bottom:1px solid rgba(255,255,255,.1)}
th{background:rgba(0,0,0,.25)}
code{background:rgba(0,0,0,.4);padding:3px 6px;border-radius:4px;font-size:12px;word-break:break-all}
.v{color:#a5d6a7;font-weight:700}.x{color:#ff8a80;font-weight:700}
.hide{display:none}
</style></head><body><div class="c">
<h1>🍪 FB Cookie Converter</h1><p>Main ID cookie → Page cookies (tokens)</p>
<div class="card">
<label>Main ID Cookie String</label>
<textarea id="ck" placeholder="c_user=123456789; xs=...; datr=...; sb=...; fr=..."></textarea>
<button id="b">Extract Page Cookies</button>
<div id="s" class="status"></div>
</div>
<div class="card hide" id="rc">
<div class="sum" id="sum"></div>
<a id="dl" class="dl hide">⬇ Download JSON</a>
<table><thead><tr><th>#</th><th>Page ID</th><th>Name</th><th>Status</th><th>Token</th></tr></thead><tbody id="tb"></tbody></table>
</div></div>
<script>
const b=document.getElementById('b'),s=document.getElementById('s'),rc=document.getElementById('rc'),sum=document.getElementById('sum'),tb=document.getElementById('tb'),dl=document.getElementById('dl');
function st(m,t){s.textContent=m;s.className='status on '+t;}
b.onclick=async()=>{
const ck=document.getElementById('ck').value.trim();
if(!ck){st('Cookie daalo','err');return}
b.disabled=true;b.textContent='Extracting...';st('⏳ Extract kar raha hoon...','load');rc.classList.add('hide');
try{
const r=await fetch('/extract',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cookie:ck})});
const d=await r.json();
if(!d.ok){st('❌ '+(d.error||'Error'),'err');return}
st('✅ Done!','ok');
sum.innerHTML=`<b>UID:</b> ${d.main_uid} &nbsp;|&nbsp; <b>Total:</b> ${d.total_pages} &nbsp;|&nbsp; <b>Valid:</b> ${d.valid_pages}`;
tb.innerHTML='';
d.pages.forEach((p,i)=>{
const stt=p.valid?'<span class="v">✓ VALID</span>':'<span class="x">✗ INVALID</span>';
const t=p.page_token?`<code>${p.page_token}</code>`:'—';
tb.innerHTML+=`<tr><td>${i+1}</td><td><code>${p.page_id}</code></td><td>${p.name||'-'}</td><td>${stt}</td><td>${t}</td></tr>`;
});
dl.href='/download/'+d.download_id;dl.classList.remove('hide');rc.classList.remove('hide');
}catch(e){st('❌ '+e.message,'err')}
finally{b.disabled=false;b.textContent='Extract Page Cookies'}
};
</script></body></html>"""


@app.route("/")
def home():
    return Response(HTML, mimetype="text/html")


@app.route("/extract", methods=["POST"])
def extract():
    data = request.get_json(silent=True) or {}
    ck = sanitize_cookie((data.get("cookie") or "").strip())
    if not ck:
        return jsonify({"ok": False, "error": "Cookie khali hai"}), 400

    cookies = parse_cookies(ck)
    uid = cookies.get("c_user")
    if not uid or "xs" not in cookies:
        return jsonify({"ok": False, "error": "c_user ya xs missing"}), 400

    sess, dtsg, lsd, jazoest, source = get_tokens(cookies)
    if not dtsg:
        return jsonify({
            "ok": False,
            "error": "fb_dtsg nahi mila — Facebook server IP block kar raha hai ya cookie expired. Fresh cookie try karo."
        }), 401

    pd = get_pages(sess, dtsg, lsd, jazoest, uid)
    if not pd:
        return jsonify({"ok": False, "error": "Business page list nahi mili"}), 400

    pids = []
    if isinstance(pd, dict):
        for k in ("payload", "data", "page_ids", "pages"):
            v = pd.get(k)
            if isinstance(v, list):
                pids = [str(p.get("page_id") if isinstance(p, dict) else p) for p in v]
                break
            if isinstance(v, dict):
                pids = [str(x) for x in v.keys()]
                break

    if not pids:
        return jsonify({"ok": False, "error": f"Koi page nahi mila. Raw: {str(pd)[:150]}"}), 400

    results = []
    for pid in pids:
        tr = get_token(sess, dtsg, lsd, jazoest, uid, pid)
        tok = None
        if isinstance(tr, dict):
            for k in ("access_token", "token", "page_access_token"):
                if k in tr:
                    tok = tr[k]
                    break
        valid, info = (False, {})
        if tok:
            valid, info = verify_token(tok)
        results.append({
            "page_id": pid,
            "page_token": tok,
            "valid": valid,
            "name": info.get("name", "-"),
        })

    dl_id = uuid.uuid4().hex[:12]
    STORE[dl_id] = {"main_uid": uid, "pages": results, "_ts": time.time()}
    cutoff = time.time() - 600
    for k in list(STORE):
        if STORE[k].get("_ts", 0) < cutoff:
            STORE.pop(k, None)

    return jsonify({
        "ok": True,
        "main_uid": uid,
        "total_pages": len(results),
        "valid_pages": sum(1 for p in results if p["valid"]),
        "pages": results,
        "download_id": dl_id,
        "token_source": source,
    })


@app.route("/download/<dl_id>")
def dl(dl_id):
    item = STORE.get(dl_id)
    if not item:
        return jsonify({"error": "Expired"}), 404
    clean = {k: v for k, v in item.items() if k != "_ts"}
    return Response(
        json.dumps(clean, indent=2, ensure_ascii=False),
        mimetype="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="fb_{item["main_uid"]}.json"'
        },
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
