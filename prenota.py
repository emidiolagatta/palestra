import os, re, sys, json, time, copy, html, argparse, requests
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
import urllib3.util.connection as _cn
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
_cn.HAS_IPV6 = False  # i server di GitHub non raggiungono la palestra via IPv6
BASE = "https://app.shaggyowl.com/funzioniapp/v407"
TZ = ZoneInfo("Europe/Rome")
NOMI_G = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
GIORNI = {n: i for i, n in enumerate(NOMI_G)}
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
PREFISSO = "STATO\n"
FINE = date(2099, 12, 31)
DRY = False
MERGE = True
CHIAVI_BOT = ("prenotate", "avvisati", "avvisi_scad", "login_ko")
MEM = {"msg_id": None, "st": None}

TASTIERA = {"keyboard": [
    [{"text": "📋 Stato"}, {"text": "🗓 Orari"}, {"text": "💳 Abbonamento"}],
    [{"text": "⏸ Oggi"}, {"text": "⏸ Domani"}, {"text": "⏸ Settimana"}],
    [{"text": "⏸ A oltranza"}, {"text": "▶️ Riprendi"}, {"text": "🔄 Rinnovato"}],
    [{"text": "❓ Aiuto"}],
], "resize_keyboard": True, "is_persistent": True}


def norm(t):
    return t.replace("\ufe0f", "").strip()


BOTTONI = {norm(k): v for k, v in {
    "📋 Stato": "/stato", "🗓 Orari": "/orari", "💳 Abbonamento": "/abbonamento",
    "⏸ Oggi": "/pausa oggi", "⏸ Domani": "/pausa domani", "⏸ Settimana": "/pausa settimana",
    "⏸ A oltranza": "/pausa", "▶️ Riprendi": "/riprendi", "🔄 Rinnovato": "/rinnovato",
    "❓ Aiuto": "/aiuto",
}.items()}

AIUTO = """🤖 <b>Comandi</b>
📋 <b>/stato</b> · 🗓 <b>/orari</b> · 💳 <b>/abbonamento</b>
⏸ <b>/pausa</b> [oggi | domani | settimana | gg/mm [gg/mm]]
▶️ <b>/riprendi</b> [N]
🗓 <b>/orario</b> lun 20:30,13:30 [corso]
🗑 <b>/togli</b> lun
❌ <b>/disdici</b> gg/mm
💳 <b>/scadenza</b> gg/mm · 🔄 <b>/rinnovato</b>

Per le azioni rapide usa i tasti qui sotto.
⏱ Rispondo entro ~1 minuto: aspetta la risposta prima del tasto successivo."""


# ---------- Telegram ----------
def esc(x):
    return html.escape(str(x), quote=False)


def b(x):
    return f"<b>{esc(x)}</b>"


def tg(metodo, **p):
    if not (TG_TOKEN and TG_CHAT):
        return None
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{metodo}", json=p, timeout=20)
        j = r.json()
        return j if j.get("ok") else None
    except Exception as e:
        print(f"  telegram: {type(e).__name__}")
        return None


def invia(testo):
    tg("sendMessage", chat_id=TG_CHAT, text=testo, parse_mode="HTML", reply_markup=TASTIERA)


def avvisa(testo):
    print("[telegram] " + re.sub(r"<[^>]+>", "", html.unescape(testo)).replace("\n", " | "))
    if not DRY:
        invia(testo)


def una_volta(st, chiave, testo):
    if chiave in st["avvisati"]:
        return
    st["avvisati"].append(chiave)
    avvisa(testo)


# ---------- Stato (salvato in un messaggio fissato su Telegram) ----------
def completa(st):
    st.setdefault("orari", [])
    st.setdefault("pause", [])
    st.setdefault("scadenza", None)
    st.setdefault("giorno", None)
    st.setdefault("avvisi_scad", [])
    st.setdefault("prenotate", {})
    st.setdefault("avvisati", [])
    return st


def stato_iniziale():
    raw = os.environ.get("ORARI_JSON", "").strip()
    if not raw and os.path.exists("orari.json"):
        raw = open("orari.json").read()
    cfg = json.loads(raw) if raw else {}
    if isinstance(cfg, list):
        cfg = {"orari": cfg}
    return completa({"orari": cfg.get("orari", []), "pause": cfg.get("pause", [])})


def stato_remoto():
    r = tg("getChat", chat_id=TG_CHAT)
    pm = ((r or {}).get("result") or {}).get("pinned_message") or {}
    t = pm.get("text", "")
    if t.startswith(PREFISSO):
        try:
            return completa(json.loads(t[len(PREFISSO):])), pm["message_id"]
        except ValueError:
            pass
    return None, None


def carica_stato():
    if TG_TOKEN and TG_CHAT:
        r = tg("getChat", chat_id=TG_CHAT)
        if r is None:
            sys.exit("Telegram non risponde: riprovo al prossimo giro.")
        pm = r["result"].get("pinned_message") or {}
        testo = pm.get("text", "")
        if testo.startswith(PREFISSO):
            try:
                st = completa(json.loads(testo[len(PREFISSO):]))
            except ValueError:
                sys.exit("Il messaggio di stato su Telegram è rovinato: non lo tocco.")
            MEM["msg_id"] = pm["message_id"]
            MEM["st"] = copy.deepcopy(st)
            return st
    return stato_iniziale()


def salva_stato(st):
    if DRY or not (TG_TOKEN and TG_CHAT):
        return
    if MERGE:
        # run di prenotazione: scrivo solo le mie voci sopra lo stato più recente,
        # così non cancello pause e orari cambiati nel frattempo dai comandi
        remoto, mid = stato_remoto()
        if remoto is not None:
            nuovo = copy.deepcopy(remoto)
            for k in CHIAVI_BOT:
                if k in st:
                    nuovo[k] = st[k]
                else:
                    nuovo.pop(k, None)
            MEM["msg_id"], MEM["st"] = mid, remoto
            st.clear()
            st.update(nuovo)
    if st == MEM["st"]:
        return
    testo = PREFISSO + json.dumps(st, ensure_ascii=False, separators=(",", ":"))
    ok = False
    if MEM["msg_id"]:
        ok = tg("editMessageText", chat_id=TG_CHAT, message_id=MEM["msg_id"], text=testo) is not None
    if not ok:
        r = tg("sendMessage", chat_id=TG_CHAT, text=testo)
        if r:
            MEM["msg_id"] = r["result"]["message_id"]
            tg("pinChatMessage", chat_id=TG_CHAT, message_id=MEM["msg_id"], disable_notification=True)
            ok = True
    if ok:
        MEM["st"] = copy.deepcopy(st)
    else:
        print("  attenzione: stato non salvato")


def leggi_comandi():
    cmd = os.environ.get("COMANDO", "").strip()
    if cmd:  # arrivato dal Worker tramite il workflow "comandi"
        return [cmd], None
    r = tg("getUpdates", timeout=0, allowed_updates=["message"])
    out, ultimo = [], None
    if not r:
        return out, None
    for u in r["result"]:
        ultimo = u["update_id"]
        m = u.get("message") or {}
        t = (m.get("text") or "").strip()
        if t and str(m.get("chat", {}).get("id")) == TG_CHAT:
            out.append(t)
    return out, ultimo


# ---------- Date e abbonamento ----------
def fd(d):
    return f"{NOMI_G[d.weekday()]} {d:%d/%m}"


def pdata(t, oggi):
    p = t.split("/")
    g, m = int(p[0]), int(p[1])
    if len(p) > 2:
        y = int(p[2])
        return date(y + 2000 if y < 100 else y, m, g)
    d = date(oggi.year, m, g)
    return d if d >= oggi else date(oggi.year + 1, m, g)


def descr(p):
    dal, al = date.fromisoformat(p["dal"]), date.fromisoformat(p["al"])
    if al == FINE:
        return f"da {b(fd(dal))} a oltranza"
    if dal == al:
        return f"solo {b(fd(dal))}"
    return f"{b(fd(dal))} → {b(fd(al))}"


def in_pausa(st, d):
    return any(date.fromisoformat(p["dal"]) <= d <= date.fromisoformat(p["al"]) for p in st["pause"])


def aggiungi_mese(d, giorno):
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    primo_succ = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
    ultimo = (primo_succ - timedelta(days=1)).day
    return date(y, m, min(giorno, ultimo))


def prossima_scadenza(st, oggi):
    if not st["scadenza"]:
        return None
    scad = date.fromisoformat(st["scadenza"])
    giorno = st.get("giorno") or scad.day
    while scad < oggi:
        scad = aggiungi_mese(scad, giorno)
    return scad


def quando(g):
    return "<b>oggi</b>" if g == 0 else "<b>domani</b>" if g == 1 else f"tra <b>{g} giorni</b>"


def riga_abb(st, oggi):
    scad = prossima_scadenza(st, oggi)
    if not scad:
        return "💳 <b>Abbonamento</b>: scadenza non impostata → /scadenza gg/mm"
    return f"💳 <b>Abbonamento</b>: scade {quando((scad - oggi).days)} ({scad:%d/%m})"


def promemoria_scadenza(st, oggi):
    scad = prossima_scadenza(st, oggi)
    if not scad:
        return
    g = (scad - oggi).days
    due = [x for x in (7, 1, 0) if g <= x]
    if not due or f"{scad.isoformat()}:{min(due)}" in st["avvisi_scad"]:
        return
    avvisa(f"⏰ <b>Abbonamento</b>: scade {quando(g)} ({scad:%d/%m}) 💳")
    for x in due:
        k = f"{scad.isoformat()}:{x}"
        if k not in st["avvisi_scad"]:
            st["avvisi_scad"].append(k)


# ---------- Palestra ----------
def login(s):
    r = s.post(f"{BASE}/loginApp", data={
        "versione": "71", "tipo": "web",
        "pass": os.environ["PALESTRA_PASS"],
        "mail": os.environ["PALESTRA_MAIL"],
        "langauge": "it"}, timeout=20)
    r.raise_for_status()
    j = r.json()
    p = j.get("parametri")
    if not isinstance(p, dict) or "sessione" not in p:
        raise RuntimeError(j.get("messaggio"))
    return p["sessione"]["codice_sessione"], p["sedi_collegate"][0]["id_sede"]


def palinsesto(s, sess, sede, giorno):
    r = s.post(f"{BASE}/palinsesti", data={
        "id_sede": sede, "codice_sessione": sess, "giorno": giorno}, timeout=20)
    r.raise_for_status()
    return r.json()["parametri"]["lista_risultati"][0]["giorni"]


def prenota(s, sess, sede, id_orario, data_iso):
    r = s.post(f"{BASE}/prenotazione_new", data={
        "id_sede": sede, "codice_sessione": sess,
        "id_orario_palinsesto": id_orario, "data": data_iso,
        "supporta_scelta_abbonamento": "1"}, timeout=20)
    return r.json()


def cancella(s, sess, sede, id_prenotazione):
    r = s.post(f"{BASE}/cancella_prenotazione", data={
        "id_sede": sede, "codice_sessione": sess,
        "id_prenotazione": id_prenotazione, "tipo": "prenotazione"}, timeout=20)
    return r.json()


def prenotata(o):
    p = o["prenotazioni"]
    return p.get("utente_prenotato") not in ("0", "", None) or "prenotati" in p["frase"].lower()


def stato(o):
    p = o["prenotazioni"]
    m = re.search(r"apriranno il (\d\d-\d\d-\d{4}) alle (\d\d:\d\d)", p["frase"])
    if m:
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%d-%m-%Y %H:%M")
        return "apre", dt.replace(tzinfo=TZ)
    if p.get("id_disponibilita") == "1":
        return ("aperta" if int(p["numero_posti_disponibili"]) > 0 else "piena"), None
    return "chiusa", None


def tenta(s, sess, sede, o, d):
    msg = None
    for _ in range(40):  # circa 30 secondi di tentativi
        try:
            j = prenota(s, sess, sede, o["id_orario_palinsesto"], d.isoformat())
        except Exception as e:
            print(f"  errore di rete: {type(e).__name__}")
            time.sleep(1)
            continue
        if j.get("status") == 2:
            par = j.get("parametri")
            par = par if isinstance(par, dict) else {}
            return True, (par.get("prenotazione") or {}).get("id_prenotazione"), None
        msg = j.get("messaggio")
        print(f"  tentativo fallito: {msg}")
        time.sleep(0.75)
    return False, None, msg


def prova_giorno(s, sess, sede, d, cands, a, st):
    for o in cands:
        corso = o["nome_corso"].strip()
        nome = f"{fd(d)} {o['orario_inizio']} {corso}"
        stt, apre = stato(o)
        if stt == "apre":
            attesa = (apre - datetime.now(TZ)).total_seconds()
            if attesa > a.wait * 60:
                print(f"[apre {apre:%d/%m %H:%M}, ci penso più tardi] {nome}")
                return sess, sede, "attesa"
            print(f"[attendo apertura {apre:%H:%M:%S}] {nome}")
            if DRY:
                return sess, sede, "attesa"
            time.sleep(max(0, attesa))
            sess, sede = login(s)
            salva_stato(st)  # rinfresca pause e orari cambiati durante l'attesa
            if in_pausa(st, d):
                print(f"[messa in pausa durante l'attesa] {nome}")
                return sess, sede, "attesa"
        elif stt in ("piena", "chiusa"):
            print(f"[{stt}, provo la successiva] {nome}")
            continue
        elif DRY:
            print(f"[prenoterebbe subito] {nome}")
            return sess, sede, "attesa"
        ok, idp, msg = tenta(s, sess, sede, o, d)
        if ok:
            if idp:
                st["prenotate"][d.isoformat()] = {"id": str(idp), "nome": f"{corso} {o['orario_inizio']}"}
            salva_stato(st)
            avvisa(f"✅ <b>Prenotato</b>: {b(fd(d))} · {esc(o['orario_inizio'])} · {esc(corso)} 💪")
            return sess, sede, "prenotata"
        una_volta(st, f"{d.isoformat()}:fail:{o['orario_inizio']}",
                  f"⚠️ <b>Prenotazione non riuscita</b>: {b(fd(d))} · {esc(o['orario_inizio'])} · {esc(corso)}\n{esc(msg)}")
    return sess, sede, "nessuno"


# ---------- Comandi ----------
def prenotazioni_future(ctx):
    return [(date.fromisoformat(g["giorno"]), o)
            for g in ctx["giorni"] for o in g["orari_giorno"] if prenotata(o)]


def riga_pren(d, o):
    return f"• {b(fd(d))} · {esc(o['orario_inizio'])} · {esc(o['nome_corso'].strip())}"


def righe_orari(st):
    if not st["orari"]:
        return ["• nessuno (usa /orario)"]
    return [f"• {b(v['giorno'])} {esc(v['corso'])}: {' › '.join(esc(x) for x in v['ore'])}" for v in st["orari"]]


def riepilogo(st, ctx):
    oggi = ctx["oggi"]
    r = ["📋 <b>Stato</b>", "", "🏋️ <b>Prenotazioni</b> (7 giorni)"]
    r += [riga_pren(d, o) for d, o in prenotazioni_future(ctx)] or ["• nessuna"]
    r += ["", "⏸ <b>Pause</b>"]
    r += [f"{i}. {descr(p)}" for i, p in enumerate(st["pause"], 1)] or ["• nessuna"]
    r += ["", riga_abb(st, oggi)]
    return "\n".join(r)


def esegui(testo, st, ctx, s):
    oggi = ctx["oggi"]
    parti = testo.split()
    cmd = parti[0].lower().split("@")[0]
    args = parti[1:]
    try:
        if cmd in ("/start", "/aiuto", "/help"):
            return AIUTO
        if cmd == "/stato":
            return riepilogo(st, ctx)
        if cmd == "/abbonamento":
            return riga_abb(st, oggi) + "\nTocca <b>🔄 Rinnovato</b> quando rinnovi."
        if cmd == "/pausa":
            a0 = args[0].lower() if args else ""
            if not args:
                dal, al = oggi, FINE
            elif a0 == "oggi":
                dal = al = oggi
            elif a0 == "domani":
                dal = al = oggi + timedelta(days=1)
            elif a0 == "settimana":
                dal, al = oggi, oggi + timedelta(days=6 - oggi.weekday())
            else:
                dal = pdata(args[0], oggi)
                al = pdata(args[1], oggi) if len(args) > 1 else dal
                while al < dal:
                    al = al.replace(year=al.year + 1)
            p = {"dal": dal.isoformat(), "al": al.isoformat()}
            if p not in st["pause"]:
                st["pause"].append(p)
            st["pause"].sort(key=lambda x: x["dal"])
            msg = f"⏸ <b>Pausa attiva</b>: {descr(p)}"
            gia = [(d, o) for d, o in prenotazioni_future(ctx) if dal <= d <= al]
            if gia:
                msg += "\n\n⚠️ Hai già prenotato:\n" + "\n".join(riga_pren(d, o) for d, o in gia)
                msg += "\nPer disdire: /disdici gg/mm"
            return msg
        if cmd == "/riprendi":
            if args:
                i = int(args[0])
                if not 1 <= i <= len(st["pause"]):
                    raise ValueError
                p = st["pause"].pop(i - 1)
                return f"▶️ <b>Pausa tolta</b>: {descr(p)}"
            n = len(st["pause"])
            st["pause"] = []
            return f"▶️ <b>Pause tolte</b> ({n}). Riprendo a prenotare 💪" if n else "▶️ Nessuna pausa attiva."
        if cmd == "/orari":
            return "🗓 <b>I tuoi orari</b> (in ordine di preferenza)\n" + "\n".join(righe_orari(st))
        if cmd == "/orario":
            g = args[0].lower()[:3]
            if g not in GIORNI:
                raise ValueError
            ore = [x.strip() for x in args[1].split(",") if x.strip()]
            if not ore or not all(re.fullmatch(r"\d\d:\d\d", x) for x in ore):
                raise ValueError
            corso = " ".join(args[2:]) or "HYROX"
            st["orari"] = [v for v in st["orari"]
                           if not (v["giorno"][:3].lower() == g and v["corso"].lower() == corso.lower())]
            st["orari"].append({"giorno": g, "corso": corso, "ore": ore})
            st["orari"].sort(key=lambda v: GIORNI[v["giorno"][:3].lower()])
            return "✅ <b>Orari aggiornati</b>\n" + "\n".join(righe_orari(st))
        if cmd == "/togli":
            g = args[0].lower()[:3]
            if g not in GIORNI:
                raise ValueError
            corso = " ".join(args[1:]).lower()
            prima = len(st["orari"])
            st["orari"] = [v for v in st["orari"]
                           if not (v["giorno"][:3].lower() == g and (not corso or v["corso"].lower() == corso))]
            return f"🗑 <b>Tolte {prima - len(st['orari'])}</b> voci\n" + "\n".join(righe_orari(st))
        if cmd == "/disdici":
            if not args:
                elenco = [f"• {b(fd(date.fromisoformat(k)))} · {esc(v['nome'])}"
                          for k, v in sorted(st["prenotate"].items())]
                if not elenco:
                    return "❌ Nessuna prenotazione da disdire."
                return "❌ <b>Quale disdico?</b> Scrivi /disdici gg/mm\n" + "\n".join(elenco)
            d = pdata(args[0], oggi)
            info = st["prenotate"].get(d.isoformat())
            if not info:
                return "🤷 Non l'ho prenotata io: disdicila dall'app."
            if DRY:
                return "(dry-run) non disdico"
            j = cancella(s, ctx["sess"], ctx["sede"], info["id"])
            if j.get("status") != 2:
                return f"⚠️ <b>Disdetta non riuscita</b>: {esc(j.get('messaggio'))}"
            del st["prenotate"][d.isoformat()]
            p = {"dal": d.isoformat(), "al": d.isoformat()}
            if p not in st["pause"]:
                st["pause"].append(p)
                st["pause"].sort(key=lambda x: x["dal"])
            return (f"❌ <b>Disdetta</b>: {esc(info['nome'])} · {b(fd(d))}\n"
                    f"⏸ Giorno in pausa, non la riprenoto (/riprendi per toglierla).")
        if cmd == "/scadenza":
            if not args:
                return riga_abb(st, oggi)
            d = pdata(args[0], oggi)
            st["scadenza"], st["giorno"], st["avvisi_scad"] = d.isoformat(), d.day, []
            return (f"💳 <b>Scadenza</b>: {d:%d/%m}. Si rinnova ogni mese.\n"
                    f"Ti avviso a <b>7 giorni</b>, <b>1 giorno</b> e <b>il giorno stesso</b>.")
        if cmd == "/rinnovato":
            scad = aggiungi_mese(oggi, oggi.day)
            st["scadenza"], st["giorno"], st["avvisi_scad"] = scad.isoformat(), oggi.day, []
            return f"🔄 <b>Rinnovato!</b> Prossima scadenza: <b>{scad:%d/%m}</b> 💳"
        return "🤔 Non ho capito. Usa i tasti o scrivi /aiuto."
    except requests.RequestException:
        return "⚠️ Errore di rete, riprova."
    except (ValueError, IndexError, KeyError):
        return "🤔 Non ho capito. Scrivi /aiuto per gli esempi."


# ---------- Main ----------
def main():
    global DRY, MERGE
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=16, help="minuti massimi di attesa per l'apertura")
    ap.add_argument("--dry-run", action="store_true", help="non prenota, non scrive su Telegram")
    ap.add_argument("--solo-comandi", action="store_true", help="esegue solo il comando ricevuto e risponde")
    a = ap.parse_args()
    DRY = a.dry_run
    MERGE = not a.solo_comandi

    st = carica_stato()
    now = datetime.now(TZ)
    oggi = now.date()
    st["pause"] = [p for p in st["pause"] if date.fromisoformat(p["al"]) >= oggi]
    st["prenotate"] = {k: v for k, v in st["prenotate"].items() if k >= (oggi - timedelta(days=1)).isoformat()}
    st["avvisati"] = [k for k in st["avvisati"] if k[:10] >= oggi.isoformat()]
    st["avvisi_scad"] = [k for k in st["avvisi_scad"] if k[:10] >= (oggi - timedelta(days=40)).isoformat()]

    s = requests.Session()
        s.mount("https://", HTTPAdapter(max_retries=Retry(
        total=3, connect=3, read=0, status=0, other=0,
        backoff_factor=1, allowed_methods=None)))
    try:
        sess, sede = login(s)
    except RuntimeError as e:
        if st.get("login_ko") != oggi.isoformat():
            st["login_ko"] = oggi.isoformat()
            avvisa(f"❌ <b>Login fallito</b>: {esc(e)}\nControlla email e password nei Secrets di GitHub.")
            salva_stato(st)
        sys.exit(1)
    st.pop("login_ko", None)

    giorni = palinsesto(s, sess, sede, oggi.isoformat())
    ctx = {"oggi": oggi, "giorni": giorni, "sess": sess, "sede": sede}

    if not DRY:
        comandi, ultimo = leggi_comandi()
        if comandi:
            MERGE = False
        for t in comandi:
            t = BOTTONI.get(norm(t), t)
            print(f"[comando] {t.split()[0]}")
            invia(esegui(t, st, ctx, s))
        salva_stato(st)
        if ultimo is not None:
            tg("getUpdates", offset=ultimo + 1, timeout=0)

    if a.solo_comandi:
        return

    promemoria_scadenza(st, oggi)

    for g in giorni:
        d = date.fromisoformat(g["giorno"])
        if in_pausa(st, d):
            print(f"[in pausa] {d}")
            continue
        for v in st["orari"]:
            if GIORNI[v["giorno"].lower()[:3]] != d.weekday():
                continue
            lezioni = [o for o in g["orari_giorno"] if v["corso"].lower() in o["nome_corso"].lower()]
            if any(prenotata(o) for o in lezioni):
                print(f"[già prenotato] {d} {v['corso']}")
                continue
            cands = []
            for ora in v["ore"]:
                for o in lezioni:
                    inizio = datetime.combine(d, datetime.strptime(o["orario_inizio"], "%H:%M").time(), TZ)
                    if o["orario_inizio"] == ora and inizio > now:
                        cands.append(o)
            if not cands:
                continue
            sess, sede, esito = prova_giorno(s, sess, sede, d, cands, a, st)
            if esito == "nessuno":
                una_volta(st, f"{d.isoformat()}:nessuno:{v['corso']}",
                          f"😕 <b>{esc(fd(d))}</b>: nessuna {esc(v['corso'])} libera negli orari scelti.\n"
                          f"Controllo a ogni giro: se si libera un posto lo prendo.")

    salva_stato(st)


if __name__ == "__main__":
    main()
