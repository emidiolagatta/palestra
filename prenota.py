import os, re, sys, json, time, copy, argparse, requests
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

BASE = "https://app.shaggyowl.com/funzioniapp/v407"
TZ = ZoneInfo("Europe/Rome")
NOMI_G = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
GIORNI = {n: i for i, n in enumerate(NOMI_G)}
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
PREFISSO = "STATO\n"
FINE = date(2099, 12, 31)
DRY = False
MEM = {"msg_id": None, "st": None}

AIUTO = """Comandi:
/stato - prenotazioni, pause e scadenza
/pausa 24/12 06/01 - sospende dal... al... (con una sola data: solo quel giorno; senza date: da oggi fino a /riprendi)
/riprendi - toglie tutte le pause (/riprendi 2 toglie solo la numero 2)
/orari - mostra i tuoi orari
/orario lun 20:30,13:30 - orari preferiti di un giorno, in ordine di preferenza (altro corso: /orario mer 19:00 WEIGHTLIFTING)
/togli lun - non prenota più quel giorno
/disdici 07/12 - disdice una prenotazione fatta dal bot
/scadenza 31/01/2027 - imposta la scadenza dell'abbonamento"""

TASTIERA_RAPIDA = {
    "keyboard": [
        [{"text": "/stato"}, {"text": "/orari"}],
        [{"text": "/pausa"}, {"text": "/riprendi"}],
        [{"text": "/aiuto"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
    "input_field_placeholder": "Scegli un comando o scrivi...",
}

# ---------- Telegram ----------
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


def avvisa(testo):
    print(f"[telegram] {testo}")
    if not DRY:
        tg("sendMessage", chat_id=TG_CHAT, text=testo)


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
    st.setdefault("avvisi", [])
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
    if DRY or not (TG_TOKEN and TG_CHAT) or st == MEM["st"]:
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
    r = tg("getUpdates", timeout=0, allowed_updates=["message"])
    out, ultimo = [], None
    if not r:
        return out, None
    for u in r["result"]:
        ultimo = u["update_id"]
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) == TG_CHAT and m.get("text"):
            out.append(m["text"].strip())
    return out, ultimo


# ---------- Date ----------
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
        return f"da {fd(dal)} fino a nuovo avviso"
    if dal == al:
        return f"solo {fd(dal)}"
    return f"dal {fd(dal)} al {fd(al)}"


def in_pausa(st, d):
    return any(date.fromisoformat(p["dal"]) <= d <= date.fromisoformat(p["al"]) for p in st["pause"])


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
        nome = f"{fd(d)} {o['orario_inizio']} {o['nome_corso'].strip()}"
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
        elif stt in ("piena", "chiusa"):
            print(f"[{stt}, provo la successiva] {nome}")
            continue
        elif DRY:
            print(f"[prenoterebbe subito] {nome}")
            return sess, sede, "attesa"
        ok, idp, msg = tenta(s, sess, sede, o, d)
        if ok:
            if idp:
                st["prenotate"][d.isoformat()] = {"id": str(idp), "nome": f"{o['nome_corso'].strip()} {o['orario_inizio']}"}
            salva_stato(st)
            avvisa(f"✅ Prenotata: {nome}")
            return sess, sede, "prenotata"
        una_volta(st, f"{d.isoformat()}:fail:{o['orario_inizio']}",
                  f"⚠️ Non sono riuscito a prenotare {nome}: {msg}")
    return sess, sede, "nessuno"


# ---------- Comandi ----------
def prenotazioni_future(ctx):
    return [(date.fromisoformat(g["giorno"]), o)
            for g in ctx["giorni"] for o in g["orari_giorno"] if prenotata(o)]


def righe_orari(st):
    if not st["orari"]:
        return ["(nessun orario impostato)"]
    return [f"• {v['giorno']} {v['corso']}: {', '.join(v['ore'])}" for v in st["orari"]]


def riepilogo(st, ctx):
    righe = ["Prenotazioni (prossimi 7 giorni):"]
    pren = prenotazioni_future(ctx)
    righe += [f"• {fd(d)} {o['orario_inizio']} {o['nome_corso'].strip()}" for d, o in pren] or ["• nessuna"]
    righe.append("")
    righe.append("Pause:")
    righe += [f"{i}. {descr(p)}" for i, p in enumerate(st["pause"], 1)] or ["• nessuna"]
    righe.append("")
    if st["scadenza"]:
        scad = date.fromisoformat(st["scadenza"])
        righe.append(f"Abbonamento: scade il {scad:%d/%m/%Y} (tra {(scad - ctx['oggi']).days} giorni)")
    else:
        righe.append("Abbonamento: scadenza non impostata (/scadenza gg/mm/aaaa)")
    return "\n".join(righe)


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
        if cmd == "/pausa":
            if not args:
                dal, al = oggi, FINE
            else:
                dal = pdata(args[0], oggi)
                al = pdata(args[1], oggi) if len(args) > 1 else dal
                while al < dal:
                    al = al.replace(year=al.year + 1)
            p = {"dal": dal.isoformat(), "al": al.isoformat()}
            if p not in st["pause"]:
                st["pause"].append(p)
            st["pause"].sort(key=lambda x: x["dal"])
            msg = f"Pausa impostata: {descr(p)}. Non prenoto lezioni in quel periodo."
            gia = [(d, o) for d, o in prenotazioni_future(ctx) if dal <= d <= al]
            if gia:
                msg += "\n\nHai già prenotato:\n" + "\n".join(
                    f"• {fd(d)} {o['orario_inizio']} {o['nome_corso'].strip()}" for d, o in gia)
                msg += "\nNon le disdico da solo: usa /disdici gg/mm."
            return msg
        if cmd == "/riprendi":
            if args:
                p = st["pause"].pop(int(args[0]) - 1)
                return f"Tolta la pausa: {descr(p)}."
            n = len(st["pause"])
            st["pause"] = []
            return f"Tolte {n} pause. Le prenotazioni riprendono."
        if cmd == "/orari":
            return "I tuoi orari:\n" + "\n".join(righe_orari(st))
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
            return "Fatto.\n" + "\n".join(righe_orari(st))
        if cmd == "/togli":
            g = args[0].lower()[:3]
            corso = " ".join(args[1:]).lower()
            prima = len(st["orari"])
            st["orari"] = [v for v in st["orari"]
                           if not (v["giorno"][:3].lower() == g and (not corso or v["corso"].lower() == corso))]
            return f"Tolte {prima - len(st['orari'])} voci.\n" + "\n".join(righe_orari(st))
        if cmd == "/disdici":
            d = pdata(args[0], oggi)
            info = st["prenotate"].get(d.isoformat())
            if not info:
                return "Non ho l'id di quella prenotazione (forse fatta a mano). Disdicila dall'app."
            if DRY:
                return "(dry-run) non disdico"
            j = cancella(s, ctx["sess"], ctx["sede"], info["id"])
            if j.get("status") != 2:
                return f"Disdetta non riuscita: {j.get('messaggio')}"
            del st["prenotate"][d.isoformat()]
            p = {"dal": d.isoformat(), "al": d.isoformat()}
            if p not in st["pause"]:
                st["pause"].append(p)
                st["pause"].sort(key=lambda x: x["dal"])
            return (f"Disdetta {info['nome']} del {fd(d)}. Ho messo in pausa quel giorno "
                    f"così non la riprenoto (vedi /stato, /riprendi N per toglierla).")
        if cmd == "/scadenza":
            if not args:
                return f"Scadenza: {st['scadenza'] or 'non impostata'}"
            d = pdata(args[0], oggi)
            st["scadenza"] = d.isoformat()
            st["avvisi"] = []
            return f"Scadenza abbonamento: {d:%d/%m/%Y}. Ti avviso 7 giorni prima, il giorno prima e il giorno stesso."
        return "Comando non riconosciuto. Scrivi /aiuto."
    except (ValueError, IndexError, KeyError):
        return "Non ho capito. Scrivi /aiuto per vedere gli esempi."


def promemoria_scadenza(st, oggi):
    if not st["scadenza"]:
        return
    scad = date.fromisoformat(st["scadenza"])
    giorni = (scad - oggi).days
    if giorni < 0:
        if "scaduto" not in st["avvisi"]:
            st["avvisi"].append("scaduto")
            avvisa(f"⛔ L'abbonamento è scaduto il {scad:%d/%m/%Y}. Dopo il rinnovo aggiorna con /scadenza gg/mm/aaaa.")
        return
    soglie = [x for x in (7, 1, 0) if giorni <= x]
    if soglie and min(soglie) not in st["avvisi"]:
        quando = "oggi" if giorni == 0 else "domani" if giorni == 1 else f"tra {giorni} giorni"
        avvisa(f"⏰ L'abbonamento scade {quando} ({scad:%d/%m/%Y}).")
        st["avvisi"] += [x for x in soglie if x not in st["avvisi"]]


# ---------- Main ----------
def main():
    global DRY
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=16, help="minuti massimi di attesa per l'apertura")
    ap.add_argument("--dry-run", action="store_true", help="non prenota, non scrive su Telegram")
    a = ap.parse_args()
    DRY = a.dry_run

    st = carica_stato()
    now = datetime.now(TZ)
    oggi = now.date()
    st["pause"] = [p for p in st["pause"] if date.fromisoformat(p["al"]) >= oggi]
    st["prenotate"] = {k: v for k, v in st["prenotate"].items() if k >= (oggi - timedelta(days=1)).isoformat()}
    st["avvisati"] = [k for k in st["avvisati"] if k[:10] >= oggi.isoformat()]

    s = requests.Session()
    try:
        sess, sede = login(s)
    except RuntimeError as e:
        if st.get("login_ko") != oggi.isoformat():
            st["login_ko"] = oggi.isoformat()
            avvisa(f"❌ Login alla palestra fallito: {e}. Controlla email e password nei Secrets di GitHub.")
            salva_stato(st)
        sys.exit(1)
    st.pop("login_ko", None)

    giorni = palinsesto(s, sess, sede, oggi.isoformat())
    ctx = {"oggi": oggi, "giorni": giorni, "sess": sess, "sede": sede}

    if not DRY:
        comandi, ultimo = leggi_comandi()
        for t in comandi:
            print(f"[comando] {t.split()[0]}")
            tg(
                "sendMessage",
                chat_id=TG_CHAT,
                text=esegui(t, st, ctx, s),
                reply_markup=TASTIERA_RAPIDA,
            )
        salva_stato(st)
        if ultimo is not None:
            tg("getUpdates", offset=ultimo + 1, timeout=0)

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
                          f"⚠️ {fd(d)}: nessuna lezione {v['corso']} libera negli orari scelti (piene o chiuse). "
                          f"Continuo a controllare: se si libera un posto lo prendo.")

    salva_stato(st)


if __name__ == "__main__":
    main()

if __name__ == "__main__":
    main()
